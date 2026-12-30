import datetime
import json
import math
import os
import tempfile
import time

import bpy
import numpy as np
from mathutils import Matrix, Vector

from .common import (
    AXIS_VECTORS,
    CONTAINER_EXT,
    GENERATOR_ID,
    SCHEMA_VERSION,
    ensure_nodes,
    safe_slug,
    sha256_file,
)
from .container import write_3xamer_atomic
from .materials import (
    make_cel_white_material,
    make_depth_material,
    make_unlit_base_material,
    make_uv_material,
)
from .packing import (
    analyze_and_pack_depth_exr,
    pack_exr_to_shading_map,
    pack_exr_to_uv_maps,
    save_thumbnail_webp,
)
from .render_state import RenderStateBackup
from .scene_scan import (
    detect_livery_groups,
    detect_uv_sheets,
    get_visible_meshes,
    scan_customization_plan,
)

_active_session = None


def is_export_running() -> bool:
    return _active_session is not None


def get_export_status() -> dict:
    s = _active_session
    if s is None:
        return {
            "running": False,
            "step": 0,
            "total": 0,
            "label": "",
            "cancelling": False,
        }
    return {
        "running": True,
        "step": min(s.step_idx, s.total_steps),
        "total": s.total_steps,
        "label": s.status_label,
        "cancelling": s.cancel_requested,
    }


def request_cancel() -> None:
    if _active_session is not None:
        _active_session.request_cancel()


def abort_active_export() -> None:
    s = _active_session
    if s is not None:
        s.request_cancel()
        s.cleanup()


def _is_render_job_running() -> bool:
    fn = getattr(bpy.app, "is_job_running", None)
    if fn is None:
        return False
    try:
        return bool(fn("RENDER"))
    except Exception:
        return False


def _build_views(forward_axis: str):
    fwd = AXIS_VECTORS[forward_axis].normalized()
    up = Vector((0.0, 0.0, 1.0))
    right = fwd.cross(up).normalized()
    left = -right
    back = -fwd
    down = -up

    return [
        {"id": "left", "label": "Left (Ortho)", "category": "orthographic", "dir": left, "up": up},
        {"id": "right", "label": "Right (Ortho)", "category": "orthographic", "dir": right, "up": up},
        {"id": "top", "label": "Top (Ortho)", "category": "orthographic", "dir": up, "up": fwd},
        {"id": "bottom", "label": "Bottom (Ortho)", "category": "orthographic", "dir": down, "up": fwd},
        {"id": "front", "label": "Front (Ortho)", "category": "orthographic", "dir": fwd, "up": up},
        {"id": "rear", "label": "Rear (Ortho)", "category": "orthographic", "dir": back, "up": up},
        {"id": "iso_front_top_left", "label": "Front-Top-Left (Iso)", "category": "isometric", "dir": (fwd + up + left).normalized(), "up": up},
        {"id": "iso_front_top_right", "label": "Front-Top-Right (Iso)", "category": "isometric", "dir": (fwd + up + right).normalized(), "up": up},
        {"id": "iso_rear_bottom_left", "label": "Rear-Bottom-Left (Iso)", "category": "isometric", "dir": (back + down + left).normalized(), "up": up},
        {"id": "iso_rear_bottom_right", "label": "Rear-Bottom-Right (Iso)", "category": "isometric", "dir": (back + down + right).normalized(), "up": up},
    ]


def _look_at_matrix(cam_dir_from_center: Vector, desired_up: Vector) -> Matrix:
    z_axis = cam_dir_from_center.normalized()
    x_axis = desired_up.cross(z_axis)
    if x_axis.length < 1e-6:
        x_axis = Vector((1.0, 0.0, 0.0)).cross(z_axis)
    x_axis.normalize()
    y_axis = z_axis.cross(x_axis).normalized()
    return Matrix((x_axis, y_axis, z_axis)).transposed().to_4x4()


