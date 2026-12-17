# Koine node. Build:  docker build -t koine-node .
# Docker Hub rate-limited? --build-arg PYTHON_IMAGE=public.ecr.aws/docker/library/python:3.13-slim
# Run:   docker run -e KOINE_NAME=Acme -e KOINE_ENDPOINT=https://koine.acme.com \
#          -v koine-data:/data -p 7420:7420 koine-node
ARG PYTHON_IMAGE=python:3.13-slim
FROM ${PYTHON_IMAGE} AS build
RUN pip install --no-cache-dir "uv>=0.9,<1"
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv
ARG EXTRAS="--extra anthropic --extra mcp --extra hub"
WORKDIR /src
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project ${EXTRAS}
COPY koine ./koine
RUN uv sync --locked --no-dev --no-editable ${EXTRAS}

FROM ${PYTHON_IMAGE}
RUN useradd --system --uid 10001 --home-dir /data koine \
    && mkdir -p /data && chown koine /data && chmod 700 /data
COPY --from=build /opt/venv /opt/venv
COPY deploy/entrypoint.sh /usr/local/bin/koine-entrypoint
ENV PATH=/opt/venv/bin:$PATH KOINE_HOME=/data PYTHONUNBUFFERED=1
USER koine
VOLUME /data
EXPOSE 7420
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request,sys; \
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:7420/koine/v1/health').status==200 else 1)"
ENTRYPOINT ["koine-entrypoint"]
CMD ["serve"]
