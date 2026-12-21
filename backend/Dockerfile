########################
# 1. Builder 阶段（生成 pyc）
########################
FROM python:3.12-slim AS builder

WORKDIR /build

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

COPY requirements.txt .
RUN pip install --no-cache-dir --no-compile -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/ \
    && find /usr/local -type d \( -name tests -o -name test -o -name __pycache__ \) -prune -exec rm -rf {} + \
    && find /usr/local -type f \( -name "*.pyc" -o -name "*.pyo" \) -delete

COPY app ./app
RUN python -m compileall -b app \
    && find app -name "*.py" -delete \
    && find app -type d -empty -delete

########################
# 2. Runtime 阶段
########################
FROM python:3.12-slim

ARG TARGETARCH
WORKDIR /app

ARG IMMORTAL_VERSION=dev
ENV TZ="Asia/Shanghai" \
    DOCKER_ENV=true \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    P115_EXTRACTOR_PATH="/usr/local/bin/7zz" \
    IMMORTAL_VERSION=${IMMORTAL_VERSION}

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

COPY --from=builder /usr/local /usr/local
COPY --from=builder /build/app ./app
COPY .immortal_version /app/.immortal_version
COPY frontend/dist /frontend/dist

CMD ["uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000", "--log-level", "error"]
