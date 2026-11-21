# syntax=docker/dockerfile:1.7
# ---------- builder ----------
FROM python:3.12-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /build
RUN pip install --upgrade pip uv
COPY pyproject.toml README.md ./
COPY app ./app
RUN uv venv /opt/venv && VIRTUAL_ENV=/opt/venv uv pip install .

# ---------- runtime ----------
FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/opt/venv/bin:$PATH"
# Tesseract (with English data) is the OCR engine; PDF pages are rendered by pypdfium2.
# Add more languages with e.g. tesseract-ocr-fra and set DV_OCR_LANGUAGES=eng+fra.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng curl \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system vault && useradd --system --gid vault --home /app vault \
 && mkdir -p /data/storage && chown -R vault:vault /data
WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY --chown=vault:vault app ./app
COPY --chown=vault:vault migrations ./migrations
COPY --chown=vault:vault alembic.ini ./
COPY --chown=vault:vault docker/entrypoint.sh /entrypoint.sh
RUN chmod 0755 /entrypoint.sh
USER vault
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8000/health || exit 1
ENTRYPOINT ["/entrypoint.sh"]
CMD ["api"]
