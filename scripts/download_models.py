#!/usr/bin/env python3
"""Pre-download the reranker model so the API container starts instantly.

Usage (run from the project root):
    python scripts/download_models.py

The model is saved to ./volumes/hf_cache/ which is mounted into the
container at /root/.cache/huggingface/.  On subsequent API starts the
FlagReranker constructor finds the cached weights and skips the download.
"""

import os
import sys

# Point the HuggingFace cache to the Docker-mounted volume path
CACHE_DIR = os.path.join(os.path.dirname(__file__), "..", "volumes", "hf_cache")
CACHE_DIR = os.path.abspath(CACHE_DIR)
os.makedirs(CACHE_DIR, exist_ok=True)
os.environ["HF_HOME"] = CACHE_DIR

MODEL_NAME = "BAAI/bge-reranker-v2-m3"


def main() -> None:
    print(f"Cache directory : {CACHE_DIR}")
    print(f"Downloading model: {MODEL_NAME}")
    print("(this is ~1.1 GB, may take a few minutes on first run)\n")

    try:
        from huggingface_hub import snapshot_download

        snapshot_download(
            repo_id=MODEL_NAME,
            cache_dir=os.path.join(CACHE_DIR, "hub"),
        )
    except ImportError:
        # Fallback: use transformers AutoModel which also caches
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        AutoTokenizer.from_pretrained(MODEL_NAME, cache_dir=os.path.join(CACHE_DIR, "hub"))
        AutoModelForSequenceClassification.from_pretrained(
            MODEL_NAME, cache_dir=os.path.join(CACHE_DIR, "hub")
        )

    print(f"\n✅ Model '{MODEL_NAME}' cached in {CACHE_DIR}")
    print("   The API container will start instantly on next 'docker compose up'.")


if __name__ == "__main__":
    main()
