"""Read detection boxes from a stored video so summaries can say where objects sit."""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List

from core.evidence import describe_boxes
from core.media_probe import find_upload


def attach_boxes(video_id: str, chunks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Add normalized boxes and a place sentence to each indexed moment.

    Missing files or a detector error leave the chunks unchanged.
    """
    path = find_upload(video_id)
    if not path:
        return chunks
    moments = [moment for chunk in chunks for moment in (chunk.get("moments") or [])]
    if not moments:
        return chunks
    cache_path = os.path.join("uploads", "cache", f"{video_id}_layout.json")
    cached = _read_cache(cache_path)
    times = sorted({round(float(moment["time"]), 3) for moment in moments})
    missing = [stamp for stamp in times if str(stamp) not in cached]
    if missing:
        try:
            cached.update(_detect(path, missing))
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            with open(cache_path, "w", encoding="utf-8") as handle:
                json.dump(cached, handle)
        except Exception as exc:
            print(f"[VIDEO {video_id}] [LAYOUT] skipped: {exc}")
            return chunks
    for moment in moments:
        boxes = cached.get(str(round(float(moment["time"]), 3))) or []
        moment["boxes"] = boxes
        moment["place"] = describe_boxes(boxes)
    return chunks


def _read_cache(path: str) -> Dict[str, Any]:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _detect(path: str, times: List[float]) -> Dict[str, List[Dict[str, Any]]]:
    import cv2
    from ultralytics import YOLO

    model_name = os.getenv("OBJECT_MODEL_ID", "yolov8n.pt")
    threshold = float(os.getenv("YOLO_CONFIDENCE_THRESHOLD", "0.3"))
    model = YOLO(model_name)
    capture = cv2.VideoCapture(path)
    if not capture.isOpened():
        raise RuntimeError("could not open video")
    width = capture.get(cv2.CAP_PROP_FRAME_WIDTH) or 1.0
    height = capture.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1.0
    found: Dict[str, List[Dict[str, Any]]] = {}
    try:
        for stamp in times:
            capture.set(cv2.CAP_PROP_POS_MSEC, stamp * 1000.0)
            ok, frame = capture.read()
            if not ok:
                found[str(stamp)] = []
                continue
            boxes = []
            for result in model(frame, verbose=False):
                for box in result.boxes:
                    confidence = float(box.conf[0])
                    if confidence <= threshold:
                        continue
                    x1, y1, x2, y2 = [float(value) for value in box.xyxy[0].tolist()]
                    boxes.append({
                        "label": result.names[int(box.cls[0])],
                        "confidence": round(confidence, 3),
                        "cx": ((x1 + x2) / 2.0) / width,
                        "cy": ((y1 + y2) / 2.0) / height,
                        "x1": x1 / width,
                        "y1": y1 / height,
                        "x2": x2 / width,
                        "y2": y2 / height,
                    })
            found[str(stamp)] = boxes
    finally:
        capture.release()
    return found
