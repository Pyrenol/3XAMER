import hashlib
import struct
import zlib

import numpy as np


def save_rgba8_png(filepath: str, rgba_uint8_top_down: np.ndarray) -> str:
    """Write a lossless 8-bit RGBA PNG (top-down row order) and return its SHA-256 hex digest.

    Bypasses Blender's color management and dithering so packed UV/depth bytes stay bit-exact.
    """
    if rgba_uint8_top_down.ndim != 3 or rgba_uint8_top_down.shape[2] != 4:
        raise ValueError(f"Expected (H, W, 4) array, got {rgba_uint8_top_down.shape}")
    if rgba_uint8_top_down.dtype != np.uint8:
        raise ValueError(f"Expected uint8 array, got {rgba_uint8_top_down.dtype}")

    height, width, _ = rgba_uint8_top_down.shape
    row_bytes = width * 4
    rows_2d = rgba_uint8_top_down.reshape(height, row_bytes)

    chunk_rows = 256
    buf = np.empty((min(chunk_rows, height), row_bytes + 1), dtype=np.uint8)
    buf[:, 0] = 0  # PNG filter type 0 (None)

    compressor = zlib.compressobj(level=3)
    idat_parts = []
    for y0 in range(0, height, chunk_rows):
        y1 = min(y0 + chunk_rows, height)
        view = buf[: y1 - y0]
        view[:, 1:] = rows_2d[y0:y1]
        data = compressor.compress(memoryview(view))
        if data:
            idat_parts.append(data)
    tail = compressor.flush()
    if tail:
        idat_parts.append(tail)
    idat = b"".join(idat_parts)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    digest = hashlib.sha256()

    with open(filepath, "wb") as f:
        def write_bytes(payload: bytes) -> None:
            f.write(payload)
            digest.update(payload)

        def write_chunk(chunk_type: bytes, data: bytes) -> None:
            crc = zlib.crc32(data, zlib.crc32(chunk_type)) & 0xFFFFFFFF
            write_bytes(struct.pack(">I", len(data)))
            write_bytes(chunk_type)
            write_bytes(data)
            write_bytes(struct.pack(">I", crc))

        write_bytes(b"\x89PNG\r\n\x1a\n")
        write_chunk(b"IHDR", ihdr)
        write_chunk(b"IDAT", idat)
        write_chunk(b"IEND", b"")

    return digest.hexdigest()