def _collect_world_points(context, meshes):
    depsgraph = context.evaluated_depsgraph_get()
    all_chunks = []

    for obj in meshes:
        eval_obj = obj.evaluated_get(depsgraph)
        temp_mesh = eval_obj.to_mesh()
        if temp_mesh is None or len(temp_mesh.vertices) == 0:
            eval_obj.to_mesh_clear()
            continue

        count = len(temp_mesh.vertices)
        coords = np.empty(count * 3, dtype=np.float32)
        temp_mesh.vertices.foreach_get("co", coords)
        coords = coords.reshape((count, 3))

        mat = np.array(eval_obj.matrix_world, dtype=np.float32)
        world = coords @ mat[:3, :3].T + mat[:3, 3]
        all_chunks.append(world)
        eval_obj.to_mesh_clear()

    if not all_chunks:
        raise RuntimeError("Eligible objects contain no geometry vertices.")

    pts = np.vstack(all_chunks)
    if pts.shape[0] > 250000:
        stride = max(1, pts.shape[0] // 250000)
        pts = pts[::stride]
    return pts


def _round_dim(val: float, multiple: int = 8, minimum: int = 64) -> int:
    rounded = int(round(val / multiple)) * multiple
    return max(minimum, rounded)


def _compute_view_resolution(
    padded_w: float,
    padded_h: float,
    preset_res: int,
    aspect_mode: str,
) -> tuple[int, int]:
    if aspect_mode == "SQUARE":
        return preset_res, preset_res

    aspect = max(0.05, min(20.0, padded_w / max(padded_h, 1e-5)))

    if aspect_mode == "FIT_MAX_DIM":
        if aspect >= 1.0:
            return preset_res, _round_dim(preset_res / aspect)
        return _round_dim(preset_res * aspect), preset_res

    # MATCH_AREA: keep total pixel budget ~= preset_res^2, capped for WebGL GPU safety
    max_edge = 8192 if preset_res >= 4096 else 4096
    target_area = float(preset_res) * float(preset_res)
    raw_w = math.sqrt(target_area * aspect)
    raw_h = math.sqrt(target_area / aspect)
    if raw_w > max_edge:
        scale = max_edge / raw_w
        raw_w = float(max_edge)
        raw_h *= scale
    elif raw_h > max_edge:
        scale = max_edge / raw_h
        raw_h = float(max_edge)
        raw_w *= scale
    return min(max_edge, _round_dim(raw_w)), min(max_edge, _round_dim(raw_h))


def _compute_view_camera_transforms(
    views,
    world_pts,
    bbox_center: Vector,
    padding: float,
    preset_res: int,
    aspect_mode: str,
):
    centered = world_pts - np.array([bbox_center.x, bbox_center.y, bbox_center.z], dtype=np.float32)
    transforms = {}
    for v in views:
        rot_mat = _look_at_matrix(v["dir"], v["up"])
        rot_np = np.array(rot_mat.to_3x3(), dtype=np.float32)
        cam_local = centered @ rot_np

        min_xyz = cam_local.min(axis=0)
        max_xyz = cam_local.max(axis=0)
        offset_x = float(0.5 * (min_xyz[0] + max_xyz[0]))
        offset_y = float(0.5 * (min_xyz[1] + max_xyz[1]))
        span_x = float(max_xyz[0] - min_xyz[0])
        span_y = float(max_xyz[1] - min_xyz[1])
        depth = float(max_xyz[2] - min_xyz[2])

        padded_w = max(span_x, 0.05) * padding
        padded_h = max(span_y, 0.05) * padding
        res_x, res_y = _compute_view_resolution(padded_w, padded_h, preset_res, aspect_mode)

        # sensor_fit='AUTO' binds ortho_scale to the larger pixel dimension
        if res_x >= res_y:
            ortho_scale = max(padded_w, padded_h * (float(res_x) / float(res_y)))
        else:
            ortho_scale = max(padded_h, padded_w * (float(res_y) / float(res_x)))

        cam_dist = float(max_xyz[2]) + max(depth, 1.0) * 0.5 + 2.0
        cam_mw = Matrix.Translation(
            bbox_center + (rot_mat @ Vector((offset_x, offset_y, cam_dist)))
        ) @ rot_mat
        clip_start = max(0.01, (cam_dist - float(max_xyz[2])) * 0.5)
        clip_end = (cam_dist - float(min_xyz[2])) + max(depth, 1.0) + 10.0

        transforms[v["id"]] = (cam_mw, ortho_scale, clip_start, clip_end, res_x, res_y)
    return transforms


def _apply_camera(scene, cam_obj, cam_data, cam_transform):
    mw, ortho_scale, c_start, c_end, res_x, res_y = cam_transform
    cam_obj.matrix_world = mw
    cam_data.ortho_scale = ortho_scale
    cam_data.clip_start = c_start
    cam_data.clip_end = c_end
    scene.render.resolution_x = res_x
    scene.render.resolution_y = res_y


def _configure_exr_settings(scene, samples: int = 1, filter_type: str = "BOX", filter_width: float = 0.01):
    scene.cycles.samples = samples
    scene.cycles.use_denoising = False
    scene.cycles.pixel_filter_type = filter_type
    scene.cycles.filter_width = filter_width
    scene.cycles.max_bounces = 0
    scene.view_settings.view_transform = "Raw"
    img_s = scene.render.image_settings
    if hasattr(img_s, "media_type"):
        img_s.media_type = "IMAGE"
    img_s.file_format = "OPEN_EXR"
    img_s.color_mode = "RGBA"
    img_s.color_depth = "32"
    img_s.exr_codec = "ZIP"


def _configure_base_image_settings(
    scene,
    samples: int,
    filter_type: str,
    filter_width: float,
    use_webp_base: bool,
):
    scene.cycles.samples = samples
    scene.cycles.use_denoising = False
    scene.cycles.pixel_filter_type = filter_type
    scene.cycles.filter_width = filter_width
    scene.cycles.max_bounces = 0
    scene.view_settings.view_transform = "Standard"
    img_s = scene.render.image_settings
    if hasattr(img_s, "media_type"):
        img_s.media_type = "IMAGE"
    if use_webp_base:
        img_s.file_format = "WEBP"
        img_s.color_mode = "RGBA"
        img_s.quality = 88
    else:
        img_s.file_format = "PNG"
        img_s.color_mode = "RGBA"
        img_s.color_depth = "8"
        img_s.compression = 90


def _assign_uv_materials(
    job_meshes,
    job_set,
    sheet_grouping: str,
    sheet_id_by_name: dict,
    orig_data_mats: dict,
    orig_all_obj_slots: list,
    get_uv_mat,
):
    if sheet_grouping == "MESH":
        for obj in job_meshes:
            s_id = sheet_id_by_name.get(obj.name)
            if s_id is None:
                continue
            if len(obj.material_slots) == 0:
                obj.data.materials.append(None)
            for slot in obj.material_slots:
                orig_m = slot.material
                slot.link = "OBJECT"
                slot.material = get_uv_mat(s_id, orig_m)
        return

    touched_datas = {obj.data for obj in job_meshes}
    for mesh_data in touched_datas:
        mats_list = orig_data_mats[mesh_data]
        for i, orig_m in enumerate(mats_list):
            if orig_m and orig_m.name in sheet_id_by_name and i < len(mesh_data.materials):
                mesh_data.materials[i] = get_uv_mat(sheet_id_by_name[orig_m.name], orig_m)
    for obj, idx, orig_link, orig_m in orig_all_obj_slots:
        if obj in job_set and orig_link == "OBJECT" and orig_m and orig_m.name in sheet_id_by_name:
            obj.material_slots[idx].material = get_uv_mat(sheet_id_by_name[orig_m.name], orig_m)


def _assign_base_materials(
    job_meshes,
    job_set,
    orig_data_mats: dict,
    orig_all_obj_slots: list,
    base_mats: dict,
    empty_base_mat,
):
    for obj in job_meshes:
        if len(obj.material_slots) == 0:
            obj.data.materials.append(empty_base_mat)
    touched_datas = {obj.data for obj in job_meshes}
    for mesh_data in touched_datas:
        mats_list = orig_data_mats[mesh_data]
        for i, orig_m in enumerate(mats_list):
            if i < len(mesh_data.materials):
                mesh_data.materials[i] = (
                    base_mats[orig_m.name]
                    if orig_m and orig_m.name in base_mats
                    else empty_base_mat
                )
    for obj, idx, orig_link, orig_m in orig_all_obj_slots:
        if obj in job_set and orig_link == "OBJECT" and idx < len(obj.material_slots):
            obj.material_slots[idx].material = (
                base_mats[orig_m.name]
                if orig_m and orig_m.name in base_mats
                else empty_base_mat
            )


def _assign_object_slot_materials(objs, mat_getter):
    for obj in objs:
        if len(obj.material_slots) == 0:
            obj.data.materials.append(None)
        for slot in obj.material_slots:
            orig_m = slot.material
            slot.link = "OBJECT"
            slot.material = mat_getter(orig_m)


def _build_manifest(
    aircraft_name: str,
    forward_axis: str,
    resolution: int,
    aspect_mode: str,
    wrap_uvs: bool,
    sheet_grouping: str,
    include_shading_pass: bool,
    has_customization: bool,
    sheets: list,
    livery_groups: list,
    view_manifest: list,
    layer_views_manifest: dict,
    layer_skipped_manifest: dict,
    cust_plan,
):
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "shading_model": "direct_lambert" if include_shading_pass else "unlit",
        "sheet_grouping": sheet_grouping.lower(),
        "aircraft_name": aircraft_name.strip()
        or safe_slug(bpy.path.basename(bpy.data.filepath) or "aircraft"),
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "generator": GENERATOR_ID,
        "forward_axis": forward_axis,
        "aspect_mode": aspect_mode.lower(),
        "resolution": {"width": resolution, "height": resolution},
        "uv_mode": "repeat" if wrap_uvs else "clamp",
        "uv_sheets": sheets,
        "views": view_manifest,
    }
    if livery_groups:
        manifest["livery_groups"] = livery_groups

    if has_customization and cust_plan is not None:
        layers_manifest = {}
        for layer_id, layer_info in cust_plan["layers"].items():
            layer_obj = {
                "id": layer_info["id"],
                "label": layer_info["label"],
                "path": layer_info["path"],
                "mesh_count": len(layer_info["meshes"]),
                "views": layer_views_manifest.get(layer_id, {}),
            }
            skipped = layer_skipped_manifest.get(layer_id)
            if skipped:
                layer_obj["skipped_views"] = skipped
            layers_manifest[layer_id] = layer_obj

        manifest["customization"] = {
            "root_collection": cust_plan["root_name"],
            "depth_encoding": "rgb24_norm",
            "layers": layers_manifest,
            "categories": cust_plan["categories"],
        }
    return manifest


