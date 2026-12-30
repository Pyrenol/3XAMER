import datetime
import json
import math
import os
import tempfile
import zipfile

import bpy
import numpy as np
from mathutils import Matrix, Vector

from .common import (
    AXIS_VECTORS,
    GENERATOR_ID,
    SCHEMA_VERSION_CUSTOM,
    SCHEMA_VERSION_STANDARD,
    ensure_nodes,
    safe_slug,
    sha256_file,
)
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


def _compute_view_camera_transforms(views, world_pts, bbox_center: Vector, padding: float):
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

        ortho_scale = max(span_x, span_y, 0.1) * padding
        cam_dist = float(max_xyz[2]) + max(depth, 1.0) * 0.5 + 2.0
        cam_mw = Matrix.Translation(
            bbox_center + (rot_mat @ Vector((offset_x, offset_y, cam_dist)))
        ) @ rot_mat
        clip_start = max(0.01, (cam_dist - float(max_xyz[2])) * 0.5)
        clip_end = (cam_dist - float(min_xyz[2])) + max(depth, 1.0) + 10.0

        transforms[v["id"]] = (cam_mw, ortho_scale, clip_start, clip_end)
    return transforms


def _apply_camera(cam_obj, cam_data, cam_transform):
    mw, ortho_scale, c_start, c_end = cam_transform
    cam_obj.matrix_world = mw
    cam_data.ortho_scale = ortho_scale
    cam_data.clip_start = c_start
    cam_data.clip_end = c_end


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


def _assign_base_materials(job_meshes, job_set, orig_data_mats: dict, orig_all_obj_slots: list, base_mats: dict, empty_base_mat):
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
    wrap_uvs: bool,
    sheet_grouping: str,
    include_shading_pass: bool,
    has_customization: bool,
    sheets: list,
    livery_groups: list,
    view_manifest: list,
    layer_views_manifest: dict,
    layer_skipped_manifest: dict,
    checksums: dict,
    cust_plan,
):
    manifest = {
        "schema_version": SCHEMA_VERSION_CUSTOM if has_customization else SCHEMA_VERSION_STANDARD,
        "shading_model": "direct_lambert" if include_shading_pass else "unlit",
        "sheet_grouping": sheet_grouping.lower(),
        "aircraft_name": aircraft_name.strip()
        or safe_slug(bpy.path.basename(bpy.data.filepath) or "aircraft"),
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "generator": GENERATOR_ID,
        "forward_axis": forward_axis,
        "resolution": {"width": resolution, "height": resolution},
        "uv_mode": "repeat" if wrap_uvs else "clamp",
        "uv_sheets": sheets,
        "views": view_manifest,
        "files": checksums,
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


def _write_zip_atomic(resolved_zip: str, manifest_abs: str, file_entries: list):
    zip_dir = os.path.dirname(os.path.abspath(resolved_zip))
    fd, tmp_zip = tempfile.mkstemp(suffix=".tmp", dir=zip_dir)
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp_zip, "w") as zf:
            zf.write(manifest_abs, arcname="manifest.json", compress_type=zipfile.ZIP_DEFLATED)
            for rel, abs_p in file_entries:
                zf.write(abs_p, arcname=rel, compress_type=zipfile.ZIP_STORED)
        os.replace(tmp_zip, resolved_zip)
    except Exception:
        if os.path.exists(tmp_zip):
            os.remove(tmp_zip)
        raise


