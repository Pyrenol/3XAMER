import bpy
import numpy as np

from .png_writer import save_rgba8_png


def _load_exr_top_down(exr_path: str) -> np.ndarray:
    img = bpy.data.images.load(exr_path, check_existing=False)
    try:
        w, h = img.size[0], img.size[1]
        buf = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(buf)
    finally:
        bpy.data.images.remove(img)
    return buf.reshape((h, w, 4))[::-1, :, :]


def pack_exr_to_uv_pngs(
    exr_path: str, uv_hi_path: str, uv_lo_path: str, wrap_uvs: bool = True
) -> tuple[str, str]:
    """Pack float32 EXR UV+sheet_id pass into split 16-bit hi/lo RGBA8 PNGs.

    Returns (uv_hi_sha256, uv_lo_sha256).
    """
    rgba = _load_exr_top_down(exr_path)
    h, w, _ = rgba.shape

    uv_hi = np.zeros((h, w, 4), dtype=np.uint8)
    uv_lo = np.zeros((h, w, 4), dtype=np.uint8)
    uv_hi[:, :, 3] = 255
    uv_lo[:, :, 3] = 255

    chunk_rows = 512
    for y0 in range(0, h, chunk_rows):
        y1 = min(y0 + chunk_rows, h)
        strip = rgba[y0:y1]
        mask = strip[:, :, 3] > 0.5
        if not np.any(mask):
            continue

        # Mask first so transparent background pixels skip float32 math
        u_raw = strip[:, :, 0][mask]
        v_raw = strip[:, :, 1][mask]
        sid_raw = strip[:, :, 2][mask]

        if wrap_uvs:
            u_norm = np.where(
                (u_raw >= -1e-6) & (u_raw <= 1.0 + 1e-6),
                np.clip(u_raw, 0.0, 1.0),
                np.mod(u_raw, 1.0),
            )
            v_norm = np.where(
                (v_raw >= -1e-6) & (v_raw <= 1.0 + 1e-6),
                np.clip(v_raw, 0.0, 1.0),
                np.mod(v_raw, 1.0),
            )
        else:
            u_norm = np.clip(u_raw, 0.0, 1.0)
            v_norm = np.clip(v_raw, 0.0, 1.0)

        u16 = np.rint(u_norm * 65535.0).astype(np.uint16)
        v16 = np.rint(v_norm * 65535.0).astype(np.uint16)
        sid = np.clip(np.rint(sid_raw * 255.0), 1, 255).astype(np.uint8)

        hi_strip = uv_hi[y0:y1]
        hi_strip[mask, 0] = (u16 >> 8).astype(np.uint8)
        hi_strip[mask, 1] = (v16 >> 8).astype(np.uint8)
        hi_strip[mask, 2] = sid

        lo_strip = uv_lo[y0:y1]
        lo_strip[mask, 0] = (u16 & 0xFF).astype(np.uint8)
        lo_strip[mask, 1] = (v16 & 0xFF).astype(np.uint8)
        lo_strip[mask, 2] = 255

    del rgba
    hi_sha = save_rgba8_png(uv_hi_path, uv_hi)
    del uv_hi
    lo_sha = save_rgba8_png(uv_lo_path, uv_lo)
    del uv_lo
    return hi_sha, lo_sha


def pack_exr_to_depth_png(
    exr_path: str, depth_path: str, clip_start: float, clip_end: float
) -> str:
    """Pack linear ortho View Z Depth into 24-bit big-endian RGB (A=255 hit, A=0 sky).

    Returns depth_sha256.
    """
    rgba = _load_exr_top_down(exr_path)
    h, w, _ = rgba.shape

    depth_rgba = np.zeros((h, w, 4), dtype=np.uint8)
    depth_rgba[:, :, :3] = 255

    depth_span = max(float(clip_end - clip_start), 1e-6)
    chunk_rows = 512
    for y0 in range(0, h, chunk_rows):
        y1 = min(y0 + chunk_rows, h)
        strip = rgba[y0:y1]
        mask = strip[:, :, 3] > 0.5
        if not np.any(mask):
            continue

        z_raw = strip[:, :, 0][mask]
        d_norm = np.clip((z_raw - clip_start) / depth_span, 0.0, 1.0)
        d24 = np.rint(d_norm * 16777215.0).astype(np.uint32)

        out_strip = depth_rgba[y0:y1]
        out_strip[mask, 0] = ((d24 >> 16) & 0xFF).astype(np.uint8)
        out_strip[mask, 1] = ((d24 >> 8) & 0xFF).astype(np.uint8)
        out_strip[mask, 2] = (d24 & 0xFF).astype(np.uint8)
        out_strip[mask, 3] = 255

    del rgba
    return save_rgba8_png(depth_path, depth_rgba)