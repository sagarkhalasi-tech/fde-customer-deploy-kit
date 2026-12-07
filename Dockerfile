FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    FDE_ENV=dev

WORKDIR /app

# Install the package first so this layer is cached when only customer files change
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .

# Customer folders and environment overlays are plain files
COPY configs ./configs
COPY customers ./customers

# Run as a normal user, not root
RUN useradd --create-home --uid 10001 fde && mkdir -p /app/reports && chown fde /app/reports
USER fde

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"

CMD ["fde-kit", "--root", "/app", "serve", "--host", "0.0.0.0", "--port", "8000"]
