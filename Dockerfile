# Single-container deployment tuned for Railway Free (1 worker, lazy-loaded ONNX)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_SYSTEM_PYTHON=1 \
    ORDERDESK_DATA_DIR=/app/data

RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    tesseract-ocr-eng \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

RUN pip install --no-cache-dir uv

COPY pyproject.toml PLAN.md ./
COPY orderdesk ./orderdesk
COPY eval ./eval

RUN uv pip install --no-cache .

RUN mkdir -p /app/data

EXPOSE 8000

# Single uvicorn worker to stay safely inside Railway Free RAM limits;
# fastembed ONNX session is lazy-loaded on first semantic query.
CMD ["sh", "-c", "uvicorn orderdesk.app:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
