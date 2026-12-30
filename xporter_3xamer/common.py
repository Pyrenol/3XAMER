import hashlib
import re

from mathutils import Vector

SCHEMA_VERSION = "3.0"
GENERATOR_ID = "3xamer_exporter/3.0.0"

CONTAINER_EXT = ".3xamer"
CONTAINER_MAGIC = b"3XAMER\x00\x01"
CONTAINER_HEADER_SIZE = 64
CONTAINER_FLAG_ENTRY_HASHES = 0x01

MIME_CODE_UNKNOWN = 0
MIME_CODE_PNG = 1
MIME_CODE_WEBP = 2
MIME_CODE_JPEG = 3
MIME_CODE_JSON = 4

AXIS_VECTORS = {
    "-Y": Vector((0.0, -1.0, 0.0)),
    "+Y": Vector((0.0, 1.0, 0.0)),
    "+X": Vector((1.0, 0.0, 0.0)),
    "-X": Vector((-1.0, 0.0, 0.0)),
}


def guess_mime_code(path: str) -> int:
    lower = path.lower()
    if lower.endswith(".png"):
        return MIME_CODE_PNG
    if lower.endswith(".webp"):
        return MIME_CODE_WEBP
    if lower.endswith(".jpg") or lower.endswith(".jpeg"):
        return MIME_CODE_JPEG
    if lower.endswith(".json"):
        return MIME_CODE_JSON
    return MIME_CODE_UNKNOWN


def safe_slug(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip()).strip("_")
    return cleaned or "aircraft"


def slug_segment(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", text.strip().lower()).strip("_")
    return cleaned or "item"


def unique_id(raw_id: str, used_ids: set) -> str:
    base = raw_id or "item"
    candidate = base
    suffix = 2
    while candidate in used_ids:
        candidate = f"{base}_{suffix}"
        suffix += 1
    used_ids.add(candidate)
    return candidate


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_nodes(mat) -> None:
    if not mat.use_nodes:
        mat.use_nodes = True