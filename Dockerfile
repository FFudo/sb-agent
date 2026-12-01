# syntax=docker/dockerfile:1
# Small image: slim Python, deps installed into a venv in a build stage, non-root runtime.
FROM python:3.12-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /src
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install . && find /opt/venv -name '__pycache__' -prune -exec rm -rf {} +

FROM python:3.12-slim
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SBAGENT__PATHS__DATA_DIR=/data
RUN groupadd --system --gid 10001 agent \
 && useradd --system --uid 10001 --gid agent --home-dir /data --shell /usr/sbin/nologin agent \
 && mkdir -p /data /config && chown agent:agent /data && chmod 700 /data
COPY --from=build /opt/venv /opt/venv
USER agent
WORKDIR /data
VOLUME ["/data"]
# 8090: upload page + /health, 8765: optional OAuth callback during `agent login`
EXPOSE 8090 8765
# The service writes a heartbeat every loop; works whether or not the upload page is enabled.
HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --retries=3 \
  CMD ["python", "-c", "import json,sys,time; h=json.load(open('/data/heartbeat.json')); sys.exit(0 if time.time()-h['time'] < 1800 else 1)"]
ENTRYPOINT ["agent"]
CMD ["serve"]
