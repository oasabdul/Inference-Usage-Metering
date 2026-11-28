FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PAI_LOG_FORMAT=json \
    PAI_LOG_LEVEL=info \
    PAI_CONFIG_FILE=/app/config.yaml

WORKDIR /app

RUN groupadd --system --gid 10001 metering \
    && useradd --system --uid 10001 --gid metering --home-dir /app metering

COPY pyproject.toml README.md VERSION LICENSE ./
COPY src ./src
COPY --chown=metering:metering examples/config.yaml /app/config.yaml
COPY --chown=metering:metering docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

RUN chmod 0755 /usr/local/bin/docker-entrypoint.sh \
    && pip install '.[redis]' \
    && mkdir -p /app/data \
    && chown -R metering:metering /app

USER metering

EXPOSE 8081

HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8081/ready', timeout=2).read()"]

ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["serve", "--config", "/app/config.yaml", "--host", "0.0.0.0"]