def export_aircraft_package(
    context,
    aircraft_name: str,
    output_zip: str,
    resolution: int = 4096,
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
    data_map_format: str = "PNG",
    skip_occluded_views: bool = True,
    include_thumbnails: bool = True,
):
    scene = context.scene
    view_layer = context.view_layer
    wm = getattr(context, "window_manager", None)

    data_ext = ".webp" if data_map_format == "WEBP_LOSSLESS" else ".png"
    base_ext = ".webp" if use_webp_base else ".png"
    shading_ext = ".webp"

    if context.active_object and context.active_object.mode != "OBJECT":
        try:
            bpy.ops.object.mode_set(mode="OBJECT")
        except RuntimeError:
            pass

    warnings = []
    cust_plan = None
    if has_customization:
        cust_plan = scan_customization_plan(
            context,
            customization_collection=customization_collection,
            respect_variant_visibility=respect_variant_visibility,
        )
        warnings.extend(cust_plan["warnings"])
        if not cust_plan["found"]:
            raise RuntimeError(cust_plan["warnings"][0])
        base_meshes = cust_plan["base_meshes"]
        all_meshes = cust_plan["all_meshes"]
        if not base_meshes:
            warnings.append("No non-customization base meshes found; root views/ will be transparent.")
    else:
        base_meshes = get_visible_meshes(context)
        all_meshes = base_meshes

    if not all_meshes:
        raise RuntimeError("No eligible mesh objects found to export.")

    used_mats_cache = {}
    sheets, sheet_warnings = detect_uv_sheets(
        context, group_by=sheet_grouping, meshes=all_meshes, used_mats_cache=used_mats_cache
    )
    warnings.extend(sheet_warnings)
    if not sheets:
        raise RuntimeError("No UV sheets could be generated. Check eligible meshes and materials.")

    livery_groups = []
    if auto_group_from_names:
        livery_groups, group_warnings = detect_livery_groups(
            sheets, all_meshes, group_by=sheet_grouping, used_mats_cache=used_mats_cache
        )
        warnings.extend(group_warnings)

    resolved_zip = bpy.path.abspath(output_zip)
    if not resolved_zip.lower().endswith(".zip"):
        resolved_zip += ".zip"
    os.makedirs(os.path.dirname(os.path.abspath(resolved_zip)), exist_ok=True)

    progress_started = False
    try:
        with RenderStateBackup(
            scene, view_layer, all_meshes, unlock_collections=has_customization
        ) as state:
            world_pts = _collect_world_points(context, all_meshes)
            pts_min = world_pts.min(axis=0)
            pts_max = world_pts.max(axis=0)
            bbox_center = Vector(((pts_min + pts_max) * 0.5).tolist())

            cam_data = state.track_data(bpy.data.cameras.new("_3XAMERTemp_Cam"))
            cam_data.type = "ORTHO"
            cam_obj = state.track_object(bpy.data.objects.new("_3XAMERTemp_Cam", cam_data))
            scene.collection.objects.link(cam_obj)
            scene.camera = cam_obj

            sun_obj = None
            if include_shading_pass:
                sun_data = state.track_data(bpy.data.lights.new("_3XAMERTemp_CelSun", type="SUN"))
                sun_data.energy = math.pi
                sun_data.angle = 0.0
                sun_obj = state.track_object(bpy.data.objects.new("_3XAMERTemp_CelSun", sun_data))
                scene.collection.objects.link(sun_obj)

            temp_world = state.set_world(bpy.data.worlds.new("_3XAMERTemp_World"))
            ensure_nodes(temp_world)
            bg = temp_world.node_tree.nodes.get("Background")
            if bg:
                bg.inputs["Color"].default_value = (0.0, 0.0, 0.0, 1.0)
                bg.inputs["Strength"].default_value = 0.0

            sheet_id_by_name = {s["name"]: s["sheet_id"] for s in sheets}
            uv_mat_cache = {}
            cel_mat_cache = {}
            depth_mat_cache = {}

            def get_uv_mat(sheet_id: int, orig_mat):
                key = (sheet_id, orig_mat.name if orig_mat is not None else "")
                if key not in uv_mat_cache:
                    uv_mat_cache[key] = state.track_mat(
                        make_uv_material(sheet_id, wrap_uvs=wrap_uvs, orig_mat=orig_mat)
                    )
                return uv_mat_cache[key]

            def get_cel_mat(orig_mat):
                key = orig_mat.name if orig_mat is not None else ""
                if key not in cel_mat_cache:
                    cel_mat_cache[key] = state.track_mat(make_cel_white_material(orig_mat))
                return cel_mat_cache[key]

            def get_depth_mat(orig_mat):
                key = orig_mat.name if orig_mat is not None else ""
                if key not in depth_mat_cache:
                    depth_mat_cache[key] = state.track_mat(make_depth_material(orig_mat))
                return depth_mat_cache[key]

            unique_orig_mat_names = {
                slot.material.name
                for obj in all_meshes
                for slot in obj.material_slots
                if slot.material is not None
            }
            empty_base_mat = state.track_mat(make_unlit_base_material(None))
            base_mats = {
                mat_name: state.track_mat(make_unlit_base_material(bpy.data.materials.get(mat_name)))
                for mat_name in unique_orig_mat_names
            }

            scene.render.engine = "CYCLES"
            scene.cycles.device = "GPU" if use_gpu else "CPU"
            scene.cycles.transparent_max_bounces = 16
            scene.cycles.use_adaptive_sampling = False
            scene.render.resolution_x = resolution
            scene.render.resolution_y = resolution
            scene.render.resolution_percentage = 100
            scene.render.film_transparent = True
            scene.render.use_compositing = False
            scene.render.use_sequencer = False
            scene.render.dither_intensity = 0.0
            scene.render.use_file_extension = False
            scene.view_settings.look = "None"
            scene.view_settings.exposure = 0.0
            scene.view_settings.gamma = 1.0

            fwd = AXIS_VECTORS[forward_axis].normalized()
            up = Vector((0.0, 0.0, 1.0))
            right = fwd.cross(up).normalized()
            views = _build_views(forward_axis)
            padding = 1.0 + (margin_percent / 100.0)
            view_cam_transforms = _compute_view_camera_transforms(views, world_pts, bbox_center, padding)

            render_jobs = [
                {
                    "is_base": True,
                    "id": "base",
                    "rel_prefix": "views",
                    "meshes": base_meshes,
                    "shadow_casters": set(),
                }
            ]
            if has_customization and cust_plan is not None:
                base_set = set(base_meshes)
                for layer_id, layer_info in cust_plan["layers"].items():
                    render_jobs.append(
                        {
                            "is_base": False,
                            "id": layer_id,
                            "rel_prefix": f"layers/{layer_id}/views",
                            "meshes": layer_info["meshes"],
                            "shadow_casters": base_set,
                        }
                    )

            include_depth = has_customization
            passes_per_view = 2 + (1 if include_shading_pass else 0) + (1 if include_depth else 0)
            total_steps = len(render_jobs) * len(views) * passes_per_view
            step_idx = 0
            if wm is not None:
                wm.progress_begin(0, total_steps)
                progress_started = True

            def advance_progress(n: int = 1):
                nonlocal step_idx
                step_idx += n
                if wm is not None:
                    wm.progress_update(min(step_idx, total_steps))

            view_manifest = []
            layer_views_manifest = {}
            layer_skipped_manifest = {}
            file_entries = []
            checksums = {}
            base_opaque_depths = {}
            orig_filter_type = state.orig_cycles_filter_type
            orig_filter_width = state.orig_cycles_filter_width

            with tempfile.TemporaryDirectory() as tmpdir:
                for job in render_jobs:
                    job_meshes = job["meshes"]
                    job_set = set(job_meshes)
                    rel_prefix = job["rel_prefix"]
                    shadow_only_set = job["shadow_casters"] - job_set
                    is_base = job["is_base"]

                    if not is_base:
                        layer_views_manifest[job["id"]] = {}
                        layer_skipped_manifest[job["id"]] = {}

                    view_dirs = {}
                    for v in views:
                        vdir = os.path.join(tmpdir, *rel_prefix.split("/"), v["id"])
                        os.makedirs(vdir, exist_ok=True)
                        view_dirs[v["id"]] = vdir

                    active_views = list(views)
                    depth_entries = {}

                    # --- DEPTH PASS (run FIRST for customization layers to cull empty/occluded views) ---
                    if include_depth:
                        state.restore_materials()
                        state.set_visibility(job_set)
                        if sun_obj is not None and not sun_obj.hide_render:
                            sun_obj.hide_render = True
                        view_layer.material_override = None

                        _assign_object_slot_materials(job_meshes, get_depth_mat)
                        _configure_exr_settings(scene)

                        kept_views = []
                        for v in views:
                            vid = v["id"]
                            print(f"[3XAMER] ({step_idx + 1}/{total_steps}) [{job['id']}] Depth pass: {vid}")
                            cam_t = view_cam_transforms[vid]
                            _apply_camera(cam_obj, cam_data, cam_t)
                            c_start, c_end = cam_t[2], cam_t[3]

                            vdir = view_dirs[vid]
                            depth_exr = os.path.join(vdir, "depth_raw.exr")
                            depth_abs = os.path.join(vdir, f"depth{data_ext}")

                            scene.render.filepath = depth_exr
                            bpy.ops.render.render(write_still=True)

                            depth_sha, skip_reason, opaque_arr = analyze_and_pack_depth_exr(
                                depth_exr,
                                depth_abs,
                                c_start,
                                c_end,
                                data_format=data_map_format,
                                scene=scene,
                                base_opaque_depth=None if is_base else base_opaque_depths.get(vid),
                                skip_if_empty_or_occluded=(not is_base) and skip_occluded_views,
                            )
                            os.remove(depth_exr)

                            if is_base and opaque_arr is not None:
                                base_opaque_depths[vid] = opaque_arr

                            if skip_reason is not None:
                                print(f"[3XAMER]   -> Skipping [{job['id']}]/{vid} ({skip_reason})")
                                layer_skipped_manifest[job["id"]][vid] = skip_reason
                                # Advance past depth + skipped UV/Base/Cel steps
                                advance_progress(passes_per_view)
                                continue

                            depth_rel = f"{rel_prefix}/{vid}/depth{data_ext}"
                            file_entries.append((depth_rel, depth_abs))
                            checksums[depth_rel] = depth_sha
                            depth_entries[vid] = depth_rel
                            kept_views.append(v)
                            advance_progress()

                        active_views = kept_views
                        if not active_views:
                            continue

                    # --- UV ST-map lookup pass ---
                    state.restore_materials()
                    state.set_visibility(job_set)
                    if sun_obj is not None and not sun_obj.hide_render:
                        sun_obj.hide_render = True
                    view_layer.material_override = None

                    _assign_uv_materials(
                        job_meshes,
                        job_set,
                        sheet_grouping,
                        sheet_id_by_name,
                        state.orig_data_mats,
                        state.orig_all_obj_slots,
                        get_uv_mat,
                    )
                    _configure_exr_settings(scene)

                    uv_entries = {}
                    for v in active_views:
                        vid = v["id"]
                        print(f"[3XAMER] ({step_idx + 1}/{total_steps}) [{job['id']}] UV pass: {vid}")
                        _apply_camera(cam_obj, cam_data, view_cam_transforms[vid])
                        vdir = view_dirs[vid]
                        temp_exr = os.path.join(vdir, "uv_raw.exr")
                        uv_hi_abs = os.path.join(vdir, f"uv_hi{data_ext}")
                        uv_lo_abs = os.path.join(vdir, f"uv_lo{data_ext}")

                        scene.render.filepath = temp_exr
                        bpy.ops.render.render(write_still=True)
                        hi_sha, lo_sha = pack_exr_to_uv_maps(
                            temp_exr,
                            uv_hi_abs,
                            uv_lo_abs,
                            wrap_uvs=wrap_uvs,
                            data_format=data_map_format,
                            scene=scene,
                        )
                        os.remove(temp_exr)

                        hi_rel = f"{rel_prefix}/{vid}/uv_hi{data_ext}"
                        lo_rel = f"{rel_prefix}/{vid}/uv_lo{data_ext}"
                        file_entries.append((hi_rel, uv_hi_abs))
                        file_entries.append((lo_rel, uv_lo_abs))
                        checksums[hi_rel] = hi_sha
                        checksums[lo_rel] = lo_sha
                        uv_entries[vid] = (hi_rel, lo_rel)
                        advance_progress()

                    # --- Unlit original base texture pass ---
                    state.restore_materials()
                    state.set_visibility(job_set)
                    if sun_obj is not None and not sun_obj.hide_render:
                        sun_obj.hide_render = True
                    view_layer.material_override = None

                    _assign_base_materials(
                        job_meshes,
                        job_set,
                        state.orig_data_mats,
                        state.orig_all_obj_slots,
                        base_mats,
                        empty_base_mat,
                    )
                    _configure_base_image_settings(
                        scene,
                        samples=max(1, min(shading_samples, 8)),
                        filter_type=orig_filter_type,
                        filter_width=orig_filter_width,
                        use_webp_base=use_webp_base,
                    )

                    for v in active_views:
                        vid = v["id"]
                        print(f"[3XAMER] ({step_idx + 1}/{total_steps}) [{job['id']}] Base pass: {vid}")
                        cam_t = view_cam_transforms[vid]
                        _apply_camera(cam_obj, cam_data, cam_t)
                        ortho_scale = cam_t[1]

                        base_abs = os.path.join(view_dirs[vid], f"base{base_ext}")
                        scene.render.filepath = base_abs
                        bpy.ops.render.render(write_still=True)

                        base_rel = f"{rel_prefix}/{vid}/base{base_ext}"
                        file_entries.append((base_rel, base_abs))
                        checksums[base_rel] = sha256_file(base_abs)

                        hi_rel, lo_rel = uv_entries[vid]
                        entry = {
                            "uv_hi": hi_rel,
                            "uv_lo": lo_rel,
                            "base": base_rel,
                        }
                        if include_shading_pass:
                            entry["shading"] = f"{rel_prefix}/{vid}/shading{shading_ext}"
                        if include_depth:
                            entry["depth"] = depth_entries[vid]

                        if is_base and include_thumbnails:
                            thumb_abs = os.path.join(view_dirs[vid], "thumb.webp")
                            thumb_sha = save_thumbnail_webp(
                                base_abs, thumb_abs, max_dim=640, quality=82, scene=scene
                            )
                            thumb_rel = f"{rel_prefix}/{vid}/thumb.webp"
                            file_entries.append((thumb_rel, thumb_abs))
                            checksums[thumb_rel] = thumb_sha
                            entry["thumb"] = thumb_rel

                        if is_base:
                            view_manifest.append(
                                {
                                    "id": vid,
                                    "label": v["label"],
                                    "category": v["category"],
                                    "ortho_scale": round(ortho_scale, 4),
                                    **entry,
                                }
                            )
                        else:
                            layer_views_manifest[job["id"]][vid] = entry

                        advance_progress()

                    # --- Optional transparency-aware direct-sun cel pass ---
                    if include_shading_pass and sun_obj is not None:
                        state.restore_materials()
                        state.set_visibility(job_set, shadow_only_set)
                        _assign_object_slot_materials(job_set | shadow_only_set, get_cel_mat)

                        if sun_obj.hide_render:
                            sun_obj.hide_render = False
                        view_layer.material_override = None
                        _configure_exr_settings(
                            scene,
                            samples=shading_samples,
                            filter_type=orig_filter_type,
                            filter_width=orig_filter_width,
                        )

                        for v in active_views:
                            vid = v["id"]
                            print(f"[3XAMER] ({step_idx + 1}/{total_steps}) [{job['id']}] Cel pass: {vid}")
                            _apply_camera(cam_obj, cam_data, view_cam_transforms[vid])

                            horiz_cam = Vector((v["dir"].x, v["dir"].y, 0.0))
                            if horiz_cam.length < 1e-4:
                                horiz_cam = (fwd * 0.8 + right * 0.4).normalized()
                            else:
                                horiz_cam.normalize()
                            cam_right = up.cross(horiz_cam).normalized()
                            sun_dir_to_sun = (up * 0.87 + horiz_cam * 0.46 + cam_right * 0.16).normalized()
                            sun_obj.matrix_world = _look_at_matrix(sun_dir_to_sun, up)

                            vdir = view_dirs[vid]
                            shading_exr = os.path.join(vdir, "shading_raw.exr")
                            shading_abs = os.path.join(vdir, f"shading{shading_ext}")
                            scene.render.filepath = shading_exr
                            bpy.ops.render.render(write_still=True)
                            shading_sha = pack_exr_to_shading_map(
                                shading_exr, shading_abs, data_format="WEBP_LOSSY", scene=scene
                            )
                            os.remove(shading_exr)

                            shading_rel = f"{rel_prefix}/{vid}/shading{shading_ext}"
                            file_entries.append((shading_rel, shading_abs))
                            checksums[shading_rel] = shading_sha
                            advance_progress()

                manifest = _build_manifest(
                    aircraft_name=aircraft_name,
                    forward_axis=forward_axis,
                    resolution=resolution,
                    wrap_uvs=wrap_uvs,
                    sheet_grouping=sheet_grouping,
                    include_shading_pass=include_shading_pass,
                    has_customization=has_customization,
                    sheets=sheets,
                    livery_groups=livery_groups,
                    view_manifest=view_manifest,
                    layer_views_manifest=layer_views_manifest,
                    layer_skipped_manifest=layer_skipped_manifest,
                    checksums=checksums,
                    cust_plan=cust_plan,
                )
                manifest_abs = os.path.join(tmpdir, "manifest.json")
                with open(manifest_abs, "w", encoding="utf-8") as mf:
                    json.dump(manifest, mf, indent=2)

                _write_zip_atomic(resolved_zip, manifest_abs, file_entries)

        layer_count = len(cust_plan["layers"]) if (has_customization and cust_plan is not None) else 0
        return resolved_zip, len(sheets), len(views), layer_count, warnings
    finally:
        if progress_started and wm is not None:
            wm.progress_end()