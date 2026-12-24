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
FROM python:3.13-slim AS backend-builder

WORKDIR /build

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

COPY backend/requirements.txt ./
RUN pip install --no-cache-dir --no-compile -r requirements.txt \
    && find /usr/local -type d \( -name tests -o -name test -o -name __pycache__ \) -prune -exec rm -rf {} + \
    && find /usr/local -type f \( -name "*.pyc" -o -name "*.pyo" \) -delete \
    && python -c "from p115client import P115Client; print(P115Client)"

COPY backend/app ./app
RUN find ./app -type d -name __pycache__ -prune -exec rm -rf {} + \
    && find ./app -type f \( -name "*.pyc" -o -name "*.pyo" \) -delete

########################
# 3. Runtime
########################
FROM python:3.13-slim

ARG TARGETARCH
ARG KURA_VERSION=dev

WORKDIR /app

ENV TZ="Asia/Shanghai" \
    DOCKER_ENV=true \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    IMMORTAL_VERSION=${KURA_VERSION}

# 配置时区为 Asia/Shanghai
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && ln -snf /usr/share/zoneinfo/Asia/Shanghai /etc/localtime \
    && echo "Asia/Shanghai" > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

COPY --from=backend-builder /usr/local /usr/local
COPY --from=backend-builder /build/app /app/app
COPY --from=frontend-builder /frontend/dist /frontend/dist

RUN printf '%s\n' "${KURA_VERSION}" > /app/.immortal_version \
    && mkdir -p /data

EXPOSE 8000

CMD ["uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000", "--log-level", "warning"]
