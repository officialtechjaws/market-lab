# One image for the api and sandbox services (different commands, very different privileges: see docker-compose.yml)
# syntax=docker/dockerfile:1
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements-firm.txt requirements-fyers.txt ./
# Optional: behind a TLS-intercepting proxy, pass its CA as the build secret `extra_ca` (see EXTRA_CA_CERT in .env.example).
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then cat /etc/ssl/certs/ca-certificates.crt /run/secrets/extra_ca > /tmp/ca.pem; \
      export PIP_CERT=/tmp/ca.pem; fi; \
    pip install -r requirements-firm.txt && \
    pip install --no-deps fyers-apiv3==3.3.0 && pip install -r requirements-fyers.txt && rm -f /tmp/ca.pem
COPY firm ./firm
COPY lab ./lab
COPY sm ./sm
COPY sx ./sx
COPY app.py ./
COPY web ./web
RUN mkdir -p /app/data /run/sandbox && useradd --uid 10001 --no-create-home appuser && chown appuser /app/data /run/sandbox
USER appuser
EXPOSE 8000
# ONE worker on purpose: the trading loop, kill switch and audit chain live in this process
CMD ["uvicorn", "firm.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
