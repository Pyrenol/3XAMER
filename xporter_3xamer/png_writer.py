import struct
import zlib
import numpy as np


def save_rgba8_png(filepath: str, rgba_uint8_top_down: np.ndarray) -> None:
    """Write a lossless 8-bit RGBA PNG (top-down row order) using only stdlib + numpy.

    Bypasses Blender's color management and dithering so packed UV bytes stay bit-exact.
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
        n = y1 - y0
        view = buf[:n]
        view[:, 1:] = rows_2d[y0:y1]
        data = compressor.compress(view.tobytes())
        if data:
            idat_parts.append(data)
    tail = compressor.flush()
    if tail:
        idat_parts.append(tail)
    idat = b"".join(idat_parts)

    def make_chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)

    with open(filepath, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(make_chunk(b"IHDR", ihdr))
        f.write(make_chunk(b"IDAT", idat))
        f.write(make_chunk(b"IEND", b""))