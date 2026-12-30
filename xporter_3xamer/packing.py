import bpy
import numpy as np

from .common import sha256_file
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


def _save_rgba8_webp_native(
    filepath: str,
    rgba_uint8_top_down: np.ndarray,
    quality: int = 100,
    scene=None,
) -> str:
    """Write an 8-bit WebP using Blender's native encoder (quality=100 is lossless)."""
    if scene is None:
        scene = bpy.context.scene

    h, w, _ = rgba_uint8_top_down.shape
    has_alpha = not bool(np.all(rgba_uint8_top_down[:, :, 3] == 255))
    img = bpy.data.images.new(
        "_3XAMERTemp_WebP", width=w, height=h, alpha=has_alpha, float_buffer=False
    )
    img.colorspace_settings.name = "Non-Color"

    # Flip back to Blender bottom-up float32 [0, 1]
    bottom_up = np.ascontiguousarray(rgba_uint8_top_down[::-1, :, :]).astype(np.float32) / 255.0
    img.pixels.foreach_set(bottom_up.ravel())

    img_s = scene.render.image_settings
    orig_format = img_s.file_format
    orig_mode = img_s.color_mode
    orig_quality = img_s.quality
    orig_vt = scene.view_settings.view_transform
    orig_look = scene.view_settings.look
    orig_exp = scene.view_settings.exposure
    orig_gam = scene.view_settings.gamma
    orig_dither = scene.render.dither_intensity

    try:
        img_s.file_format = "WEBP"
        img_s.color_mode = "RGBA" if has_alpha else "RGB"
        img_s.quality = quality
        scene.view_settings.view_transform = "Raw"
        scene.view_settings.look = "None"
        scene.view_settings.exposure = 0.0
        scene.view_settings.gamma = 1.0
        scene.render.dither_intensity = 0.0
        img.save_render(filepath=filepath, scene=scene)
    finally:
        img_s.file_format = orig_format
        img_s.color_mode = orig_mode
        img_s.quality = orig_quality
        scene.view_settings.view_transform = orig_vt
        scene.view_settings.look = orig_look
        scene.view_settings.exposure = orig_exp
        scene.view_settings.gamma = orig_gam
        scene.render.dither_intensity = orig_dither
        bpy.data.images.remove(img)

    return sha256_file(filepath)


def _write_data_rgba8(
    filepath: str,
    rgba_uint8_top_down: np.ndarray,
    data_format: str = "PNG",
    scene=None,
) -> str:
    if data_format == "WEBP_LOSSLESS":
        return _save_rgba8_webp_native(filepath, rgba_uint8_top_down, quality=100, scene=scene)
    return save_rgba8_png(filepath, rgba_uint8_top_down)


def save_thumbnail_webp(
    src_image_path: str,
    thumb_path: str,
    max_dim: int = 640,
    quality: int = 82,
    scene=None,
) -> str:
    """Downscale a rendered base image and save as lossy WebP thumbnail."""
    if scene is None:
        scene = bpy.context.scene

    img = bpy.data.images.load(src_image_path, check_existing=False)
    img_s = scene.render.image_settings
    orig_format = img_s.file_format
    orig_mode = img_s.color_mode
    orig_quality = img_s.quality
    orig_vt = scene.view_settings.view_transform

    try:
        w, h = img.size[0], img.size[1]
        scale = min(1.0, float(max_dim) / max(w, h, 1))
        tw = max(1, int(round(w * scale)))
        th = max(1, int(round(h * scale)))
        if tw != w or th != h:
            img.scale(tw, th)

        img_s.file_format = "WEBP"
        img_s.color_mode = "RGBA"
        img_s.quality = quality
        scene.view_settings.view_transform = "Standard"
        img.save_render(filepath=thumb_path, scene=scene)
    finally:
        img_s.file_format = orig_format
        img_s.color_mode = orig_mode
        img_s.quality = orig_quality
        scene.view_settings.view_transform = orig_vt
        bpy.data.images.remove(img)

    return sha256_file(thumb_path)


def pack_exr_to_uv_maps(
    exr_path: str,
    uv_hi_path: str,
    uv_lo_path: str,
    wrap_uvs: bool = True,
    data_format: str = "PNG",
    scene=None,
    uv_bits: int = 13,
) -> tuple[str, str]:
    """Pack float32 EXR UV+sheet_id pass into split 16-bit hi/lo RGBA8 maps.

    uv_bits=13 (8192 steps) removes the lowest 3 bits of incompressible noise
    while keeping 0.5-texel accuracy on 4K liveries and 1-texel on 8K.
    """
    rgba = _load_exr_top_down(exr_path)
    h, w, _ = rgba.shape

    shift = max(0, 16 - uv_bits)
    max_val = float((1 << uv_bits) - 1)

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

        u16 = (np.rint(u_norm * max_val).astype(np.uint16)) << shift
        v16 = (np.rint(v_norm * max_val).astype(np.uint16)) << shift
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
    hi_sha = _write_data_rgba8(uv_hi_path, uv_hi, data_format=data_format, scene=scene)
    del uv_hi
    lo_sha = _write_data_rgba8(uv_lo_path, uv_lo, data_format=data_format, scene=scene)
    del uv_lo
    return hi_sha, lo_sha


