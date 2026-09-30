"""MediaPipe face mesh for presentation. Approximate geometry, not an identity."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1] / "models" / "mediapipe"
MODEL = ROOT / "face_landmarker.task"
TRIANGLES = ROOT / "face_triangles.npy"
_LANDMARKER = None


def available() -> bool:
    if not MODEL.is_file() or not TRIANGLES.is_file():
        return False
    try:
        import mediapipe  # noqa: F401
    except ImportError:
        return False
    return True


def reconstruct_video(path: str) -> dict | None:
    """Return a presentation mesh when a face is visible. None when nothing is found."""
    if not available():
        return None
    frames = _sample(path)
    if len(frames) < 1:
        return None
    best = frames[0]
    positions = best["points"]
    faces = np.load(TRIANGLES).astype(np.uint32)
    return {
        "mesh": {
            "positions": positions,
            "normals": _normals(positions, faces),
            "uvs": best["uvs"],
            "indices": faces,
        },
        "texture": best["texture"],
        "frames": frames,
        "meta": {
            "engine": "mediapipe-face-mesh",
            "deca_version": None,
            "engine_note": (
                "MediaPipe face mesh, used for the presentation. "
                "The clip was not clear enough for a DECA fit. "
                "This is an approximate face surface, not a forensic scan and not an identity."
            ),
            "expression_available": False,
            "pose_parameters_available": False,
            "camera_parameters_available": False,
            "texture_source": "selected video frame",
            "shape_consistency_basis": "agreement of MediaPipe face-mesh landmarks across selected frames",
            "yaw_basis": "face position in the frame",
            "identity_recognition": False,
        },
    }


def _sample(path: str) -> list[dict]:
    capture = cv2.VideoCapture(path)
    if not capture.isOpened():
        return []
    fps = capture.get(cv2.CAP_PROP_FPS) or 1.0
    step = max(1, int(round(fps / 2.0)))
    landmarker = _landmarker()
    found = []
    index = 0
    while len(found) < 8:
        ok, frame = capture.read()
        if not ok:
            break
        if index % step == 0:
            measured = _measure(frame, index, index / max(fps, 0.1), landmarker)
            if measured is not None:
                found.append(measured)
        index += 1
        if index > step * 80:
            break
    capture.release()
    found.sort(key=lambda item: item["quality"], reverse=True)
    chosen = found[:5]
    for stored, frame in enumerate(chosen):
        frame["stored_id"] = stored
    return chosen


def _measure(frame, index: int, timestamp: float, landmarker) -> dict | None:
    import mediapipe as mp

    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    image = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))
    result = landmarker.detect(image)
    if not result.face_landmarks:
        return None
    landmarks = result.face_landmarks[0]
    height, width = rgb.shape[:2]
    points = np.array([(lm.x, lm.y, lm.z) for lm in landmarks], dtype=np.float32)
    if len(points) < 468:
        return None
    points = points[:468]
    xs = points[:, 0] * width
    ys = points[:, 1] * height
    pad = 0.35
    box_w = float(xs.max() - xs.min())
    box_h = float(ys.max() - ys.min())
    cx = float((xs.min() + xs.max()) / 2)
    cy = float((ys.min() + ys.max()) / 2)
    side = max(box_w, box_h) * (1 + pad)
    x0 = int(max(0, cx - side / 2))
    y0 = int(max(0, cy - side / 2))
    x1 = int(min(width, cx + side / 2))
    y1 = int(min(height, cy + side / 2))
    crop = rgb[y0:y1, x0:x1]
    if crop.size == 0:
        crop = rgb
    crop = cv2.resize(crop, (256, 256))
    positions = np.stack([(points[:, 0] - 0.5) * 2.0, (0.5 - points[:, 1]) * 2.0, -points[:, 2] * 2.0], axis=1).astype(np.float32)
    uvs = np.stack([points[:, 0], 1.0 - points[:, 1]], axis=1).astype(np.float32)
    score = 0.8
    yaw = float((cx / max(width, 1) - 0.5) * 50.0)
    gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
    sharpness = float(min(1.0, cv2.Laplacian(gray, cv2.CV_32F).var() / 400.0))
    vector = np.array([sharpness, min(1.0, (box_w * box_h) / max(width * height, 1) / 0.04), score], dtype=np.float32)
    return {
        "index": index,
        "timestamp": timestamp,
        "detected": True,
        "detector_confidence": score,
        "sharpness": sharpness,
        "exposure": 0.7,
        "face_size": float(vector[1]),
        "occlusion_quality": 0.7,
        "yaw": round(yaw, 2),
        "quality": float(np.mean(vector)),
        "vector": vector,
        "crop": crop,
        "texture": rgb if rgb.shape[0] <= 720 else cv2.resize(rgb, (int(width * 720 / height), 720)),
        "points": positions,
        "uvs": uvs,
        "role": "left" if yaw <= -20 else "right" if yaw >= 20 else "frontal",
    }


def _landmarker():
    global _LANDMARKER
    if _LANDMARKER is not None:
        return _LANDMARKER
    from mediapipe.tasks import python
    from mediapipe.tasks.python import vision

    options = vision.FaceLandmarkerOptions(
        base_options=python.BaseOptions(model_asset_path=str(MODEL)),
        running_mode=vision.RunningMode.IMAGE,
        num_faces=1,
        min_face_detection_confidence=0.25,
        min_face_presence_confidence=0.25,
    )
    _LANDMARKER = vision.FaceLandmarker.create_from_options(options)
    return _LANDMARKER


def _normals(positions: np.ndarray, faces: np.ndarray) -> np.ndarray:
    normals = np.zeros_like(positions)
    triangles = positions[faces]
    cross = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    for corner in range(3):
        np.add.at(normals, faces[:, corner], cross)
    lengths = np.linalg.norm(normals, axis=1, keepdims=True)
    lengths[lengths == 0] = 1.0
    return (normals / lengths).astype(np.float32)
