# Night Watch API (also runs the private MCP server with a different command).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    AUDIT_DIR=/data/audit NW_RECORDED_RULES=/app/fixtures/recorded_rules.json

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
COPY fixtures ./fixtures
COPY tools ./tools

RUN useradd --create-home --uid 10001 nightwatch && mkdir -p /data/audit && chown -R nightwatch /data
USER nightwatch

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"

# One worker: all session state lives in this process.
CMD ["uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", \
     "--timeout-keep-alive", "30", "--no-server-header", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