def pack_exr_to_shading_map(
    exr_path: str,
    shading_path: str,
    data_format: str = "WEBP_LOSSY",
    scene=None,
    webp_quality: int = 82,
) -> str:
    """Pack linear Raw float32 shading EXR into lossy WebP (default) or lossless PNG/WebP."""
    rgba = _load_exr_top_down(exr_path)
    a = np.clip(rgba[:, :, 3], 0.0, 1.0)
    a_u8 = np.rint(a * 255.0).astype(np.uint8)

    out = np.zeros(rgba.shape, dtype=np.uint8)
    out[:, :, 3] = a_u8

    mask = a_u8 > 0
    if np.any(mask):
        # Single grayscale channel duplicated into RGB so PNG writer can use Gray+Alpha
        gray = np.rint(np.clip(rgba[mask, 0] / a[mask], 0.0, 1.0) * 255.0).astype(np.uint8)
        out[mask, 0] = gray
        out[mask, 1] = gray
        out[mask, 2] = gray

    del rgba
    if data_format == "WEBP_LOSSY":
        return _save_rgba8_webp_native(shading_path, out, quality=webp_quality, scene=scene)
    return _write_data_rgba8(shading_path, out, data_format=data_format, scene=scene)


def analyze_and_pack_depth_exr(
    exr_path: str,
    depth_path: str,
    clip_start: float,
    clip_end: float,
    data_format: str = "PNG",
    scene=None,
    base_opaque_depth: np.ndarray | None = None,
    skip_if_empty_or_occluded: bool = False,
    depth_eps: int = 2,
) -> tuple[str | None, str | None, np.ndarray | None]:
    """Pack linear ortho View Z Depth into 16-bit big-endian R,G (B=0) for rgb24_norm compat.

    Keeps the exact same 24-bit RGB layout (R*65536 + G*256 + B) while removing the
    noisy micron-level low byte that defeats PNG/WebP compression.
    """
    rgba = _load_exr_top_down(exr_path)
    h, w, _ = rgba.shape
    alpha = rgba[:, :, 3]

    depth_span = max(float(clip_end - clip_start), 1e-6)
    eps_u24 = max(1, depth_eps) << 8

    if skip_if_empty_or_occluded:
        any_mask = alpha > 0.005
        if not np.any(any_mask):
            del rgba
            return None, "empty", None

        if base_opaque_depth is not None:
            z_hit = rgba[:, :, 0][any_mask]
            d_norm = np.clip((z_hit - clip_start) / depth_span, 0.0, 1.0)
            d24_hit = (np.rint(d_norm * 65535.0).astype(np.uint32)) << 8
            base_d = base_opaque_depth[any_mask]
            occluded = (base_d != 0xFFFFFFFF) & (base_d + eps_u24 < d24_hit)
            if bool(np.all(occluded)):
                del rgba
                return None, "occluded", None

    depth_rgba = np.zeros((h, w, 4), dtype=np.uint8)
    depth_rgba[:, :, :2] = 255  # B stays 0 for sky and geometry
    opaque_out = (
        np.full((h, w), 0xFFFFFFFF, dtype=np.uint32)
        if base_opaque_depth is None and not skip_if_empty_or_occluded
        else None
    )

    chunk_rows = 512
    for y0 in range(0, h, chunk_rows):
        y1 = min(y0 + chunk_rows, h)
        strip = rgba[y0:y1]
        mask = strip[:, :, 3] > 0.5
        if not np.any(mask):
            continue

        z_raw = strip[:, :, 0][mask]
        d_norm = np.clip((z_raw - clip_start) / depth_span, 0.0, 1.0)
        d16 = np.rint(d_norm * 65535.0).astype(np.uint32)

        out_strip = depth_rgba[y0:y1]
        out_strip[mask, 0] = ((d16 >> 8) & 0xFF).astype(np.uint8)
        out_strip[mask, 1] = (d16 & 0xFF).astype(np.uint8)
        out_strip[mask, 2] = 0
        out_strip[mask, 3] = 255

        if opaque_out is not None:
            opaque_mask = strip[:, :, 3] >= 0.98
            if np.any(opaque_mask):
                z_op = strip[:, :, 0][opaque_mask]
                d_op = np.clip((z_op - clip_start) / depth_span, 0.0, 1.0)
                opaque_out[y0:y1][opaque_mask] = (np.rint(d_op * 65535.0).astype(np.uint32)) << 8

    del rgba
    sha = _write_data_rgba8(depth_path, depth_rgba, data_format=data_format, scene=scene)
    del depth_rgba
    return sha, None, opaque_out