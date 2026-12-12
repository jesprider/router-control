# Screen time — small web app for per-kid screen-time allowances.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    DATA_DIR=/data

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY screentime ./screentime
RUN uv sync --frozen --no-dev && rm /usr/local/bin/uv

# Runs as an unprivileged user. Override with `user:` in compose (OMV: PUID/PGID).
RUN useradd --uid 1000 --gid 100 --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data && chown 1000:100 /data
USER 1000:100
VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4).status == 200 else 1)"

CMD ["uvicorn", "screentime.web.app:build", "--factory", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers"]
