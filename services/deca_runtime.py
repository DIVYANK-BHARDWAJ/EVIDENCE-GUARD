"""DECA inference for a face track. This produces geometry, not an identity."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1] / "models" / "DECA"
DATA = ROOT / "data"
CHECKPOINT = DATA / "deca_model.tar"
FLAME_MODEL = DATA / "generic_model.pkl"
LANDMARKS = DATA / "landmark_embedding.npy"
_MODEL = None


def asset_status() -> dict[str, bool]:
    return {
        "code": (ROOT / "decalib" / "deca.py").is_file(),
        "checkpoint": CHECKPOINT.is_file(),
        "flame_model": FLAME_MODEL.is_file(),
        "landmarks": LANDMARKS.is_file(),
    }


def ready() -> bool:
    return all(asset_status().values())


def engine_note() -> str:
    status = asset_status()
    if ready():
        return "DECA decoded a FLAME mesh from the selected frames."
    if status["checkpoint"] and not status["flame_model"]:
        return (
            "The DECA checkpoint from yfeng95/DECA is installed. "
            "Mesh decode still needs generic_model.pkl from a FLAME 2020 download. "
            "Register at https://flame.is.tue.mpg.de and place that file in models/DECA/data. "
            "Until then this job uses a monocular relief mesh, not a DECA fit."
        )
    return "DECA is not available, so this job uses a monocular relief mesh."


def reconstruct(crops: list[np.ndarray]) -> dict:
    """Run the DECA encoder and FLAME decoder. Crops are RGB uint8 face images."""
    if not ready():
        raise RuntimeError("DECA assets are incomplete")
    model = _load()
    images = _batch(crops, model["device"])
    with model["torch"].no_grad():
        parameters = model["encoder"](images)
        codes = _split(parameters)
        mean_shape = codes["shape"].mean(dim=0, keepdim=True)
        canonical = _decode(model, mean_shape, _zeros_like(codes["exp"]), _zeros_like(codes["pose"]))
        source_exp = codes["exp"][:1]
        source_pose = codes["pose"][:1].clone()
        source_pose[:, :3] = 0
        source = _decode(model, mean_shape, source_exp, source_pose)
    yaws = [_yaw(row) for row in codes["pose"].detach().cpu().numpy()]
    shape_codes = [row.astype(np.float32) for row in codes["shape"].detach().cpu().numpy()]
    texture = np.asarray(Image.open(DATA / "mean_texture.jpg").convert("RGB").resize((256, 256)))
    return {
        "canonical_mesh": _pack(canonical, model["uvs"]),
        "source_mesh": _pack(source, model["uvs"]),
        "texture": texture,
        "yaws": yaws,
        "shape_codes": shape_codes,
        "camera": codes["cam"].detach().cpu().numpy().round(4).tolist(),
        "meta": {
            "engine": "deca",
            "deca_version": "SIGGRAPH 2021 (yfeng95/DECA)",
            "expression_available": True,
            "pose_parameters_available": True,
            "camera_parameters_available": True,
            "texture_source": "FLAME mean texture",
            "shape_consistency_basis": "mean absolute difference of DECA FLAME shape codes",
            "yaw_basis": "yaw from the DECA global pose axis-angle",
            "identity_recognition": False,
        },
    }


def _load() -> dict:
    global _MODEL
    if _MODEL is not None:
        return _MODEL
    import torch

    _allow_chumpy_pickle()
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import torchvision.models as vision_models

    original_resnet50 = vision_models.resnet50

    def _resnet50(*args, **kwargs):
        kwargs.pop("pretrained", None)
        kwargs["weights"] = None
        return original_resnet50(*args, **kwargs)

    vision_models.resnet50 = _resnet50
    from decalib.models.FLAME import FLAME
    from decalib.models.encoders import ResnetEncoder
    from decalib.utils.config import cfg

    device = "cuda" if torch.cuda.is_available() else "cpu"
    cfg.model.flame_model_path = str(FLAME_MODEL)
    cfg.model.flame_lmk_embedding_path = str(LANDMARKS)
    cfg.model.use_tex = False
    encoder = ResnetEncoder(outsize=cfg.model.n_shape + cfg.model.n_tex + cfg.model.n_exp + cfg.model.n_pose + cfg.model.n_cam + cfg.model.n_light)
    checkpoint = torch.load(CHECKPOINT, map_location=device, weights_only=False)
    _copy_weights(encoder, checkpoint["E_flame"])
    encoder.eval().to(device)
    flame = FLAME(cfg.model).to(device).eval()
    _MODEL = {
        "torch": torch,
        "device": device,
        "encoder": encoder,
        "flame": flame,
        "counts": {
            "shape": cfg.model.n_shape,
            "tex": cfg.model.n_tex,
            "exp": cfg.model.n_exp,
            "pose": cfg.model.n_pose,
            "cam": cfg.model.n_cam,
            "light": cfg.model.n_light,
        },
        "uvs": _uvs(int(flame.v_template.shape[0])),
    }
    return _MODEL


def _copy_weights(module, source) -> None:
    current = module.state_dict()
    for key in current:
        if key in source:
            current[key].copy_(source[key])
    module.load_state_dict(current)


def _batch(crops: list[np.ndarray], device: str):
    import torch

    frames = []
    for crop in crops:
        image = np.asarray(Image.fromarray(crop.astype(np.uint8)).resize((224, 224))).astype(np.float32) / 255.0
        frames.append(image.transpose(2, 0, 1))
    return torch.tensor(np.stack(frames), dtype=torch.float32, device=device)


def _split(parameters) -> dict[str, object]:
    counts = _MODEL["counts"]
    codes = {}
    start = 0
    for name in ("shape", "tex", "exp", "pose", "cam", "light"):
        end = start + counts[name]
        codes[name] = parameters[:, start:end]
        start = end
    return codes


def _zeros_like(tensor):
    return tensor.new_zeros((1, tensor.shape[1]))


def _decode(model, shape, expression, pose):
    vertices, _, _ = model["flame"](shape_params=shape, expression_params=expression, pose_params=pose)
    faces = model["flame"].faces_tensor.detach().cpu().numpy().astype(np.uint32)
    return vertices[0].detach().cpu().numpy().astype(np.float32), faces


def _pack(decoded, uvs) -> dict[str, np.ndarray]:
    positions, faces = decoded
    return {
        "positions": positions,
        "normals": _normals(positions, faces),
        "uvs": uvs,
        "indices": faces,
    }


def _normals(positions: np.ndarray, faces: np.ndarray) -> np.ndarray:
    normals = np.zeros_like(positions)
    triangles = positions[faces]
    cross = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    for corner in range(3):
        np.add.at(normals, faces[:, corner], cross)
    lengths = np.linalg.norm(normals, axis=1, keepdims=True)
    lengths[lengths == 0] = 1.0
    return (normals / lengths).astype(np.float32)


def _uvs(count: int) -> np.ndarray:
    obj = DATA / "head_template.obj"
    coords = []
    if obj.is_file():
        for line in obj.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("vt "):
                parts = line.split()
                coords.append((float(parts[1]), float(parts[2])))
    if len(coords) == count:
        return np.asarray(coords, dtype=np.float32)
    angles = np.linspace(0, 1, count, endpoint=False, dtype=np.float32)
    return np.stack([angles, np.full(count, 0.5, dtype=np.float32)], axis=1)


def _yaw(pose: np.ndarray) -> float:
    axis_angle = pose[:3]
    angle = float(np.linalg.norm(axis_angle))
    if angle < 1e-8:
        return 0.0
    axis = axis_angle / angle
    skew = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]], [-axis[1], axis[0], 0]], dtype=np.float64)
    rotation = np.eye(3) + np.sin(angle) * skew + (1 - np.cos(angle)) * (skew @ skew)
    return round(float(np.degrees(np.arctan2(rotation[0, 2], rotation[2, 2]))), 2)


def _allow_chumpy_pickle() -> None:
    """FLAME 2020 pickles were written with chumpy. NumPy 2 removed the aliases chumpy imports."""
    aliases = {
        "bool": bool,
        "int": int,
        "float": float,
        "complex": complex,
        "object": object,
        "str": str,
        "unicode": str,
    }
    for name, value in aliases.items():
        if name not in np.__dict__:
            setattr(np, name, value)
    import chumpy  # noqa: F401
