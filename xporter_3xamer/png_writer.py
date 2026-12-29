import hashlib
import struct
import zlib

import numpy as np


def _to_compact_png_array(rgba: np.ndarray) -> tuple[np.ndarray, int]:
    """Return the smallest lossless 8-bit array and matching PNG color type.

    Uses Grayscale (0), RGB (2), Grayscale+Alpha (4), or RGBA (6) so decoded
    RGBA pixels in browsers and WebGL remain identical.
    """
    alpha_opaque = bool(np.all(rgba[:, :, 3] == 255))
    is_gray = bool(
        np.array_equal(rgba[:, :, 0], rgba[:, :, 1])
        and np.array_equal(rgba[:, :, 0], rgba[:, :, 2])
    )

    if alpha_opaque:
        if is_gray:
            return np.ascontiguousarray(rgba[:, :, :1]), 0  # Grayscale
        return np.ascontiguousarray(rgba[:, :, :3]), 2      # RGB

    if is_gray:
        ga = np.empty((rgba.shape[0], rgba.shape[1], 2), dtype=np.uint8)
        ga[:, :, 0] = rgba[:, :, 0]
        ga[:, :, 1] = rgba[:, :, 3]
        return ga, 4                                        # Grayscale + Alpha

    return np.ascontiguousarray(rgba), 6                    # RGBA


def _row_delta_score(cand: np.ndarray) -> np.ndarray:
    """Standard PNG heuristic: sum of |signed byte| per scanline."""
    return np.abs(cand.view(np.int8).astype(np.int16)).sum(axis=1, dtype=np.uint32)


def save_rgba8_png(
    filepath: str,
    rgba_uint8_top_down: np.ndarray,
    compress_level: int = 6,
) -> str:
    """Write a lossless 8-bit PNG (top-down row order) and return its SHA-256 hex digest.

    Bypasses Blender's color management and dithering so packed UV/depth bytes stay bit-exact.
    Automatically picks the smallest lossless PNG color type and per-row adaptive filter.
    """
    if rgba_uint8_top_down.ndim != 3 or rgba_uint8_top_down.shape[2] != 4:
        raise ValueError(f"Expected (H, W, 4) array, got {rgba_uint8_top_down.shape}")
    if rgba_uint8_top_down.dtype != np.uint8:
        raise ValueError(f"Expected uint8 array, got {rgba_uint8_top_down.dtype}")

    height, width, _ = rgba_uint8_top_down.shape
    compact, color_type = _to_compact_png_array(rgba_uint8_top_down)
    bpp = compact.shape[2]
    row_bytes = width * bpp
    rows_2d = compact.reshape(height, row_bytes)

    chunk_rows = 128
    out_buf = np.empty((min(chunk_rows, height), row_bytes + 1), dtype=np.uint8)
    prev_last = np.zeros(row_bytes, dtype=np.uint8)

    compressor = zlib.compressobj(level=compress_level)
    idat_parts = []

    for y0 in range(0, height, chunk_rows):
        y1 = min(y0 + chunk_rows, height)
        n = y1 - y0
        cur = rows_2d[y0:y1]

        up = np.empty_like(cur)
        up[0] = prev_last
        if n > 1:
            up[1:] = cur[:-1]

        # Filter 0: None
        f0 = cur

        # Filter 1: Sub
        f1 = np.empty_like(cur)
        f1[:, :bpp] = cur[:, :bpp]
        f1[:, bpp:] = cur[:, bpp:] - cur[:, :-bpp]

        # Filter 2: Up
        f2 = cur - up

        # Filter 4: Paeth
        left = np.zeros_like(cur)
        left[:, bpp:] = cur[:, :-bpp]
        up_left = np.zeros_like(cur)
        up_left[:, bpp:] = up[:, :-bpp]

        a = left.astype(np.int16)
        b = up.astype(np.int16)
        c = up_left.astype(np.int16)
        p = a + b - c
        pa = np.abs(p - a)
        pb = np.abs(p - b)
        pc = np.abs(p - c)
        pred = np.where((pa <= pb) & (pa <= pc), left, np.where(pb <= pc, up, up_left))
        f4 = cur - pred

        # Pick the lowest-scoring filter for each scanline
        view = out_buf[:n]
        best_type = view[:, 0]
        best_data = view[:, 1:]
        best_type[:] = 0
        best_data[:] = f0
        best_score = _row_delta_score(f0)

        for f_id, cand in ((1, f1), (2, f2), (4, f4)):
            score = _row_delta_score(cand)
            better = score < best_score
            if np.any(better):
                best_score = np.where(better, score, best_score)
                best_type[better] = f_id
                best_data[better] = cand[better]

        data = compressor.compress(memoryview(view))
        if data:
            idat_parts.append(data)

        prev_last = cur[-1].copy()

    tail = compressor.flush()
    if tail:
        idat_parts.append(tail)
    idat = b"".join(idat_parts)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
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