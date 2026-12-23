########################
# 1. Frontend Builder
########################
FROM --platform=$BUILDPLATFORM node:22-alpine AS frontend-builder

WORKDIR /frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
ENV VITE_API_BASE_URL=/api/v1
RUN npm run build

########################
# 2. Backend Builder
########################
FROM python:3.12-slim AS backend-builder

WORKDIR /build

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

COPY backend/requirements.txt ./
RUN pip install --no-cache-dir --no-compile -r requirements.txt \
    && find /usr/local -type d \( -name tests -o -name test -o -name __pycache__ \) -prune -exec rm -rf {} + \
    && find /usr/local -type f \( -name "*.pyc" -o -name "*.pyo" \) -delete

COPY backend/app ./app
RUN find ./app -type d -name __pycache__ -prune -exec rm -rf {} + \
    && find ./app -type f \( -name "*.pyc" -o -name "*.pyo" \) -delete

########################
# 3. Runtime
########################
FROM python:3.12-slim

ARG TARGETARCH
ARG KURA_VERSION=dev

WORKDIR /app

ENV TZ="Asia/Shanghai" \
    DOCKER_ENV=true \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    P115_EXTRACTOR_PATH="/usr/local/bin/7zz" \
    IMMORTAL_VERSION=${KURA_VERSION}

# 配置时区为 Asia/Shanghai
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && ln -snf /usr/share/zoneinfo/Asia/Shanghai /etc/localtime \
    && echo "Asia/Shanghai" > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

# 安装静态 7zzs（支持 amd64 / arm64 + SHA256 校验，来源参考 115tools 官方构建校验）
RUN python - <<'PY'
import hashlib
import io
import os
import platform
import shutil
import tarfile
import urllib.request
from pathlib import Path

RELEASES = {
    "amd64": ("x64", "8ea0fc8a135e7b848e80a4116fe22dff56c8c4518dde1f43cce67f4e340b437a"),
    "x86_64": ("x64", "8ea0fc8a135e7b848e80a4116fe22dff56c8c4518dde1f43cce67f4e340b437a"),
    "arm64": ("arm64", "39f8c9070c300a63c7484d9a983119ef3edf841e1ddf69f1affae29fdec5f612"),
    "aarch64": ("arm64", "39f8c9070c300a63c7484d9a983119ef3edf841e1ddf69f1affae29fdec5f612"),
}
arch = (os.environ.get("TARGETARCH") or platform.machine()).strip().lower()
if arch not in RELEASES:
    raise RuntimeError(f"不支持的架构: {arch}")
pkg_arch, expected_sha256 = RELEASES[arch]
url = f"https://www.7-zip.org/a/7z2601-linux-{pkg_arch}.tar.xz"
with urllib.request.urlopen(url, timeout=60) as resp:
    payload = resp.read(16 * 1024 * 1024)
actual_sha256 = hashlib.sha256(payload).hexdigest()
if actual_sha256 != expected_sha256:
    raise RuntimeError(f"7zzs SHA256 校验失败: expected={expected_sha256}, actual={actual_sha256}")
with tarfile.open(fileobj=io.BytesIO(payload), mode="r:xz") as archive:
    for member, target in (
        ("7zzs", Path("/usr/local/bin/7zz")),
        ("License.txt", Path("/usr/local/share/licenses/7zip/License.txt")),
    ):
        entry = archive.getmember(member)
        if not entry.isfile():
            raise RuntimeError(f"7zzs 包内异常成员: {member}")
        target.parent.mkdir(parents=True, exist_ok=True)
        with archive.extractfile(entry) as src, target.open("wb") as dst:
            shutil.copyfileobj(src, dst)
Path("/usr/local/bin/7zz").chmod(0o755)
PY

COPY --from=backend-builder /usr/local /usr/local
COPY --from=backend-builder /build/app /app/app
COPY --from=frontend-builder /frontend/dist /frontend/dist

RUN printf '%s\n' "${KURA_VERSION}" > /app/.immortal_version \
    && mkdir -p /data

EXPOSE 8000

CMD ["uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000", "--log-level", "warning"]
