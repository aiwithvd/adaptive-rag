FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# System deps: build tools for native wheels, libgomp for torch/FlagEmbedding,
# zlib1g-dev for zlib-state (transitive dep of FlagEmbedding).
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential libgomp1 curl zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

# Install PyTorch first (CPU-only, constrained version range avoids
# pulling multi-GB NVIDIA/CUDA packages on aarch64).
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir "torch>=2.1.0,<2.6"

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY skills ./skills

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
