FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && useradd --create-home kv \
    && mkdir /data && chown kv /data
USER kv
ARG GIT_SHA=dev
ARG BUILD_TIME=dev
ENV KV_PORT=8080 KV_VERSION=$GIT_SHA KV_BUILT_AT=$BUILD_TIME
CMD exec uvicorn kv.main:app --host 0.0.0.0 --port ${KV_PORT} --no-access-log
