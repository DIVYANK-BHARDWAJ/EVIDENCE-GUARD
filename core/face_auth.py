"""Local operator face authentication.

This module matches webcam frames against biometric templates of consenting
EvidenceGuard users. It is not an evidence-analysis component: callers must
never pass CCTV or bodycam frames into it, and it does not read Qdrant.
"""

from __future__ import annotations

import io
import os
import threading
from dataclasses import dataclass

import numpy as np
from PIL import Image, UnidentifiedImageError

MODEL_NAME = "facenet-pytorch/InceptionResnetV1"
MODEL_VERSION = "vggface2"
DETECTOR_NAME = "facenet-pytorch/MTCNN"
EMBEDDING_DIMENSION = 512

# FaceNet cosine similarity on aligned faces. These defaults are a starting
# point for a small enrolled set and must be calibrated on real operators.
DEFAULT_MATCH_THRESHOLD = 0.65
DEFAULT_MATCH_MARGIN = 0.08

_MIN_FACE_AREA_RATIO = 0.015
_MIN_SHARPNESS = 6.0
_MIN_BRIGHTNESS = 40.0
_MAX_BRIGHTNESS = 220.0


class FaceAuthError(Exception):
    code = "FACE_AUTH_ERROR"
    status_code = 400

    def __init__(self, message: str, sample_index: int | None = None):
        super().__init__(message)
        self.sample_index = sample_index


class InvalidFaceImage(FaceAuthError):
    code = "INVALID_IMAGE"


class NoFaceDetected(FaceAuthError):
    code = "NO_FACE_DETECTED"


class MultipleFacesDetected(FaceAuthError):
    code = "MULTIPLE_FACES_DETECTED"


class PoorFaceQuality(FaceAuthError):
    code = "POOR_FACE_QUALITY"


class FaceNotVerified(FaceAuthError):
    code = "FACE_NOT_VERIFIED"
    status_code = 401


class FaceModelUnavailable(FaceAuthError):
    code = "FACE_MODEL_UNAVAILABLE"
    status_code = 500


class FaceAuthDisabled(FaceAuthError):
    code = "FACE_AUTH_DISABLED"
    status_code = 503


@dataclass
class GalleryEntry:
    user_id: int
    vectors: np.ndarray  # shape (samples, dimension), L2-normalized


