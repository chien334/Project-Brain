FROM python:3.12-slim

ARG OCR_EXTRA=ocr-onnx

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PB_HOST=0.0.0.0 \
    PB_PORT=8080

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    git \
    libgl1 \
    libglib2.0-0 \
    libgomp1 \
    tesseract-ocr \
    tesseract-ocr-eng \
    tesseract-ocr-vie \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY src ./src
COPY extensions_mcp ./extensions_mcp

RUN pip install --upgrade pip && \
    pip install -e ".[${OCR_EXTRA}]"

RUN mkdir -p /app/data/doc_blobs /workspace

EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD curl -fsS http://127.0.0.1:8080/health || exit 1

CMD ["python", "-m", "projectbrain.main", "serve"]
