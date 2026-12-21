########################
# 1. Builder 阶段（生成 pyc）
########################
FROM python:3.11-slim AS builder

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
FROM python:3.11-slim

WORKDIR /app

ARG IMMORTAL_VERSION=dev
ENV TZ="Asia/Shanghai" \
    DOCKER_ENV=true \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    IMMORTAL_VERSION=${IMMORTAL_VERSION}

COPY --from=builder /usr/local /usr/local
COPY --from=builder /build/app ./app
COPY .immortal_version /app/.immortal_version
COPY frontend/dist /frontend/dist

CMD ["uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000", "--log-level", "error"]
