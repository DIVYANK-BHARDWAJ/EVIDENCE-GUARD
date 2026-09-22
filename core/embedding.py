"""Shared CLIP text embedding.

Both the HTTP search endpoint (api/main.py) and the MCP server reuse this so the
query-encoding path lives in exactly one place. The model is loaded lazily on
first use and cached at module scope, mirroring the original endpoint behaviour
(CPU by default, CUDA when available).
"""
import os
from threading import Lock
from typing import List, Optional

import torch
from transformers import CLIPModel, CLIPProcessor

MODEL_ID = os.getenv("CLIP_MODEL_ID", "openai/clip-vit-base-patch32")
DEVICE = "cuda" if torch.cuda.is_available() else "cpu"

_model: Optional[CLIPModel] = None
_processor: Optional[CLIPProcessor] = None
_load_lock = Lock()


def _ensure_loaded() -> None:
    global _model, _processor
    if _model is not None and _processor is not None:
        return
    with _load_lock:
        if _model is None or _processor is None:
            _model = CLIPModel.from_pretrained(MODEL_ID).to(DEVICE)
            _processor = CLIPProcessor.from_pretrained(MODEL_ID)


def is_loaded() -> bool:
    return _model is not None and _processor is not None


def embed_query_text(query_text: str) -> List[float]:
    """Encode a text query into a normalized CLIP embedding vector.

    Raises RuntimeError if the model cannot be loaded so callers can surface a
    clean 503 instead of an opaque transformers error.
    """
    try:
        _ensure_loaded()
    except Exception as e:  # pragma: no cover - depends on model weights being available
        raise RuntimeError(f"Embedding model unavailable: {e}") from e

    inputs = _processor(text=[query_text], return_tensors="pt", padding=True).to(DEVICE)
    with torch.no_grad():
        text_features = _model.get_text_features(**inputs)
    text_features = text_features / text_features.norm(dim=-1, keepdim=True)
    return text_features.cpu().numpy()[0].tolist()
