"""Mesh export and reconstruction-quality math. Not an identity score."""

from __future__ import annotations

import json
import os
import struct
from pathlib import Path

import numpy as np
from PIL import Image


def _weight(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def quality_weights() -> dict[str, float]:
    return {
        "sharpness": _weight("RECON_W_SHARPNESS", 0.20),
        "face_size": _weight("RECON_W_FACE_SIZE", 0.15),
        "exposure": _weight("RECON_W_EXPOSURE", 0.15),
        "pose_coverage": _weight("RECON_W_POSE", 0.15),
        "occlusion_quality": _weight("RECON_W_OCCLUSION", 0.15),
        "detector_confidence": _weight("RECON_W_DETECTOR", 0.10),
        "shape_consistency": _weight("RECON_W_CONSISTENCY", 0.10),
    }


def quality_label(score: float) -> str:
    high = _weight("RECON_QUALITY_HIGH", 0.80)
    medium = _weight("RECON_QUALITY_MEDIUM", 0.60)
    if score >= high:
        return "HIGH"
    if score >= medium:
        return "MEDIUM"
    return "LOW"


def combine_quality(parts: dict[str, float]) -> float:
    weights = quality_weights()
    total = sum(weights.values()) or 1.0
    score = sum(weights[key] * float(parts.get(key, 0.0)) for key in weights)
    return max(0.0, min(1.0, score / total))


def shape_consistency(vectors: list[np.ndarray]) -> float | None:
    """1 means the selected frames look alike. This is not a FLAME shape-code distance."""
    if len(vectors) < 2:
        return None
    stacked = [np.asarray(item, dtype=np.float32).ravel() for item in vectors]
    distances = []
    for index, left in enumerate(stacked):
        for right in stacked[index + 1 :]:
            distances.append(float(np.mean(np.abs(left - right))))
    mean_distance = float(np.mean(distances))
    return max(0.0, min(1.0, 1.0 - mean_distance))


def consistency_label(value: float | None) -> str:
    if value is None:
        return "UNKNOWN"
    return quality_label(value)


def pose_coverage(yaws: list[float]) -> str:
    """GOOD only when a frontal view and both sides are actually measured."""
    if not yaws:
        return "LIMITED"
    frontal = any(abs(yaw) <= 15 for yaw in yaws)
    left = any(yaw <= -20 for yaw in yaws)
    right = any(yaw >= 20 for yaw in yaws)
    if frontal and left and right:
        return "GOOD"
    return "LIMITED"


def build_head_mesh(texture: np.ndarray, rows: int = 16, cols: int = 24) -> dict[str, np.ndarray]:
    """UV sphere displaced slightly by the face image so the viewer has real geometry."""
    gray = texture.mean(axis=2).astype(np.float32) / 255.0 if texture.ndim == 3 else texture.astype(np.float32) / 255.0
    height, width = gray.shape
    positions = []
    normals_seed = []
    uvs = []
    for row in range(rows + 1):
        v = row / rows
        theta = v * np.pi
        for col in range(cols + 1):
            u = col / cols
            phi = u * 2 * np.pi
            sample_y = min(height - 1, int(v * (height - 1)))
            sample_x = min(width - 1, int(((u + 0.25) % 1.0) * (width - 1)))
            relief = float(gray[sample_y, sample_x])
            radius = 1.0 + (relief - 0.5) * 0.18
            x = radius * np.sin(theta) * np.cos(phi)
            y = radius * np.cos(theta)
            z = radius * np.sin(theta) * np.sin(phi)
            positions.append((x, y, z))
            normals_seed.append((np.sin(theta) * np.cos(phi), np.cos(theta), np.sin(theta) * np.sin(phi)))
            uvs.append((u, 1.0 - v))
    indices = []
    stride = cols + 1
    for row in range(rows):
        for col in range(cols):
            a = row * stride + col
            b = a + 1
            c = a + stride
            d = c + 1
            indices.append((a, c, b))
            indices.append((b, c, d))
    return {
        "positions": np.asarray(positions, dtype=np.float32),
        "normals": _unit(np.asarray(normals_seed, dtype=np.float32)),
        "uvs": np.asarray(uvs, dtype=np.float32),
        "indices": np.asarray(indices, dtype=np.uint32),
    }


def _unit(vectors: np.ndarray) -> np.ndarray:
    lengths = np.linalg.norm(vectors, axis=1, keepdims=True)
    lengths[lengths == 0] = 1.0
    return vectors / lengths


def validate_mesh(mesh: dict[str, np.ndarray]) -> None:
    positions = mesh["positions"]
    indices = mesh["indices"]
    if positions.size == 0 or indices.size == 0:
        raise ValueError("empty mesh")
    if not np.isfinite(positions).all():
        raise ValueError("non-finite vertices")
    if int(indices.max()) >= len(positions) or int(indices.min()) < 0:
        raise ValueError("face index out of range")


def write_obj(directory: Path, mesh: dict[str, np.ndarray]) -> None:
    validate_mesh(mesh)
    positions = mesh["positions"]
    normals = mesh["normals"]
    uvs = mesh["uvs"]
    lines = [
        "mtllib mesh.mtl",
        "o face_track",
        "usemtl face",
    ]
    for x, y, z in positions:
        lines.append(f"v {x:.6f} {y:.6f} {z:.6f}")
    for u, v in uvs:
        lines.append(f"vt {u:.6f} {v:.6f}")
    for x, y, z in normals:
        lines.append(f"vn {x:.6f} {y:.6f} {z:.6f}")
    for a, b, c in mesh["indices"]:
        lines.append(f"f {a+1}/{a+1}/{a+1} {b+1}/{b+1}/{b+1} {c+1}/{c+1}/{c+1}")
    (directory / "mesh.obj").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (directory / "mesh.mtl").write_text(
        "newmtl face\nKa 0.2 0.2 0.2\nKd 1 1 1\nmap_Kd texture.png\nillum 2\n",
        encoding="utf-8",
    )


def write_texture(directory: Path, image: np.ndarray) -> None:
    rgb = image[:, :, :3] if image.ndim == 3 else np.repeat(image[:, :, None], 3, axis=2)
    Image.fromarray(rgb.astype(np.uint8), mode="RGB").save(directory / "texture.png")


def write_glb(directory: Path, mesh: dict[str, np.ndarray], png: bytes | None, name: str = "mesh.glb") -> None:
    validate_mesh(mesh)
    positions = np.ascontiguousarray(mesh["positions"], dtype=np.float32)
    normals = np.ascontiguousarray(mesh["normals"], dtype=np.float32)
    uvs = np.ascontiguousarray(mesh["uvs"], dtype=np.float32)
    indices = np.ascontiguousarray(mesh["indices"].reshape(-1), dtype=np.uint32)
    chunks = [positions.tobytes(), normals.tobytes(), uvs.tobytes(), indices.tobytes()]
    if png:
        chunks.append(png)
    views = []
    offset = 0
    blobs = []
    for blob in chunks:
        pad = (4 - (offset % 4)) % 4
        blobs.append(b"\x00" * pad + blob)
        views.append({"byteOffset": offset + pad, "byteLength": len(blob)})
        offset += pad + len(blob)
    binary = b"".join(blobs)
    accessors = [
        _accessor(0, len(positions), "VEC3", 5126, positions.min(axis=0), positions.max(axis=0)),
        _accessor(1, len(normals), "VEC3", 5126),
        _accessor(2, len(uvs), "VEC2", 5126),
        _accessor(3, len(indices), "SCALAR", 5125),
    ]
    primitive = {"attributes": {"POSITION": 0, "NORMAL": 1, "TEXCOORD_0": 2}, "indices": 3, "material": 0}
    material = {"doubleSided": True, "pbrMetallicRoughness": {"metallicFactor": 0.0, "roughnessFactor": 0.8}}
    images = []
    textures = []
    if png:
        views[4]["buffer"] = 0
        images = [{"bufferView": 4, "mimeType": "image/png"}]
        textures = [{"source": 0}]
        material["pbrMetallicRoughness"]["baseColorTexture"] = {"index": 0}
    else:
        material["pbrMetallicRoughness"]["baseColorFactor"] = [0.72, 0.78, 0.74, 1.0]
    for view in views:
        view["buffer"] = 0
    document = {
        "asset": {"version": "2.0", "generator": "EvidenceGuard"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": [primitive]}],
        "materials": [material],
        "accessors": accessors,
        "bufferViews": views,
        "buffers": [{"byteLength": len(binary)}],
    }
    if images:
        document["images"] = images
        document["textures"] = textures
    raw_length = len(binary)
    document["buffers"][0]["byteLength"] = raw_length
    payload = json.dumps(document, separators=(",", ":")).encode("utf-8")
    payload += b" " * ((4 - (len(payload) % 4)) % 4)
    binary += b"\x00" * ((4 - (raw_length % 4)) % 4)
    total = 12 + 8 + len(payload) + 8 + len(binary)
    glb = b"glTF" + struct.pack("<II", 2, total)
    glb += struct.pack("<I", len(payload)) + b"JSON" + payload
    glb += struct.pack("<I", len(binary)) + b"BIN\x00" + binary
    (directory / name).write_bytes(glb)


def _accessor(view: int, count: int, kind: str, component: int, minimum=None, maximum=None) -> dict:
    row = {"bufferView": view, "componentType": component, "count": count, "type": kind}
    if minimum is not None:
        row["min"] = [float(value) for value in minimum]
        row["max"] = [float(value) for value in maximum]
    return row


def glb_is_valid(path: Path) -> bool:
    data = path.read_bytes()
    if len(data) < 20 or data[:4] != b"glTF":
        return False
    version, length = struct.unpack_from("<II", data, 4)
    return version == 2 and length == len(data)


def render_preview(mesh: dict[str, np.ndarray], texture: np.ndarray, yaw_degrees: float) -> Image.Image:
    """Small software render used for the canonical preview images."""
    positions = mesh["positions"]
    yaw = np.deg2rad(yaw_degrees)
    rotation = np.array([[np.cos(yaw), 0, np.sin(yaw)], [0, 1, 0], [-np.sin(yaw), 0, np.cos(yaw)]], dtype=np.float32)
    rotated = positions @ rotation.T
    projected = rotated[:, [0, 1]]
    depth = rotated[:, 2]
    span = max(float(np.max(np.abs(projected))) * 1.3, 0.1)
    size = 96
    image = np.zeros((size, size, 3), dtype=np.uint8)
    zbuffer = np.full((size, size), -1e9, dtype=np.float32)
    rgb = texture[:, :, :3]
    for tri in mesh["indices"]:
        pts = projected[list(tri)]
        zs = depth[list(tri)]
        pixels = np.stack([
            (pts[:, 0] / span + 1) * 0.5 * (size - 1),
            (1 - (pts[:, 1] / span + 1) * 0.5) * (size - 1),
        ], axis=1)
        min_x = max(int(np.floor(pixels[:, 0].min())), 0)
        max_x = min(int(np.ceil(pixels[:, 0].max())), size - 1)
        min_y = max(int(np.floor(pixels[:, 1].min())), 0)
        max_y = min(int(np.ceil(pixels[:, 1].max())), size - 1)
        if max_x <= min_x or max_y <= min_y:
            continue
        for y in range(min_y, max_y + 1):
            for x in range(min_x, max_x + 1):
                bary = _barycentric(pixels, np.array([x + 0.5, y + 0.5], dtype=np.float32))
                if bary is None or (bary < -0.001).any():
                    continue
                z = float(bary @ zs)
                if z <= zbuffer[y, x]:
                    continue
                zbuffer[y, x] = z
                uv = mesh["uvs"][list(tri)]
                mapped = bary @ uv
                sample_x = min(rgb.shape[1] - 1, max(0, int(mapped[0] * (rgb.shape[1] - 1))))
                sample_y = min(rgb.shape[0] - 1, max(0, int((1 - mapped[1]) * (rgb.shape[0] - 1))))
                image[y, x] = rgb[sample_y, sample_x]
    return Image.fromarray(image, mode="RGB")


def _barycentric(triangle: np.ndarray, point: np.ndarray) -> np.ndarray | None:
    a, b, c = triangle
    area = (b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])
    if abs(area) < 1e-6:
        return None
    beta = ((a[0] - c[0]) * (point[1] - c[1]) - (point[0] - c[0]) * (a[1] - c[1])) / area
    gamma = ((b[0] - a[0]) * (point[1] - a[1]) - (point[0] - a[0]) * (b[1] - a[1])) / area
    alpha = 1.0 - beta - gamma
    return np.array([alpha, beta, gamma], dtype=np.float32)