def face_auth_enabled() -> bool:
    return os.getenv("FACE_AUTH_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}


def liveness_enabled() -> bool:
    return os.getenv("FACE_LIVENESS_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}


def match_threshold() -> float:
    return float(os.getenv("FACE_MATCH_THRESHOLD", str(DEFAULT_MATCH_THRESHOLD)))


def match_margin() -> float:
    return float(os.getenv("FACE_MATCH_MARGIN", str(DEFAULT_MATCH_MARGIN)))


def max_image_bytes() -> int:
    return int(float(os.getenv("FACE_MAX_IMAGE_MB", "5")) * 1024 * 1024)


def l2_normalize(vector: np.ndarray) -> np.ndarray:
    array = np.asarray(vector, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(array))
    if norm < 1e-8:
        raise PoorFaceQuality("Face embedding could not be normalized")
    return array / norm


def cosine_similarity(left: np.ndarray, right: np.ndarray) -> float:
    a = l2_normalize(left)
    b = l2_normalize(right)
    return float(np.dot(a, b))


def pack_embeddings(vectors: np.ndarray, dimension: int = EMBEDDING_DIMENSION) -> bytes:
    """Serialize float32 templates. Never uses pickle."""
    array = np.asarray(vectors, dtype=np.float32)
    if array.ndim != 2 or dimension <= 0 or array.shape[1] != dimension:
        raise ValueError("unexpected embedding shape")
    return array.tobytes()


def unpack_embeddings(blob: bytes, dimension: int, sample_count: int) -> np.ndarray:
    expected = sample_count * dimension * np.dtype(np.float32).itemsize
    if dimension <= 0 or sample_count <= 0 or len(blob) != expected:
        raise ValueError("biometric template failed validation")
    array = np.frombuffer(blob, dtype=np.float32).reshape(sample_count, dimension).copy()
    return array


def _fernet():
    key = os.getenv("FACE_EMBEDDING_ENCRYPTION_KEY", "").strip()
    if not key:
        return None
    from cryptography.fernet import Fernet, InvalidToken

    try:
        return Fernet(key.encode("utf-8")), InvalidToken
    except (ValueError, TypeError) as exc:
        raise FaceModelUnavailable("Biometric template store is unavailable") from exc


def seal_template(blob: bytes) -> tuple[bytes, bool]:
    """Encrypt templates when a Fernet key is configured. Otherwise store raw float32 bytes."""
    fernet = _fernet()
    if fernet is None:
        return blob, False
    cipher, _invalid = fernet
    return cipher.encrypt(blob), True


def open_template(blob: bytes, encrypted: bool) -> bytes:
    if not encrypted:
        return blob
    fernet = _fernet()
    if fernet is None:
        raise FaceModelUnavailable("Biometric template store is unavailable")
    cipher, invalid = fernet
    try:
        return cipher.decrypt(blob)
    except invalid as exc:
        raise FaceModelUnavailable("Biometric template store is unavailable") from exc


def best_match(probe: np.ndarray, gallery: list[GalleryEntry]) -> tuple[int | None, str]:
    """Return (user_id, reason).

    A match requires the best cosine score to clear FACE_MATCH_THRESHOLD and
    to lead the runner-up by FACE_MATCH_MARGIN. The reason is for the audit
    log only and must not be shown to the operator.
    """
    if not gallery:
        return None, "low_confidence"

    scored: list[tuple[float, int]] = []
    for entry in gallery:
        if entry.vectors.size == 0:
            continue
        similarities = [cosine_similarity(probe, row) for row in entry.vectors]
        scored.append((max(similarities), entry.user_id))

    if not scored:
        return None, "low_confidence"

    scored.sort(key=lambda item: item[0], reverse=True)
    best_score, best_user = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else -1.0
    if best_score < match_threshold():
        return None, "low_confidence"
    if second_score >= 0 and (best_score - second_score) < match_margin():
        return None, "low_confidence"
    return best_user, "matched"


def select_face_index(boxes: np.ndarray, probs: np.ndarray) -> int:
    """Pick the operator sitting at the webcam: the largest confident face.

    People farther back in the room are ignored. This does not identify them.
    """
    confident = [i for i, prob in enumerate(probs) if prob is not None and float(prob) >= 0.90]
    if not confident:
        raise NoFaceDetected("No face detected")
    if len(confident) == 1:
        return confident[0]

    def area(index: int) -> float:
        x1, y1, x2, y2 = [float(value) for value in boxes[index][:4]]
        return max(0.0, x2 - x1) * max(0.0, y2 - y1)

    return max(confident, key=area)


def validate_face_quality(image: Image.Image, box: np.ndarray) -> None:
    """Reject captures that are too small, blurry, or poorly exposed."""
    width, height = image.size
    x1, y1, x2, y2 = [float(v) for v in box[:4]]
    box_w = max(0.0, x2 - x1)
    box_h = max(0.0, y2 - y1)
    if width <= 0 or height <= 0 or (box_w * box_h) / float(width * height) < _MIN_FACE_AREA_RATIO:
        raise PoorFaceQuality("Move closer to the camera")

    crop = image.crop((
        max(0, int(x1)),
        max(0, int(y1)),
        min(width, int(x2)),
        min(height, int(y2)),
    ))
    gray = np.asarray(crop.convert("L"), dtype=np.float32)
    if gray.size == 0:
        raise PoorFaceQuality("Face crop was empty")
    brightness = float(gray.mean())
    if brightness < _MIN_BRIGHTNESS or brightness > _MAX_BRIGHTNESS:
        raise PoorFaceQuality("Adjust the lighting and try again")
    # Variance of a simple Laplacian approximates focus without extra models.
    laplacian = (
        -4 * gray[1:-1, 1:-1]
        + gray[:-2, 1:-1]
        + gray[2:, 1:-1]
        + gray[1:-1, :-2]
        + gray[1:-1, 2:]
    ) if gray.shape[0] >= 3 and gray.shape[1] >= 3 else gray
    if float(laplacian.var()) < _MIN_SHARPNESS:
        raise PoorFaceQuality("Hold still so the image is sharp")


def yaw_proxy(landmarks: np.ndarray) -> float:
    """Horizontal nose offset relative to the eye midpoint. Sign follows the image axis."""
    points = np.asarray(landmarks, dtype=np.float32)
    left_eye, right_eye, nose = points[0], points[1], points[2]
    midpoint = (left_eye[0] + right_eye[0]) / 2.0
    eye_distance = abs(float(right_eye[0] - left_eye[0])) + 1e-6
    return float((nose[0] - midpoint) / eye_distance)


def liveness_pose_changed(yaws: list[float], direction: str) -> bool:
    """Lightweight challenge check. This is not presentation-attack detection."""
    if len(yaws) < 2 or direction not in {"left", "right"}:
        return False
    delta = yaws[-1] - yaws[0]
    minimum = 0.12
    if direction == "left":
        return delta <= -minimum
    return delta >= minimum


class FaceAuthenticationService:
    """Lazy MTCNN + InceptionResnetV1. One instance is reused across requests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ready = False
        self._mtcnn = None
        self._resnet = None
        self._device = "cpu"

    def load_models(self) -> None:
        if self._ready:
            return
        with self._lock:
            if self._ready:
                return
            try:
                import torch
                from facenet_pytorch import InceptionResnetV1, MTCNN
            except Exception as exc:
                raise FaceModelUnavailable("Face model is unavailable") from exc

            self._device = "cuda" if torch.cuda.is_available() else "cpu"
            try:
                self._mtcnn = MTCNN(
                    image_size=160,
                    margin=14,
                    keep_all=True,
                    post_process=True,
                    device=self._device,
                )
                self._resnet = InceptionResnetV1(pretrained=MODEL_VERSION).eval().to(self._device)
                with torch.inference_mode():
                    dummy = torch.zeros(1, 3, 160, 160, device=self._device)
                    dimension = int(self._resnet(dummy).shape[-1])
                if dimension != EMBEDDING_DIMENSION:
                    raise FaceModelUnavailable("Face model is unavailable")
            except FaceModelUnavailable:
                raise
            except Exception as exc:
                raise FaceModelUnavailable("Face model is unavailable") from exc
            self._ready = True

    def extract_embedding(self, image_bytes: bytes, sample_index: int | None = None) -> np.ndarray:
        """Detect one face, check quality, and return one L2-normalized embedding."""
        if not face_auth_enabled():
            raise FaceAuthDisabled("Face authentication is disabled")
        image = _decode_image(image_bytes, sample_index)
        self.load_models()
        boxes, probs, _landmarks = self._detect(image)

        if boxes is None or len(boxes) == 0:
            raise NoFaceDetected("No face detected", sample_index=sample_index)
        try:
            index = select_face_index(boxes, probs)
        except FaceAuthError as exc:
            exc.sample_index = sample_index
            raise
        box = boxes[index]
        try:
            validate_face_quality(image, box)
        except PoorFaceQuality as exc:
            exc.sample_index = sample_index
            raise

        aligned = _align_face(image, box, self._mtcnn)
        with self._lock:
            import torch

            with torch.inference_mode():
                embedding = self._resnet(aligned.unsqueeze(0).to(self._device))
            vector = embedding[0].detach().cpu().numpy()
        return l2_normalize(vector)

    def measure_yaw(self, image_bytes: bytes) -> float:
        """Return a horizontal pose proxy for the single face in a challenge frame."""
        image = _decode_image(image_bytes, None)
        self.load_models()
        boxes, probs, landmarks = self._detect(image)
        if landmarks is None or boxes is None or len(boxes) == 0:
            raise NoFaceDetected("No face detected")
        index = select_face_index(boxes, probs)
        return yaw_proxy(landmarks[index])

    def _detect(self, image: Image.Image):
        try:
            return self._mtcnn.detect(image, landmarks=True)
        except FaceAuthError:
            raise
        except Exception as exc:
            raise FaceModelUnavailable("Face model is unavailable") from exc

    def model_metadata(self) -> dict[str, str | int]:
        return {
            "model_name": MODEL_NAME,
            "model_version": MODEL_VERSION,
            "detector_name": DETECTOR_NAME,
            "embedding_dimension": EMBEDDING_DIMENSION,
        }


def _decode_image(image_bytes: bytes, sample_index: int | None) -> Image.Image:
    if not image_bytes:
        raise InvalidFaceImage("Image was empty", sample_index=sample_index)
    if len(image_bytes) > max_image_bytes():
        error = InvalidFaceImage("Image is too large", sample_index=sample_index)
        error.code = "IMAGE_TOO_LARGE"
        error.status_code = 413
        raise error
    try:
        image = Image.open(io.BytesIO(image_bytes))
        image.load()
        return image.convert("RGB")
    except (UnidentifiedImageError, OSError) as exc:
        raise InvalidFaceImage("Image could not be read", sample_index=sample_index) from exc


def _align_face(image: Image.Image, box: np.ndarray, mtcnn) -> "torch.Tensor":
    """Use MTCNN's face extractor so enrollment and login share one crop."""
    from facenet_pytorch.models.mtcnn import fixed_image_standardization
    from facenet_pytorch.models.utils.detect_face import extract_face

    face = extract_face(image, box, image_size=160, margin=14, save_path=None)
    if getattr(mtcnn, "post_process", True):
        face = fixed_image_standardization(face)
    return face


_service: FaceAuthenticationService | None = None
_service_lock = threading.Lock()


def get_face_service() -> FaceAuthenticationService:
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                _service = FaceAuthenticationService()
    return _service
