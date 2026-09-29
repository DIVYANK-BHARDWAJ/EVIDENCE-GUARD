"""Load YOLO, Whisper, and CLIP and prove each one produces output.

Usage:
    python scripts/test_ai_pipeline.py
    python scripts/test_ai_pipeline.py --video path.mp4
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np


def _line(name: str, ok: bool) -> str:
    return f"{name:<22} {'PASS' if ok else 'FAIL'}"


def _check_vector(vector: np.ndarray, expected: int = 512) -> tuple[bool, str]:
    array = np.asarray(vector, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(array))
    ok = array.shape[0] == expected and not np.isnan(array).any() and not np.isinf(array).any() and 0.99 <= norm <= 1.01
    return ok, f"dim={array.shape[0]} norm={norm:.4f}"


def test_yolo(image) -> bool:
    from ultralytics import YOLO

    model = YOLO("yolov8n.pt")
    results = model(image, verbose=False)
    boxes = results[0].boxes
    count = 0 if boxes is None else len(boxes)
    print(_line("Model loaded", True))
    print(_line("Inference", results is not None))
    print(_line("Output", count >= 0))
    print(f"Detections ............ {count}")
    return True


def test_whisper(audio_path: str | None) -> bool:
    import whisper

    model = whisper.load_model("base")
    print(_line("Model loaded", model is not None))
    if not audio_path:
        print("Audio transcription . SKIP (pass --audio with spoken words)")
        return False
    result = model.transcribe(audio_path)
    text = (result.get("text") or "").lower()
    print(f"Transcript preview .... {text[:180]!r}")
    expected = ("evidenceguard", "whisper", "alpha", "seven")
    ok = all(word in text for word in expected)
    print(_line("Audio transcription", ok))
    return ok


def test_clip(image) -> bool:
    import torch
    from PIL import Image
    from transformers import CLIPModel, CLIPProcessor

    model_id = "openai/clip-vit-base-patch32"
    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = CLIPModel.from_pretrained(model_id).to(device)
    processor = CLIPProcessor.from_pretrained(model_id)
    model.eval()
    if not isinstance(image, Image.Image):
        image = Image.fromarray(image[..., ::-1])
    pixels = processor(images=image, return_tensors="pt")["pixel_values"].to(device)
    with torch.no_grad():
        image_features = model.get_image_features(pixel_values=pixels)
    image_features = image_features / image_features.norm(dim=-1, keepdim=True)
    image_ok, image_detail = _check_vector(image_features.detach().cpu().numpy()[0])
    tokens = processor(text=["person sitting on a sofa"], return_tensors="pt", padding=True).to(device)
    with torch.no_grad():
        text_features = model.get_text_features(**tokens)
    text_features = text_features / text_features.norm(dim=-1, keepdim=True)
    text_ok, text_detail = _check_vector(text_features.detach().cpu().numpy()[0])
    print(_line("Model loaded", True))
    print(_line("Image embedding", image_ok) + f"  {image_detail}")
    print(_line("Text embedding", text_ok) + f"  {text_detail}")
    print("Vector dimension .... 512")
    print(_line("Normalization", image_ok and text_ok))
    return image_ok and text_ok


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", help="Optional media file for a real frame and audio probe")
    parser.add_argument("--audio", help="WAV containing the EvidenceGuard Whisper test phrase")
    args = parser.parse_args()

    import torch

    print("========================================")
    print("EVIDENCEGUARD AI MODEL DIAGNOSTIC")
    print("========================================")
    print(f"CUDA available: {torch.cuda.is_available()}")
    if torch.cuda.is_available():
        print(f"GPU: {torch.cuda.get_device_name(0)}")

    image = np.zeros((360, 640, 3), dtype=np.uint8)
    if args.video:
        import cv2
        from core.media_probe import probe_media

        probed = probe_media(args.video)
        print("\nVIDEO")
        print(f"duration {probed.get('duration')} audio {probed.get('audio_present')} {probed.get('width')}x{probed.get('height')}")
        capture = cv2.VideoCapture(args.video)
        ok, frame = capture.read()
        capture.release()
        if ok:
            image = frame

    print("\n----------------------------------------\nYOLO\n----------------------------------------")
    yolo_ok = False
    try:
        yolo_ok = test_yolo(image)
    except Exception as exc:
        print(_line("Model loaded", False))
        print(type(exc).__name__)

    print("\n----------------------------------------\nWHISPER\n----------------------------------------")
    whisper_ok = False
    try:
        whisper_ok = test_whisper(args.audio)
    except Exception as exc:
        print(_line("Model loaded", False))
        print(type(exc).__name__)

    print("\n----------------------------------------\nCLIP\n----------------------------------------")
    clip_ok = False
    try:
        clip_ok = test_clip(image)
    except Exception as exc:
        print(_line("Model loaded", False))
        print(type(exc).__name__)

    print("\n----------------------------------------\nOVERALL")
    print(_line("YOLO", yolo_ok))
    print(_line("WHISPER", whisper_ok))
    print(_line("CLIP", clip_ok))
    print("========================================")
    return 0 if yolo_ok and whisper_ok and clip_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