def _resolve_output_path(output_path: str) -> str:
    resolved = bpy.path.abspath(output_path)
    lower = resolved.lower()
    if lower.endswith(".zip"):
        resolved = resolved[:-4] + CONTAINER_EXT
    elif not lower.endswith(CONTAINER_EXT):
        resolved += CONTAINER_EXT
    os.makedirs(os.path.dirname(os.path.abspath(resolved)), exist_ok=True)
    return resolved


class ExportSession:
    """State-machine exporter supporting non-blocking modal UI and blocking CLI modes."""

    def __init__(
        self,
        context,
        aircraft_name: str,
        output_path: str,
        resolution: int = 2048,
        aspect_mode: str = "FIT_MAX_DIM",
        forward_axis: str = "-Y",
        margin_percent: float = 8.0,
        shading_samples: int = 8,
        wrap_uvs: bool = True,
        use_gpu: bool = False,
        sheet_grouping: str = "MESH",
        include_shading_pass: bool = True,
        auto_group_from_names: bool = True,
        has_customization: bool = False,
        customization_collection=None,
        respect_variant_visibility: bool = True,
        use_webp_base: bool = True,
        data_map_format: str = "WEBP_LOSSLESS",
        skip_occluded_views: bool = True,
        include_thumbnails: bool = True,
        use_async: bool = True,
    ):
        self.context = context
        self.scene = context.scene
        self.view_layer = context.view_layer
        self.wm = getattr(context, "window_manager", None)

        self.aircraft_name = aircraft_name
        self.output_path = output_path
        self.resolution = resolution
        self.aspect_mode = aspect_mode
        self.forward_axis = forward_axis
        self.margin_percent = margin_percent
        self.shading_samples = shading_samples
        self.wrap_uvs = wrap_uvs
        self.use_gpu = use_gpu
        self.sheet_grouping = sheet_grouping
        self.include_shading_pass = include_shading_pass
        self.auto_group_from_names = auto_group_from_names
        self.has_customization = has_customization
        self.customization_collection = customization_collection
        self.respect_variant_visibility = respect_variant_visibility
        self.use_webp_base = use_webp_base
        self.data_map_format = data_map_format
        self.skip_occluded_views = skip_occluded_views
        self.include_thumbnails = include_thumbnails
        self.use_async = use_async

        self.data_ext = ".webp" if data_map_format == "WEBP_LOSSLESS" else ".png"
        self.base_ext = ".webp" if use_webp_base else ".png"
        self.shading_ext = ".webp"

        self.warnings: list[str] = []
        self.sheets: list = []
        self.livery_groups: list = []
        self.cust_plan = None
        self.resolved_out = ""
        self.views: list = []
        self.render_jobs: list = []
        self.view_cam_transforms: dict = {}

        self.state_backup: RenderStateBackup | None = None
        self._tmpdir_obj: tempfile.TemporaryDirectory | None = None
        self.tmpdir = ""
        self._progress_started = False
        self._handlers_attached = False
        self._cleaned_up = False

        self.cancel_requested = False
        self.step_idx = 0
        self.total_steps = 1
        self.status_label = "Initializing…"

        self._state = "PREPARE_STEP"
        self._render_status = "PENDING"
        self._saw_render_running = False
        self._wait_started_at = 0.0
        self._pending_task = None
        self._pending_target_path = ""

        self.view_manifest: list = []
        self.layer_views_manifest: dict = {}
        self.layer_skipped_manifest: dict = {}
        self.file_entries: list[tuple[str, str, str]] = []
        self.base_opaque_depths: dict = {}

        self._job_idx = 0
        self._phases: list[str] = []
        self._phase_idx = 0
        self._phase_views: list = []
        self._active_views: list = []
        self._kept_views: list = []
        self._view_idx = 0
        self._phase_setup_done = False
        self._view_dirs: dict = {}
        self._uv_entries: dict = {}
        self._depth_entries: dict = {}

    def _on_render_init(self, scene, *_args):
        if scene is None or scene == self.scene:
            self._saw_render_running = True

    def _on_render_complete(self, scene, *_args):
        if scene is None or scene == self.scene:
            self._render_status = "DONE"

    def _on_render_cancel(self, scene, *_args):
        if scene is None or scene == self.scene:
            self._render_status = "CANCELLED"

    def _on_load_pre(self, *_args):
        self.request_cancel()
        self.cleanup()

    def _attach_handlers(self):
        if self._handlers_attached:
            return
        bpy.app.handlers.render_init.append(self._on_render_init)
        bpy.app.handlers.render_complete.append(self._on_render_complete)
        bpy.app.handlers.render_cancel.append(self._on_render_cancel)
        bpy.app.handlers.load_pre.append(self._on_load_pre)
        self._handlers_attached = True

    def _detach_handlers(self):
        if not self._handlers_attached:
            return
        for lst, fn in (
            (bpy.app.handlers.render_init, self._on_render_init),
            (bpy.app.handlers.render_complete, self._on_render_complete),
            (bpy.app.handlers.render_cancel, self._on_render_cancel),
            (bpy.app.handlers.load_pre, self._on_load_pre),
        ):
            if fn in lst:
                lst.remove(fn)
        self._handlers_attached = False

    def request_cancel(self):
        self.cancel_requested = True
        self.status_label = "Cancelling…"

    def _advance_progress(self, n: int = 1):
        self.step_idx += n
        if self.wm is not None:
            self.wm.progress_update(min(self.step_idx, self.total_steps))

    def start(self):
        global _active_session
        if _active_session is not None:
            raise RuntimeError("A 3XAMER export is already running.")
        _active_session = self

        try:
            scene = self.scene
            view_layer = self.view_layer

            if self.context.active_object and self.context.active_object.mode != "OBJECT":
                try:
                    bpy.ops.object.mode_set(mode="OBJECT")
                except RuntimeError:
                    pass

            if self.has_customization:
                self.cust_plan = scan_customization_plan(
                    self.context,
                    customization_collection=self.customization_collection,
                    respect_variant_visibility=self.respect_variant_visibility,
                )
                self.warnings.extend(self.cust_plan["warnings"])
                if not self.cust_plan["found"]:
                    raise RuntimeError(self.cust_plan["warnings"][0])
                base_meshes = self.cust_plan["base_meshes"]
                all_meshes = self.cust_plan["all_meshes"]
                if not base_meshes:
                    self.warnings.append(
                        "No non-customization base meshes found; root views/ will be transparent."
                    )
            else:
                base_meshes = get_visible_meshes(self.context)
                all_meshes = base_meshes

            if not all_meshes:
                raise RuntimeError("No eligible mesh objects found to export.")

            used_mats_cache = {}
            self.sheets, sheet_warnings = detect_uv_sheets(
                self.context,
                group_by=self.sheet_grouping,
                meshes=all_meshes,
                used_mats_cache=used_mats_cache,
            )
            self.warnings.extend(sheet_warnings)
            if not self.sheets:
                raise RuntimeError("No UV sheets could be generated. Check eligible meshes and materials.")

            if self.auto_group_from_names:
                self.livery_groups, group_warnings = detect_livery_groups(
                    self.sheets,
                    all_meshes,
                    group_by=self.sheet_grouping,
                    used_mats_cache=used_mats_cache,
                )
                self.warnings.extend(group_warnings)

            self.resolved_out = _resolve_output_path(self.output_path)

            self.state_backup = RenderStateBackup(
                scene,
                view_layer,
                all_meshes,
                unlock_collections=self.has_customization,
                suppress_render_window=self.use_async,
            )
            state = self.state_backup.__enter__()

            world_pts = _collect_world_points(self.context, all_meshes)
            pts_min = world_pts.min(axis=0)
            pts_max = world_pts.max(axis=0)
            bbox_center = Vector(((pts_min + pts_max) * 0.5).tolist())

            self.cam_data = state.track_data(bpy.data.cameras.new("_3XAMERTemp_Cam"))
            self.cam_data.type = "ORTHO"
            self.cam_data.sensor_fit = "AUTO"
            self.cam_obj = state.track_object(bpy.data.objects.new("_3XAMERTemp_Cam", self.cam_data))
            scene.collection.objects.link(self.cam_obj)
            scene.camera = self.cam_obj

            self.sun_obj = None
            if self.include_shading_pass:
                sun_data = state.track_data(bpy.data.lights.new("_3XAMERTemp_CelSun", type="SUN"))
                sun_data.energy = math.pi
                sun_data.angle = 0.0
                self.sun_obj = state.track_object(bpy.data.objects.new("_3XAMERTemp_CelSun", sun_data))
                scene.collection.objects.link(self.sun_obj)

            temp_world = state.set_world(bpy.data.worlds.new("_3XAMERTemp_World"))
            ensure_nodes(temp_world)
            bg = temp_world.node_tree.nodes.get("Background")
            if bg:
                bg.inputs["Color"].default_value = (0.0, 0.0, 0.0, 1.0)
                bg.inputs["Strength"].default_value = 0.0

            self.sheet_id_by_name = {s["name"]: s["sheet_id"] for s in self.sheets}
            self.uv_mat_cache = {}
            self.cel_mat_cache = {}
            self.depth_mat_cache = {}

            unique_orig_mat_names = {
                slot.material.name
                for obj in all_meshes
                for slot in obj.material_slots
                if slot.material is not None
            }
            self.empty_base_mat = state.track_mat(make_unlit_base_material(None))
            self.base_mats = {
                mat_name: state.track_mat(make_unlit_base_material(bpy.data.materials.get(mat_name)))
                for mat_name in unique_orig_mat_names
            }

            scene.render.engine = "CYCLES"
            scene.cycles.device = "GPU" if self.use_gpu else "CPU"
            scene.cycles.transparent_max_bounces = 16
            scene.cycles.use_adaptive_sampling = False
            scene.render.resolution_percentage = 100
            scene.render.film_transparent = True
            scene.render.use_compositing = False
            scene.render.use_sequencer = False
            scene.render.dither_intensity = 0.0
            scene.render.use_file_extension = False
            scene.view_settings.look = "None"
            scene.view_settings.exposure = 0.0
            scene.view_settings.gamma = 1.0

            self.fwd = AXIS_VECTORS[self.forward_axis].normalized()
            self.up = Vector((0.0, 0.0, 1.0))
            self.right = self.fwd.cross(self.up).normalized()
            self.views = _build_views(self.forward_axis)
            padding = 1.0 + (self.margin_percent / 100.0)
            self.view_cam_transforms = _compute_view_camera_transforms(
                self.views,
                world_pts,
                bbox_center,
                padding,
                self.resolution,
                self.aspect_mode,
            )

            self.render_jobs = [
                {
                    "is_base": True,
                    "id": "base",
                    "rel_prefix": "views",
                    "meshes": base_meshes,
                    "shadow_casters": set(),
                }
            ]
            if self.has_customization and self.cust_plan is not None:
                base_set = set(base_meshes)
                for layer_id, layer_info in self.cust_plan["layers"].items():
                    self.render_jobs.append(
                        {
                            "is_base": False,
                            "id": layer_id,
                            "rel_prefix": f"layers/{layer_id}/views",
                            "meshes": layer_info["meshes"],
                            "shadow_casters": base_set,
                        }
                    )

            self.include_depth = self.has_customization
            self.passes_per_view = (
                2 + (1 if self.include_shading_pass else 0) + (1 if self.include_depth else 0)
            )
            self.total_steps = max(1, len(self.render_jobs) * len(self.views) * self.passes_per_view)

            self._tmpdir_obj = tempfile.TemporaryDirectory()
            self.tmpdir = self._tmpdir_obj.name

            if self.wm is not None:
                self.wm.progress_begin(0, self.total_steps)
                self._progress_started = True

            if self.use_async:
                self._attach_handlers()

            self._init_job(0)
        except Exception:
            self.cleanup()
            raise

    def _get_uv_mat(self, sheet_id: int, orig_mat):
        key = (sheet_id, orig_mat.name if orig_mat is not None else "")
        if key not in self.uv_mat_cache:
            self.uv_mat_cache[key] = self.state_backup.track_mat(
                make_uv_material(sheet_id, wrap_uvs=self.wrap_uvs, orig_mat=orig_mat)
            )
        return self.uv_mat_cache[key]

    def _get_cel_mat(self, orig_mat):
        key = orig_mat.name if orig_mat is not None else ""
        if key not in self.cel_mat_cache:
            self.cel_mat_cache[key] = self.state_backup.track_mat(make_cel_white_material(orig_mat))
        return self.cel_mat_cache[key]

    def _get_depth_mat(self, orig_mat):
        key = orig_mat.name if orig_mat is not None else ""
        if key not in self.depth_mat_cache:
            self.depth_mat_cache[key] = self.state_backup.track_mat(make_depth_material(orig_mat))
        return self.depth_mat_cache[key]

    def _init_job(self, job_idx: int):
        self._job_idx = job_idx
        if job_idx >= len(self.render_jobs):
            self._state = "FINALIZE"
            return

        job = self.render_jobs[job_idx]
        if not job["is_base"]:
            self.layer_views_manifest[job["id"]] = {}
            self.layer_skipped_manifest[job["id"]] = {}

        self._view_dirs = {}
        rel_prefix = job["rel_prefix"]
        for v in self.views:
            vdir = os.path.join(self.tmpdir, *rel_prefix.split("/"), v["id"])
            os.makedirs(vdir, exist_ok=True)
            self._view_dirs[v["id"]] = vdir

        phases = []
        if self.include_depth:
            phases.append("DEPTH")
        phases.append("UV")
        phases.append("BASE")
        if self.include_shading_pass:
            phases.append("CEL")

        self._phases = phases
        self._phase_idx = 0
        self._active_views = list(self.views)
        self._phase_views = list(self.views)
        self._kept_views = []
        self._uv_entries = {}
        self._depth_entries = {}
        self._view_idx = 0
        self._phase_setup_done = False

    def _setup_phase(self, job, phase: str):
        state = self.state_backup
        job_meshes = job["meshes"]
        job_set = set(job_meshes)
        shadow_only_set = job["shadow_casters"] - job_set
        orig_filter_type = state.orig_cycles_filter_type
        orig_filter_width = state.orig_cycles_filter_width

        state.restore_materials()
        self.view_layer.material_override = None

        if phase == "DEPTH":
            state.set_visibility(job_set)
            if self.sun_obj is not None and not self.sun_obj.hide_render:
                self.sun_obj.hide_render = True
            _assign_object_slot_materials(job_meshes, self._get_depth_mat)
            _configure_exr_settings(self.scene)
        elif phase == "UV":
            state.set_visibility(job_set)
            if self.sun_obj is not None and not self.sun_obj.hide_render:
                self.sun_obj.hide_render = True
            _assign_uv_materials(
                job_meshes,
                job_set,
                self.sheet_grouping,
                self.sheet_id_by_name,
                state.orig_data_mats,
                state.orig_all_obj_slots,
                self._get_uv_mat,
            )
            _configure_exr_settings(self.scene)
        elif phase == "BASE":
            state.set_visibility(job_set)
            if self.sun_obj is not None and not self.sun_obj.hide_render:
                self.sun_obj.hide_render = True
            _assign_base_materials(
                job_meshes,
                job_set,
                state.orig_data_mats,
                state.orig_all_obj_slots,
                self.base_mats,
                self.empty_base_mat,
            )
            _configure_base_image_settings(
                self.scene,
                samples=max(1, min(self.shading_samples, 8)),
                filter_type=orig_filter_type,
                filter_width=orig_filter_width,
                use_webp_base=self.use_webp_base,
            )
        elif phase == "CEL":
            state.set_visibility(job_set, shadow_only_set)
            _assign_object_slot_materials(job_set | shadow_only_set, self._get_cel_mat)
            if self.sun_obj is not None and self.sun_obj.hide_render:
                self.sun_obj.hide_render = False
            _configure_exr_settings(
                self.scene,
                samples=self.shading_samples,
                filter_type=orig_filter_type,
                filter_width=orig_filter_width,
            )

        self._phase_setup_done = True

    def _prepare_and_render(self) -> str:
        if self._job_idx >= len(self.render_jobs):
            self._state = "FINALIZE"
            return "CONTINUE"

        if self.use_async and _is_render_job_running():
            return "WAIT"

        job = self.render_jobs[self._job_idx]
        phase = self._phases[self._phase_idx]
        if not self._phase_setup_done:
            self._setup_phase(job, phase)

        v = self._phase_views[self._view_idx]
        vid = v["id"]
        cam_t = self.view_cam_transforms[vid]
        res_x, res_y = cam_t[4], cam_t[5]
        _apply_camera(self.scene, self.cam_obj, self.cam_data, cam_t)

        if phase == "CEL" and self.sun_obj is not None:
            horiz_cam = Vector((v["dir"].x, v["dir"].y, 0.0))
            if horiz_cam.length < 1e-4:
                horiz_cam = (self.fwd * 0.8 + self.right * 0.4).normalized()
            else:
                horiz_cam.normalize()
            cam_right = self.up.cross(horiz_cam).normalized()
            sun_dir_to_sun = (self.up * 0.87 + horiz_cam * 0.46 + cam_right * 0.16).normalized()
            self.sun_obj.matrix_world = _look_at_matrix(sun_dir_to_sun, self.up)

        vdir = self._view_dirs[vid]
        if phase == "DEPTH":
            target_path = os.path.join(vdir, "depth_raw.exr")
        elif phase == "UV":
            target_path = os.path.join(vdir, "uv_raw.exr")
        elif phase == "BASE":
            target_path = os.path.join(vdir, f"base{self.base_ext}")
        else:
            target_path = os.path.join(vdir, "shading_raw.exr")

        self.status_label = f"[{job['id']}] {phase.title()} pass: {vid} ({res_x}×{res_y})"
        print(f"[3XAMER] ({self.step_idx + 1}/{self.total_steps}) {self.status_label}")

        self.scene.render.filepath = target_path
        self._pending_task = (phase, job, v, cam_t, target_path)
        self._pending_target_path = target_path

        if not self.use_async:
            bpy.ops.render.render(write_still=True)
            self._state = "PACK_STEP"
            return "CONTINUE"

        self._render_status = "PENDING"
        self._saw_render_running = False
        self._wait_started_at = time.monotonic()
        res = bpy.ops.render.render("INVOKE_DEFAULT", write_still=True)
        if "RUNNING_MODAL" in res:
            self._state = "WAIT_RENDER"
            return "WAIT"
        if "FINISHED" in res and not _is_render_job_running():
            self._state = "PACK_STEP"
            return "CONTINUE"
        raise RuntimeError(f"Blender failed to launch render job for {self.status_label}.")

    def _wait_for_render(self) -> str:
        running = _is_render_job_running()
        if running:
            self._saw_render_running = True

        if self._render_status == "CANCELLED":
            return "CANCELLED" if not running else "WAIT"

        if self._render_status == "DONE":
            if not running:
                self._state = "PACK_STEP"
                return "WAIT"
            return "WAIT"

        if not running:
            elapsed = time.monotonic() - self._wait_started_at
            if (self._saw_render_running and elapsed >= 0.5) or elapsed >= 3.0:
                if os.path.exists(self._pending_target_path):
                    self._state = "PACK_STEP"
                    return "WAIT"
                raise RuntimeError(
                    f"Render job stopped before writing {os.path.basename(self._pending_target_path)}."
                )
        return "WAIT"

    def _pack_pending(self) -> str:
        phase, job, v, cam_t, target_path = self._pending_task
        vid = v["id"]
        is_base = job["is_base"]
        rel_prefix = job["rel_prefix"]
        vdir = self._view_dirs[vid]

        self.status_label = f"[{job['id']}] Packing {phase.lower()}: {vid}"

        if phase == "DEPTH":
            c_start, c_end = cam_t[2], cam_t[3]
            depth_abs = os.path.join(vdir, f"depth{self.data_ext}")
            depth_sha, skip_reason, opaque_arr = analyze_and_pack_depth_exr(
                target_path,
                depth_abs,
                c_start,
                c_end,
                data_format=self.data_map_format,
                scene=self.scene,
                base_opaque_depth=None if is_base else self.base_opaque_depths.get(vid),
                skip_if_empty_or_occluded=(not is_base) and self.skip_occluded_views,
            )
            os.remove(target_path)

            if is_base and opaque_arr is not None:
                self.base_opaque_depths[vid] = opaque_arr

            if skip_reason is not None:
                print(f"[3XAMER]   -> Skipping [{job['id']}]/{vid} ({skip_reason})")
                self.layer_skipped_manifest[job["id"]][vid] = skip_reason
                self._advance_progress(self.passes_per_view)
            else:
                depth_rel = f"{rel_prefix}/{vid}/depth{self.data_ext}"
                self.file_entries.append((depth_rel, depth_abs, depth_sha))
                self._depth_entries[vid] = depth_rel
                self._kept_views.append(v)
                self._advance_progress()

        elif phase == "UV":
            uv_hi_abs = os.path.join(vdir, f"uv_hi{self.data_ext}")
            uv_lo_abs = os.path.join(vdir, f"uv_lo{self.data_ext}")
            hi_sha, lo_sha = pack_exr_to_uv_maps(
                target_path,
                uv_hi_abs,
                uv_lo_abs,
                wrap_uvs=self.wrap_uvs,
                data_format=self.data_map_format,
                scene=self.scene,
            )
            os.remove(target_path)

            hi_rel = f"{rel_prefix}/{vid}/uv_hi{self.data_ext}"
            lo_rel = f"{rel_prefix}/{vid}/uv_lo{self.data_ext}"
            self.file_entries.append((hi_rel, uv_hi_abs, hi_sha))
            self.file_entries.append((lo_rel, uv_lo_abs, lo_sha))
            self._uv_entries[vid] = (hi_rel, lo_rel)
            self._advance_progress()

        elif phase == "BASE":
            ortho_scale, res_x, res_y = cam_t[1], cam_t[4], cam_t[5]
            base_rel = f"{rel_prefix}/{vid}/base{self.base_ext}"
            base_sha = sha256_file(target_path)
            self.file_entries.append((base_rel, target_path, base_sha))

            hi_rel, lo_rel = self._uv_entries[vid]
            entry = {
                "uv_hi": hi_rel,
                "uv_lo": lo_rel,
                "base": base_rel,
            }
            if self.include_shading_pass:
                entry["shading"] = f"{rel_prefix}/{vid}/shading{self.shading_ext}"
            if self.include_depth:
                entry["depth"] = self._depth_entries[vid]

            if is_base and self.include_thumbnails:
                thumb_abs = os.path.join(vdir, "thumb.webp")
                thumb_sha = save_thumbnail_webp(
                    target_path, thumb_abs, max_dim=640, quality=82, scene=self.scene
                )
                thumb_rel = f"{rel_prefix}/{vid}/thumb.webp"
                self.file_entries.append((thumb_rel, thumb_abs, thumb_sha))
                entry["thumb"] = thumb_rel

            if is_base:
                self.view_manifest.append(
                    {
                        "id": vid,
                        "label": v["label"],
                        "category": v["category"],
                        "width": res_x,
                        "height": res_y,
                        "ortho_scale": round(ortho_scale, 4),
                        **entry,
                    }
                )
            else:
                self.layer_views_manifest[job["id"]][vid] = entry

            self._advance_progress()

        elif phase == "CEL":
            shading_abs = os.path.join(vdir, f"shading{self.shading_ext}")
            shading_sha = pack_exr_to_shading_map(
                target_path, shading_abs, data_format="WEBP_LOSSY", scene=self.scene
            )
            os.remove(target_path)

            shading_rel = f"{rel_prefix}/{vid}/shading{self.shading_ext}"
            self.file_entries.append((shading_rel, shading_abs, shading_sha))
            self._advance_progress()

        self._pending_task = None
        self._pending_target_path = ""

        # Advance to next view / phase / job
        self._view_idx += 1
        if self._view_idx >= len(self._phase_views):
            if phase == "DEPTH":
                self._active_views = list(self._kept_views)
                if not self._active_views:
                    self._init_job(self._job_idx + 1)
                    if self._state != "FINALIZE":
                        self._state = "PREPARE_STEP"
                    return "CONTINUE"

            self._phase_idx += 1
            if self._phase_idx >= len(self._phases):
                self._init_job(self._job_idx + 1)
                if self._state != "FINALIZE":
                    self._state = "PREPARE_STEP"
                return "CONTINUE"

            self._phase_views = list(self._active_views)
            self._view_idx = 0
            self._phase_setup_done = False

        self._state = "PREPARE_STEP"
        return "CONTINUE"

    def _finalize(self) -> str:
        self.status_label = "Writing .3xamer package…"
        print(f"[3XAMER] Writing {self.resolved_out} ({len(self.file_entries)} assets)…")

        manifest = _build_manifest(
            aircraft_name=self.aircraft_name,
            forward_axis=self.forward_axis,
            resolution=self.resolution,
            aspect_mode=self.aspect_mode,
            wrap_uvs=self.wrap_uvs,
            sheet_grouping=self.sheet_grouping,
            include_shading_pass=self.include_shading_pass,
            has_customization=self.has_customization,
            sheets=self.sheets,
            livery_groups=self.livery_groups,
            view_manifest=self.view_manifest,
            layer_views_manifest=self.layer_views_manifest,
            layer_skipped_manifest=self.layer_skipped_manifest,
            cust_plan=self.cust_plan,
        )
        manifest_bytes = json.dumps(manifest, separators=(",", ":")).encode("utf-8")
        write_3xamer_atomic(self.resolved_out, manifest_bytes, self.file_entries)
        self.status_label = "Done"
        return "FINISHED"

    def tick(self) -> str:
        if self.cancel_requested:
            return "CANCELLED"
        if self._state == "PREPARE_STEP":
            return self._prepare_and_render()
        if self._state == "WAIT_RENDER":
            return self._wait_for_render()
        if self._state == "PACK_STEP":
            return self._pack_pending()
        if self._state == "FINALIZE":
            return self._finalize()
        return "FINISHED"

    def summary_tuple(self):
        layer_count = (
            len(self.cust_plan["layers"]) if (self.has_customization and self.cust_plan is not None) else 0
        )
        return self.resolved_out, len(self.sheets), len(self.views), layer_count, self.warnings

    def run_blocking(self):
        self.start()
        try:
            while True:
                outcome = self.tick()
                if outcome == "FINISHED":
                    return self.summary_tuple()
                if outcome == "CANCELLED":
                    raise RuntimeError("Export cancelled.")
        finally:
            self.cleanup()

    def cleanup(self):
        global _active_session
        if self._cleaned_up:
            return
        self._cleaned_up = True

        self._detach_handlers()

        if self._tmpdir_obj is not None:
            try:
                self._tmpdir_obj.cleanup()
            except Exception:
                pass
            self._tmpdir_obj = None

        if self.state_backup is not None:
            try:
                self.state_backup.__exit__(None, None, None)
            except Exception:
                pass
            self.state_backup = None

        if self._progress_started and self.wm is not None:
            try:
                self.wm.progress_end()
            except Exception:
                pass
            self._progress_started = False

        try:
            ws = getattr(self.context, "workspace", None)
            if ws is not None:
                ws.status_text_set(None)
        except Exception:
            pass

        if _active_session is self:
            _active_session = None


def export_aircraft_package(**kwargs):
    """Blocking entry point for scripts and headless Blender."""
    session = ExportSession(use_async=False, **kwargs)
    return session.run_blocking()