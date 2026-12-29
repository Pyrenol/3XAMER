import datetime
import gc
import hashlib
import json
import math
import os
import re
import tempfile
import zipfile

import bpy
import numpy as np
from mathutils import Matrix, Vector

from .png_writer import save_rgba8_png

SCHEMA_VERSION_STANDARD = "1.1"
SCHEMA_VERSION_CUSTOM = "2.0"
GENERATOR_ID = "3xamer_exporter/2.0.0"

AXIS_VECTORS = {
    "-Y": Vector((0.0, -1.0, 0.0)),
    "+Y": Vector((0.0, 1.0, 0.0)),
    "+X": Vector((1.0, 0.0, 0.0)),
    "-X": Vector((-1.0, 0.0, 0.0)),
}


def _safe_slug(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip()).strip("_")
    return cleaned or "aircraft"


def _slug_segment(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", text.strip().lower()).strip("_")
    return cleaned or "item"


def _unique_id(raw_id: str, used_ids: set) -> str:
    base = raw_id or "item"
    candidate = base
    suffix = 2
    while candidate in used_ids:
        candidate = f"{base}_{suffix}"
        suffix += 1
    used_ids.add(candidate)
    return candidate


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ensure_nodes(mat):
    if not mat.use_nodes:
        mat.use_nodes = True


def _is_shared_collection_name(name: str) -> bool:
    """Match 'Shared', 'CFM56_Shared', 'Shared Assets', etc., without matching 'Unshared'."""
    return bool(re.search(r"(^|[\s_-])shared($|[\s_-])", name.strip(), re.IGNORECASE))


def parse_livery_group_name(obj_name: str):
    """Extract group suffix from '{mesh name}__{group name}', or return None if unassigned."""
    if "__" not in obj_name:
        return None
    base, group = obj_name.rsplit("__", 1)
    group = group.strip()
    if not base.strip() or not group:
        return None
    return group


def _safe_hide_get(obj, view_layer) -> bool:
    try:
        return bool(obj.hide_get(view_layer=view_layer))
    except RuntimeError:
        return False


def _is_mesh_eligible(obj, context, respect_variant_visibility: bool) -> bool:
    if obj.type != "MESH":
        return False
    if not respect_variant_visibility:
        return True
    # Check the object's own eye/monitor icons, ignoring parent collection eye icons
    if obj.hide_viewport:
        return False
    if _safe_hide_get(obj, context.view_layer):
        return False
    return True


def _is_collection_visible(lc) -> bool:
    return not lc.exclude and not lc.hide_viewport and not lc.collection.hide_viewport


def _find_layer_collection(layer_coll, target_coll):
    if layer_coll.collection == target_coll:
        return layer_coll
    for child in layer_coll.children:
        found = _find_layer_collection(child, target_coll)
        if found is not None:
            return found
    return None


def _collect_direct_meshes(layer_coll, context, respect_variant_visibility: bool):
    return sorted(
        (
            obj
            for obj in layer_coll.collection.objects
            if _is_mesh_eligible(obj, context, respect_variant_visibility)
        ),
        key=lambda o: o.name,
    )


def _collect_subtree_meshes(layer_coll, context, respect_variant_visibility: bool):
    found = {}

    def walk(lc):
        if lc.exclude:
            return
        for obj in lc.collection.objects:
            if _is_mesh_eligible(obj, context, respect_variant_visibility):
                found[obj.name] = obj
        for child_lc in lc.children:
            walk(child_lc)

    walk(layer_coll)
    return [found[k] for k in sorted(found.keys())]


def _collect_all_subtree_objs(layer_coll):
    """Collect every object inside layer_coll and descendants (including hidden ones)."""
    found = set()

    def walk(lc):
        for obj in lc.collection.objects:
            found.add(obj)
        for child_lc in lc.children:
            walk(child_lc)

    walk(layer_coll)
    return found


def get_visible_meshes(context):
    """Return every mesh currently visible in the 3D Viewport."""
    return [
        obj
        for obj in context.view_layer.objects
        if obj.type == "MESH" and obj.visible_get(view_layer=context.view_layer)
    ]


def resolve_customization_collection(customization_collection=None):
    """Return the selected customization collection, or auto-detect one named 'Customization'."""
    if customization_collection is not None:
        return customization_collection
    return bpy.data.collections.get("Customization")


def _build_option_node(
    lc,
    path_parts,
    context,
    respect_variant_visibility: bool,
    layers: dict,
    used_node_ids: set,
    used_layer_ids: set,
    warnings: list,
    is_category: bool = False,
    inherited_shared_meshes=None,
):
    label = lc.collection.name
    node_path = path_parts + [label]
    raw_node_id = "__".join(_slug_segment(p) for p in node_path)
    node_id = _unique_id(raw_node_id, used_node_ids)

    direct_meshes = _collect_direct_meshes(lc, context, respect_variant_visibility)
    active_children = [c for c in lc.children if not c.exclude]
    shared_children = [c for c in active_children if _is_shared_collection_name(c.collection.name)]
    variant_children = [c for c in active_children if not _is_shared_collection_name(c.collection.name)]

    # Categories always branch into options if they have >=1 variant child.
    # Nested options branch if they have >=2 variant children (e.g. CFM56 -> CFM56A / CFM56B).
    is_branch = (len(variant_children) >= 1) if is_category else (len(variant_children) >= 2)

    def register_layer(suffix, layer_label, layer_path, meshes_list):
        if not meshes_list:
            return None
        unique_objs = sorted({o.name: o for o in meshes_list}.values(), key=lambda o: o.name)
        raw_layer_id = node_id if not suffix else f"{node_id}__{_slug_segment(suffix)}"
        layer_id = _unique_id(raw_layer_id, used_layer_ids)
        layers[layer_id] = {
            "id": layer_id,
            "label": layer_label,
            "path": "/".join(layer_path),
            "meshes": unique_objs,
        }
        return layer_id

    inherited_map = {o.name: o for o in (inherited_shared_meshes or [])}

    if not is_branch:
        merged_map = dict(inherited_map)
        for obj in _collect_subtree_meshes(lc, context, respect_variant_visibility):
            merged_map[obj.name] = obj
        meshes = [merged_map[k] for k in sorted(merged_map.keys())]
        if not meshes:
            warnings.append(
                f"Customization option '{'/'.join(node_path)}' has no eligible meshes (kept as empty option)."
            )
            return {
                "id": node_id,
                "label": label,
                "layer_ids": [],
                "shared_layer_ids": [],
                "empty": True,
            }, lc
        lid = register_layer("", label, node_path, meshes)
        return {
            "id": node_id,
            "label": label,
            "layer_ids": [lid] if lid else [],
            "shared_layer_ids": [],
        }, lc

    # Merge any direct meshes and Shared sub-collections into the inherited pool
    # so every child variant bakes with them (proper self-shadowing, fewer layers).
    branch_shared_map = dict(inherited_map)
    for obj in direct_meshes:
        branch_shared_map[obj.name] = obj
    for sc in shared_children:
        for obj in _collect_subtree_meshes(sc, context, respect_variant_visibility):
            branch_shared_map[obj.name] = obj
    branch_shared_meshes = [branch_shared_map[k] for k in sorted(branch_shared_map.keys())]

    options = []
    visible_option_ids = []
    for child_lc in variant_children:
        child_node, _ = _build_option_node(
            lc=child_lc,
            path_parts=node_path,
            context=context,
            respect_variant_visibility=respect_variant_visibility,
            layers=layers,
            used_node_ids=used_node_ids,
            used_layer_ids=used_layer_ids,
            warnings=warnings,
            is_category=False,
            inherited_shared_meshes=branch_shared_meshes,
        )
        options.append(child_node)
        if _is_collection_visible(child_lc):
            visible_option_ids.append(child_node["id"])

    default_option_id = visible_option_ids[0] if visible_option_ids else (options[0]["id"] if options else None)
    if len(visible_option_ids) > 1:
        warnings.append(
            f"Multiple options are visible under '{'/'.join(node_path)}'; "
            f"defaulting to '{default_option_id}'."
        )

    return {
        "id": node_id,
        "label": label,
        "shared_layer_ids": [],
        "layer_ids": [],
        "default_option_id": default_option_id,
        "options": options,
    }, lc


def scan_customization_plan(
    context,
    customization_collection=None,
    respect_variant_visibility: bool = True,
):
    """Analyze the Blender hierarchy into base_meshes + customization categories & layers."""
    warnings = []
    root_coll = resolve_customization_collection(customization_collection)
    if root_coll is None:
        return {
            "found": False,
            "root_name": "",
            "categories": [],
            "layers": {},
            "base_meshes": get_visible_meshes(context),
            "all_meshes": get_visible_meshes(context),
            "root_direct_meshes": [],
            "warnings": ["No customization collection selected and no 'Customization' collection found."],
        }

    root_lc = _find_layer_collection(context.view_layer.layer_collection, root_coll)
    if root_lc is None:
        return {
            "found": False,
            "root_name": root_coll.name,
            "categories": [],
            "layers": {},
            "base_meshes": get_visible_meshes(context),
            "all_meshes": get_visible_meshes(context),
            "root_direct_meshes": [],
            "warnings": [
                f"Collection '{root_coll.name}' is not linked in active View Layer '{context.view_layer.name}'."
            ],
        }

    owned_by_categories = set()
    owned_by_root_shared = set()
    root_shared_eligible = []

    categories = []
    layers = {}
    used_node_ids = set()
    used_layer_ids = set()

    for child_lc in root_lc.children:
        if child_lc.exclude:
            continue
        if _is_shared_collection_name(child_lc.collection.name):
            owned_by_root_shared.update(_collect_all_subtree_objs(child_lc))
            root_shared_eligible.extend(
                _collect_subtree_meshes(child_lc, context, respect_variant_visibility)
            )
            continue

        owned_by_categories.update(_collect_all_subtree_objs(child_lc))
        cat_node, _ = _build_option_node(
            lc=child_lc,
            path_parts=[],
            context=context,
            respect_variant_visibility=respect_variant_visibility,
            layers=layers,
            used_node_ids=used_node_ids,
            used_layer_ids=used_layer_ids,
            warnings=warnings,
            is_category=True,
        )
        # If a top-level category had no child collections (just meshes), wrap it as a single option
        if "options" not in cat_node:
            warnings.append(
                f"Category '{cat_node['label']}' has no sub-collections; treating its meshes as a single option."
            )
            cat_node = {
                "id": cat_node["id"],
                "label": cat_node["label"],
                "shared_layer_ids": [],
                "default_option_id": cat_node["id"],
                "options": [cat_node],
            }
        else:
            cat_node.pop("layer_ids", None)
        categories.append(cat_node)

    # Direct meshes inside the Customization root collection stay in the always-on base model
    root_direct_meshes = _collect_direct_meshes(root_lc, context, respect_variant_visibility)

    base_map = {}
    for obj in get_visible_meshes(context):
        if obj not in owned_by_categories and obj not in owned_by_root_shared:
            base_map[obj.name] = obj
    for obj in root_direct_meshes:
        if obj not in owned_by_categories:
            base_map[obj.name] = obj
    for obj in root_shared_eligible:
        if obj not in owned_by_categories:
            base_map[obj.name] = obj
    base_meshes = [base_map[k] for k in sorted(base_map.keys())]

    all_map = dict(base_map)
    for layer_info in layers.values():
        for obj in layer_info["meshes"]:
            all_map[obj.name] = obj
    all_meshes = [all_map[k] for k in sorted(all_map.keys())]

    return {
        "found": True,
        "root_name": root_coll.name,
        "categories": categories,
        "layers": layers,
        "base_meshes": base_meshes,
        "all_meshes": all_meshes,
        "root_direct_meshes": root_direct_meshes,
        "warnings": warnings,
    }


def detect_uv_sheets(context, group_by: str = "MESH", meshes=None):
    """Discover UV sheets grouped either by mesh object name or unique material name."""
    warnings = []
    if meshes is None:
        meshes = get_visible_meshes(context)
    if not meshes:
        return [], ["No eligible mesh objects found."]

    if group_by == "MESH":
        sorted_meshes = sorted({o.name: o for o in meshes}.values(), key=lambda o: o.name)
        for obj in sorted_meshes:
            if len(obj.data.uv_layers) == 0:
                warnings.append(f"Mesh '{obj.name}' has no UV map (it will bake at UV 0,0).")
        if len(sorted_meshes) > 255:
            warnings.append("More than 255 meshes detected; only the first 255 fit in sheet_id.")
            sorted_meshes = sorted_meshes[:255]

        sheets = []
        for i, obj in enumerate(sorted_meshes, start=1):
            primary_mat = ""
            for slot in obj.material_slots:
                if slot.material is not None:
                    primary_mat = slot.material.name
                    break
            sheets.append(
                {
                    "sheet_id": i,
                    "name": obj.name,
                    "material_name": primary_mat or obj.name,
                    "mesh_count": 1,
                }
            )
        return sheets, warnings

    mat_to_meshes = {}
    for obj in meshes:
        if len(obj.data.uv_layers) == 0:
            warnings.append(f"Mesh '{obj.name}' has no UV map (it will bake at UV 0,0).")

        n_polys = len(obj.data.polygons)
        if n_polys > 0:
            mat_idx = np.empty(n_polys, dtype=np.int32)
            obj.data.polygons.foreach_get("material_index", mat_idx)
            used_indices = np.unique(mat_idx).tolist()
        else:
            used_indices = []
        for idx in used_indices:
            if idx < 0 or idx >= len(obj.material_slots):
                warnings.append(f"Mesh '{obj.name}' has a polygon with an invalid material slot.")
                continue
            mat = obj.material_slots[idx].material
            if mat is None:
                warnings.append(f"Mesh '{obj.name}' slot {idx} has no material assigned.")
                continue
            mat_to_meshes.setdefault(mat.name, set()).add(obj.name)

    sorted_names = sorted(mat_to_meshes.keys())
    if len(sorted_names) > 255:
        warnings.append("More than 255 materials detected; only the first 255 fit in sheet_id.")
        sorted_names = sorted_names[:255]

    sheets = [
        {
            "sheet_id": i,
            "name": mat_name,
            "material_name": mat_name,
            "mesh_count": len(mat_to_meshes[mat_name]),
        }
        for i, mat_name in enumerate(sorted_names, start=1)
    ]
    return sheets, warnings


def detect_livery_groups(sheets, meshes, group_by: str = "MESH"):
    """Build manifest livery_groups automatically from '{mesh name}__{group name}' naming."""
    warnings = []
    if not sheets:
        return [], warnings

    groups_map = {}
    unassigned_count = 0

    if group_by == "MESH":
        for s in sheets:
            grp = parse_livery_group_name(s["name"])
            if grp:
                groups_map.setdefault(grp, []).append(s["sheet_id"])
            else:
                unassigned_count += 1
    else:
        mat_groups = {}
        for obj in meshes:
            grp = parse_livery_group_name(obj.name)
            n_polys = len(obj.data.polygons)
            if n_polys > 0:
                mat_idx = np.empty(n_polys, dtype=np.int32)
                obj.data.polygons.foreach_get("material_index", mat_idx)
                used_indices = np.unique(mat_idx).tolist()
            else:
                used_indices = []
            for idx in used_indices:
                if 0 <= idx < len(obj.material_slots):
                    mat = obj.material_slots[idx].material
                    if mat is not None:
                        mat_groups.setdefault(mat.name, set()).add(grp)

        for s in sheets:
            found = mat_groups.get(s["material_name"], set())
            non_none = {g for g in found if g is not None}
            if len(non_none) == 1 and None not in found:
                grp = next(iter(non_none))
                groups_map.setdefault(grp, []).append(s["sheet_id"])
            elif len(non_none) > 1 or (len(non_none) == 1 and None in found):
                warnings.append(
                    f"Material '{s['name']}' is shared by meshes with conflicting __Group names; left unassigned."
                )
                unassigned_count += 1
            else:
                unassigned_count += 1

    used_ids = set()
    livery_groups = []
    for label in sorted(groups_map.keys(), key=lambda x: x.lower()):
        if re.search(r"\.\d{3}$", label):
            warnings.append(
                f"Auto-group '{label}' ends with a Blender duplicate suffix (e.g. .001). "
                "Place the number before '__' if this wasn't intended."
            )
        livery_groups.append(
            {
                "id": _unique_id(_slug_segment(label), used_ids),
                "label": label,
                "sheet_ids": sorted(set(groups_map[label])),
            }
        )
    return livery_groups, warnings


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


def _make_uv_emit_nodes(nt, sheet_id: int, wrap_uvs: bool):
    emit = nt.nodes.new("ShaderNodeEmission")
    comb = nt.nodes.new("ShaderNodeCombineXYZ")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    tc = nt.nodes.new("ShaderNodeTexCoord")

    nt.links.new(tc.outputs["UV"], sep.inputs["Vector"])

    if wrap_uvs:
        u_wrap = nt.nodes.new("ShaderNodeMath")
        u_wrap.operation = "FRACT"
        v_wrap = nt.nodes.new("ShaderNodeMath")
        v_wrap.operation = "FRACT"
        nt.links.new(sep.outputs["X"], u_wrap.inputs[0])
        nt.links.new(sep.outputs["Y"], v_wrap.inputs[0])
        nt.links.new(u_wrap.outputs["Value"], comb.inputs["X"])
        nt.links.new(v_wrap.outputs["Value"], comb.inputs["Y"])
    else:
        nt.links.new(sep.outputs["X"], comb.inputs["X"])
        nt.links.new(sep.outputs["Y"], comb.inputs["Y"])

    comb.inputs["Z"].default_value = float(sheet_id) / 255.0
    emit.inputs["Strength"].default_value = 1.0
    nt.links.new(comb.outputs["Vector"], emit.inputs["Color"])
    return emit.outputs["Emission"]


def _replace_opaque_with_shader(nt, from_socket, target_sock, cache):
    """Replace opaque shaders with target_sock while keeping Transparent BSDF & Alpha masks intact."""
    if from_socket in cache:
        return cache[from_socket]

    node = from_socket.node
    if node.type == "BSDF_TRANSPARENT":
        cache[from_socket] = from_socket
        return from_socket

    if node.type == "MIX_SHADER":
        s1_in = node.inputs[1]
        s2_in = node.inputs[2]
        if s1_in.is_linked:
            nt.links.new(
                _replace_opaque_with_shader(nt, s1_in.links[0].from_socket, target_sock, cache),
                s1_in,
            )
        if s2_in.is_linked:
            nt.links.new(
                _replace_opaque_with_shader(nt, s2_in.links[0].from_socket, target_sock, cache),
                s2_in,
            )
        cache[from_socket] = from_socket
        return from_socket

    if node.type == "ADD_SHADER":
        for idx in (0, 1):
            inp = node.inputs[idx]
            if inp.is_linked:
                nt.links.new(
                    _replace_opaque_with_shader(nt, inp.links[0].from_socket, target_sock, cache),
                    inp,
                )
        cache[from_socket] = from_socket
        return from_socket

    alpha_sock = node.inputs.get("Alpha") if node.type == "BSDF_PRINCIPLED" else None
    if alpha_sock is not None and (alpha_sock.is_linked or alpha_sock.default_value < 0.999):
        transp = nt.nodes.new("ShaderNodeBsdfTransparent")
        mix = nt.nodes.new("ShaderNodeMixShader")
        if alpha_sock.is_linked:
            nt.links.new(alpha_sock.links[0].from_socket, mix.inputs["Fac"])
        else:
            mix.inputs["Fac"].default_value = float(alpha_sock.default_value)
        nt.links.new(transp.outputs["BSDF"], mix.inputs[1])
        nt.links.new(target_sock, mix.inputs[2])
        cache[from_socket] = mix.outputs["Shader"]
        return mix.outputs["Shader"]

    cache[from_socket] = target_sock
    return target_sock


def _find_active_output(nt):
    for n in nt.nodes:
        if n.type == "OUTPUT_MATERIAL" and n.is_active_output:
            return n
    for n in nt.nodes:
        if n.type == "OUTPUT_MATERIAL":
            return n
    return None


def _make_uv_material(sheet_id: int, wrap_uvs: bool, orig_mat=None):
    """Build a UV-lookup material. If orig_mat has transparency, let rays pass straight through."""
    if orig_mat is not None and getattr(orig_mat, "use_nodes", True) and orig_mat.node_tree is not None:
        temp_mat = orig_mat.copy()
        temp_mat.name = f"_3XAMERTemp_UV_{sheet_id}_{orig_mat.name}"
        nt = temp_mat.node_tree
        out_node = _find_active_output(nt)
        if out_node is not None and out_node.inputs["Surface"].is_linked:
            uv_emit_sock = _make_uv_emit_nodes(nt, sheet_id, wrap_uvs)
            orig_src = out_node.inputs["Surface"].links[0].from_socket
            new_src = _replace_opaque_with_shader(nt, orig_src, uv_emit_sock, {})
            if new_src != orig_src:
                nt.links.new(new_src, out_node.inputs["Surface"])
            return temp_mat
        bpy.data.materials.remove(temp_mat)

    mat = bpy.data.materials.new(name=f"_3XAMERTemp_UV_{sheet_id}")
    _ensure_nodes(mat)
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    uv_emit_sock = _make_uv_emit_nodes(nt, sheet_id, wrap_uvs)
    nt.links.new(uv_emit_sock, out.inputs["Surface"])
    return mat


def _make_depth_material(orig_mat=None):
    """Build a linear View-Z-Depth emission material preserving transparency/alpha cutouts."""

    def build_emit(nt):
        cam = nt.nodes.new("ShaderNodeCameraData")
        emit = nt.nodes.new("ShaderNodeEmission")
        emit.inputs["Strength"].default_value = 1.0
        nt.links.new(cam.outputs["View Z Depth"], emit.inputs["Color"])
        return emit.outputs["Emission"]

    if orig_mat is not None and getattr(orig_mat, "use_nodes", True) and orig_mat.node_tree is not None:
        temp_mat = orig_mat.copy()
        temp_mat.name = f"_3XAMERTemp_Depth_{orig_mat.name}"
        nt = temp_mat.node_tree
        out_node = _find_active_output(nt)
        if out_node is not None and out_node.inputs["Surface"].is_linked:
            emit_sock = build_emit(nt)
            orig_src = out_node.inputs["Surface"].links[0].from_socket
            new_src = _replace_opaque_with_shader(nt, orig_src, emit_sock, {})
            if new_src != orig_src:
                nt.links.new(new_src, out_node.inputs["Surface"])
            return temp_mat
        bpy.data.materials.remove(temp_mat)

    mat = bpy.data.materials.new(name="_3XAMERTemp_Depth")
    _ensure_nodes(mat)
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(build_emit(nt), out.inputs["Surface"])
    return mat


def _convert_shader_socket_to_unlit(nt, from_socket, cache):
    """Recursively replace BSDF nodes with unlit Emission using Base Color / Color + Alpha."""
    if from_socket in cache:
        return cache[from_socket]

    node = from_socket.node
    if node.type == "BSDF_TRANSPARENT":
        cache[from_socket] = from_socket
        return from_socket

    if node.type == "GROUP":
        orig_in = node.inputs.get("Original")
        if orig_in is not None and orig_in.is_linked and orig_in.type == "SHADER":
            converted = _convert_shader_socket_to_unlit(nt, orig_in.links[0].from_socket, cache)
            cache[from_socket] = converted
            return converted
        cache[from_socket] = from_socket
        return from_socket

    bsdf_types = {
        "BSDF_PRINCIPLED",
        "BSDF_DIFFUSE",
        "BSDF_GLOSSY",
        "BSDF_GLASS",
        "BSDF_REFRACTION",
        "BSDF_TOON",
        "BSDF_TRANSLUCENT",
        "SUBSURFACE_SCATTERING",
    }

    if node.type in bsdf_types:
        color_sock = node.inputs.get("Base Color") or node.inputs.get("Color")
        emit = nt.nodes.new("ShaderNodeEmission")
        emit.inputs["Strength"].default_value = 1.0
        if color_sock is not None:
            if color_sock.is_linked:
                nt.links.new(color_sock.links[0].from_socket, emit.inputs["Color"])
            else:
                emit.inputs["Color"].default_value = tuple(color_sock.default_value)
        else:
            emit.inputs["Color"].default_value = (0.85, 0.85, 0.85, 1.0)

        out_sock = emit.outputs["Emission"]
        alpha_sock = node.inputs.get("Alpha") if node.type == "BSDF_PRINCIPLED" else None
        if alpha_sock is not None and (alpha_sock.is_linked or alpha_sock.default_value < 0.999):
            transp = nt.nodes.new("ShaderNodeBsdfTransparent")
            mix = nt.nodes.new("ShaderNodeMixShader")
            if alpha_sock.is_linked:
                nt.links.new(alpha_sock.links[0].from_socket, mix.inputs["Fac"])
            else:
                mix.inputs["Fac"].default_value = float(alpha_sock.default_value)
            nt.links.new(transp.outputs["BSDF"], mix.inputs[1])
            nt.links.new(out_sock, mix.inputs[2])
            out_sock = mix.outputs["Shader"]

        cache[from_socket] = out_sock
        return out_sock

    if node.type == "MIX_SHADER":
        s1_in = node.inputs[1]
        s2_in = node.inputs[2]
        if s1_in.is_linked:
            nt.links.new(_convert_shader_socket_to_unlit(nt, s1_in.links[0].from_socket, cache), s1_in)
        if s2_in.is_linked:
            nt.links.new(_convert_shader_socket_to_unlit(nt, s2_in.links[0].from_socket, cache), s2_in)
        cache[from_socket] = from_socket
        return from_socket

    if node.type == "ADD_SHADER":
        for idx in (0, 1):
            inp = node.inputs[idx]
            if inp.is_linked:
                nt.links.new(_convert_shader_socket_to_unlit(nt, inp.links[0].from_socket, cache), inp)
        cache[from_socket] = from_socket
        return from_socket

    cache[from_socket] = from_socket
    return from_socket


def _make_unlit_base_material(orig_mat):
    """Clone a material and turn its surface shader into unlit Base Color emission."""
    if orig_mat is None:
        m = bpy.data.materials.new(name="_3XAMERTemp_Base_Empty")
        _ensure_nodes(m)
        nt = m.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        emit = nt.nodes.new("ShaderNodeEmission")
        emit.inputs["Color"].default_value = (0.85, 0.85, 0.85, 1.0)
        emit.inputs["Strength"].default_value = 1.0
        nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
        return m

    if not getattr(orig_mat, "use_nodes", True) or orig_mat.node_tree is None:
        m = bpy.data.materials.new(name=f"_3XAMERTemp_Base_{orig_mat.name}")
        _ensure_nodes(m)
        nt = m.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        emit = nt.nodes.new("ShaderNodeEmission")
        emit.inputs["Color"].default_value = tuple(orig_mat.diffuse_color)
        emit.inputs["Strength"].default_value = 1.0
        nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
        return m

    temp_mat = orig_mat.copy()
    temp_mat.name = f"_3XAMERTemp_Base_{orig_mat.name}"
    nt = temp_mat.node_tree

    out_node = _find_active_output(nt)
    if out_node is not None and out_node.inputs["Surface"].is_linked:
        orig_src = out_node.inputs["Surface"].links[0].from_socket
        new_src = _convert_shader_socket_to_unlit(nt, orig_src, {})
        if new_src != orig_src:
            nt.links.new(new_src, out_node.inputs["Surface"])

    return temp_mat


def _make_cel_white_material(orig_mat=None):
    """White diffuse shader that preserves Transparent BSDF and Alpha cutouts for Pass 3."""
    if orig_mat is not None and getattr(orig_mat, "use_nodes", True) and orig_mat.node_tree is not None:
        temp_mat = orig_mat.copy()
        temp_mat.name = f"_3XAMERTemp_CelWhite_{orig_mat.name}"
        nt = temp_mat.node_tree
        out_node = _find_active_output(nt)
        if out_node is not None and out_node.inputs["Surface"].is_linked:
            diff = nt.nodes.new("ShaderNodeBsdfDiffuse")
            diff.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
            diff.inputs["Roughness"].default_value = 0.0
            orig_src = out_node.inputs["Surface"].links[0].from_socket
            new_src = _replace_opaque_with_shader(nt, orig_src, diff.outputs["BSDF"], {})
            if new_src != orig_src:
                nt.links.new(new_src, out_node.inputs["Surface"])
            return temp_mat
        bpy.data.materials.remove(temp_mat)

    mat = bpy.data.materials.new(name="_3XAMERTemp_CelWhite")
    _ensure_nodes(mat)
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    diff = nt.nodes.new("ShaderNodeBsdfDiffuse")
    diff.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    diff.inputs["Roughness"].default_value = 0.0
    nt.links.new(diff.outputs["BSDF"], out.inputs["Surface"])
    return mat


def _pack_exr_to_uv_pngs(exr_path: str, uv_hi_path: str, uv_lo_path: str, wrap_uvs: bool = True):
    img = bpy.data.images.load(exr_path, check_existing=False)
    try:
        w, h = img.size[0], img.size[1]
        buf = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(buf)
    finally:
        bpy.data.images.remove(img)

    rgba = buf.reshape((h, w, 4))[::-1, :, :]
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

        u_raw = strip[:, :, 0]
        v_raw = strip[:, :, 1]
        if wrap_uvs:
            u_norm = np.where((u_raw >= -1e-6) & (u_raw <= 1.0 + 1e-6), np.clip(u_raw, 0.0, 1.0), np.mod(u_raw, 1.0))
            v_norm = np.where((v_raw >= -1e-6) & (v_raw <= 1.0 + 1e-6), np.clip(v_raw, 0.0, 1.0), np.mod(v_raw, 1.0))
        else:
            u_norm = np.clip(u_raw, 0.0, 1.0)
            v_norm = np.clip(v_raw, 0.0, 1.0)

        u16 = np.rint(u_norm * 65535.0).astype(np.uint16)
        v16 = np.rint(v_norm * 65535.0).astype(np.uint16)
        sid = np.clip(np.rint(strip[:, :, 2] * 255.0), 1, 255).astype(np.uint8)

        hi_strip = uv_hi[y0:y1]
        hi_strip[mask, 0] = ((u16[mask] >> 8) & 0xFF).astype(np.uint8)
        hi_strip[mask, 1] = ((v16[mask] >> 8) & 0xFF).astype(np.uint8)
        hi_strip[mask, 2] = sid[mask]

        lo_strip = uv_lo[y0:y1]
        lo_strip[mask, 0] = (u16[mask] & 0xFF).astype(np.uint8)
        lo_strip[mask, 1] = (v16[mask] & 0xFF).astype(np.uint8)
        lo_strip[mask, 2] = 255

    del rgba, buf
    save_rgba8_png(uv_hi_path, uv_hi)
    del uv_hi
    save_rgba8_png(uv_lo_path, uv_lo)
    del uv_lo
    gc.collect()


def _pack_exr_to_depth_png(exr_path: str, depth_path: str, clip_start: float, clip_end: float):
    """Pack linear ortho View Z Depth into 24-bit big-endian RGB (A=255 hit, A=0 sky)."""
    img = bpy.data.images.load(exr_path, check_existing=False)
    try:
        w, h = img.size[0], img.size[1]
        buf = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(buf)
    finally:
        bpy.data.images.remove(img)

    rgba = buf.reshape((h, w, 4))[::-1, :, :]
    depth_rgba = np.zeros((h, w, 4), dtype=np.uint8)
    depth_rgba[:, :, 0] = 255
    depth_rgba[:, :, 1] = 255
    depth_rgba[:, :, 2] = 255

    depth_span = max(float(clip_end - clip_start), 1e-6)
    chunk_rows = 512
    for y0 in range(0, h, chunk_rows):
        y1 = min(y0 + chunk_rows, h)
        strip = rgba[y0:y1]
        mask = strip[:, :, 3] > 0.5
        if not np.any(mask):
            continue

        z_raw = strip[:, :, 0]
        d_norm = np.clip((z_raw - clip_start) / depth_span, 0.0, 1.0)
        d24 = np.rint(d_norm * 16777215.0).astype(np.uint32)

        out_strip = depth_rgba[y0:y1]
        out_strip[mask, 0] = ((d24[mask] >> 16) & 0xFF).astype(np.uint8)
        out_strip[mask, 1] = ((d24[mask] >> 8) & 0xFF).astype(np.uint8)
        out_strip[mask, 2] = (d24[mask] & 0xFF).astype(np.uint8)
        out_strip[mask, 3] = 255

    del rgba, buf
    save_rgba8_png(depth_path, depth_rgba)
    del depth_rgba
    gc.collect()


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
):
    scene = context.scene
    view_layer = context.view_layer
    wm = getattr(context, "window_manager", None)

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

    sheets, sheet_warnings = detect_uv_sheets(context, group_by=sheet_grouping, meshes=all_meshes)
    warnings.extend(sheet_warnings)
    if not sheets:
        raise RuntimeError("No UV sheets could be generated. Check eligible meshes and materials.")

    livery_groups = []
    if auto_group_from_names:
        livery_groups, group_warnings = detect_livery_groups(sheets, all_meshes, group_by=sheet_grouping)
        warnings.extend(group_warnings)

    resolved_zip = bpy.path.abspath(output_zip)
    if not resolved_zip.lower().endswith(".zip"):
        resolved_zip += ".zip"
    os.makedirs(os.path.dirname(os.path.abspath(resolved_zip)), exist_ok=True)

    orig_cam = scene.camera
    orig_world = scene.world
    orig_override = view_layer.material_override
    orig_engine = scene.render.engine
    orig_res_x = scene.render.resolution_x
    orig_res_y = scene.render.resolution_y
    orig_res_pct = scene.render.resolution_percentage
    orig_film_transp = scene.render.film_transparent
    orig_use_comp = scene.render.use_compositing
    orig_use_seq = scene.render.use_sequencer
    orig_dither = scene.render.dither_intensity
    orig_filepath = scene.render.filepath
    orig_use_ext = scene.render.use_file_extension
    orig_media_type = getattr(scene.render.image_settings, "media_type", None)
    orig_file_format = scene.render.image_settings.file_format
    orig_color_mode = scene.render.image_settings.color_mode
    orig_color_depth = scene.render.image_settings.color_depth
    orig_exr_codec = scene.render.image_settings.exr_codec
    orig_png_compression = scene.render.image_settings.compression
    orig_adaptive = scene.cycles.use_adaptive_sampling
    orig_view_transform = scene.view_settings.view_transform
    orig_look = scene.view_settings.look
    orig_exposure = scene.view_settings.exposure
    orig_gamma = scene.view_settings.gamma

    orig_cycles_device = scene.cycles.device
    orig_cycles_samples = scene.cycles.samples
    orig_cycles_denoise = scene.cycles.use_denoising
    orig_cycles_filter_type = scene.cycles.pixel_filter_type
    orig_cycles_filter_width = scene.cycles.filter_width
    orig_cycles_bounces = scene.cycles.max_bounces
    orig_transp_bounces = scene.cycles.transparent_max_bounces

    orig_hide_render = {obj: obj.hide_render for obj in scene.objects}
    orig_visible_camera = {
        obj: obj.visible_camera for obj in scene.objects if hasattr(obj, "visible_camera")
    }
    orig_coll_hide_render = {col: col.hide_render for col in bpy.data.collections}

    orig_data_mats = {obj.data: list(obj.data.materials) for obj in all_meshes}
    orig_all_obj_slots = [
        (obj, i, slot.link, slot.material)
        for obj in all_meshes
        for i, slot in enumerate(obj.material_slots)
    ]

    temp_objects = []
    temp_datas = []
    temp_mats = []
    temp_world = None
    progress_started = False

    def restore_original_materials():
        for obj, idx, orig_link, orig_m in orig_all_obj_slots:
            if idx < len(obj.material_slots):
                obj.material_slots[idx].link = orig_link
                if orig_link == "OBJECT":
                    obj.material_slots[idx].material = orig_m
        for mesh_data, mats_list in orig_data_mats.items():
            for i, m in enumerate(mats_list):
                if i < len(mesh_data.materials):
                    mesh_data.materials[i] = m
                else:
                    mesh_data.materials.append(m)
            while len(mesh_data.materials) > len(mats_list):
                mesh_data.materials.pop()

    def set_scene_render_visibility(visible_set, shadow_only_set=None):
        shadow_only = shadow_only_set or set()
        combined = visible_set | shadow_only
        temp_set = set(temp_objects)
        for obj in scene.objects:
            if obj in temp_set:
                continue
            if obj.type in {"MESH", "CURVE", "SURFACE", "META", "FONT", "LIGHT"}:
                obj.hide_render = obj not in combined
                if hasattr(obj, "visible_camera"):
                    obj.visible_camera = obj in visible_set

    try:
        # Ensure no parent collection's camera icon blocks rendering of hidden variant collections
        if has_customization:
            for col in bpy.data.collections:
                col.hide_render = False

        # Compute ONE shared bounding box over base + all customization meshes
        world_pts = _collect_world_points(context, all_meshes)
        pts_min = world_pts.min(axis=0)
        pts_max = world_pts.max(axis=0)
        bbox_center = Vector(((pts_min + pts_max) * 0.5).tolist())

        cam_data = bpy.data.cameras.new("_3XAMERTemp_Cam")
        cam_data.type = "ORTHO"
        cam_obj = bpy.data.objects.new("_3XAMERTemp_Cam", cam_data)
        scene.collection.objects.link(cam_obj)
        scene.camera = cam_obj
        temp_objects.append(cam_obj)
        temp_datas.append(cam_data)

        sun_obj = None
        if include_shading_pass:
            sun_data = bpy.data.lights.new("_3XAMERTemp_CelSun", type="SUN")
            sun_data.energy = math.pi
            sun_data.angle = 0.0
            sun_obj = bpy.data.objects.new("_3XAMERTemp_CelSun", sun_data)
            scene.collection.objects.link(sun_obj)
            temp_objects.append(sun_obj)
            temp_datas.append(sun_data)

        temp_world = bpy.data.worlds.new("_3XAMERTemp_World")
        _ensure_nodes(temp_world)
        bg = temp_world.node_tree.nodes.get("Background")
        if bg:
            bg.inputs["Color"].default_value = (0.0, 0.0, 0.0, 1.0)
            bg.inputs["Strength"].default_value = 0.0
        scene.world = temp_world

        sheet_id_by_name = {s["name"]: s["sheet_id"] for s in sheets}

        uv_mat_cache = {}
        cel_mat_cache = {}
        depth_mat_cache = {}

        def get_uv_mat(sheet_id: int, orig_mat):
            key = (sheet_id, orig_mat.name if orig_mat is not None else "")
            if key not in uv_mat_cache:
                m_uv = _make_uv_material(sheet_id, wrap_uvs=wrap_uvs, orig_mat=orig_mat)
                uv_mat_cache[key] = m_uv
                temp_mats.append(m_uv)
            return uv_mat_cache[key]

        def get_cel_mat(orig_mat):
            key = orig_mat.name if orig_mat is not None else ""
            if key not in cel_mat_cache:
                m_cel = _make_cel_white_material(orig_mat)
                cel_mat_cache[key] = m_cel
                temp_mats.append(m_cel)
            return cel_mat_cache[key]

        def get_depth_mat(orig_mat):
            key = orig_mat.name if orig_mat is not None else ""
            if key not in depth_mat_cache:
                m_depth = _make_depth_material(orig_mat)
                depth_mat_cache[key] = m_depth
                temp_mats.append(m_depth)
            return depth_mat_cache[key]

        unique_orig_mat_names = set()
        for obj in all_meshes:
            for slot in obj.material_slots:
                if slot.material is not None:
                    unique_orig_mat_names.add(slot.material.name)

        empty_base_mat = _make_unlit_base_material(None)
        temp_mats.append(empty_base_mat)
        base_mats = {}
        for mat_name in unique_orig_mat_names:
            orig_mat = bpy.data.materials.get(mat_name)
            m_base = _make_unlit_base_material(orig_mat)
            base_mats[mat_name] = m_base
            temp_mats.append(m_base)

        scene.render.engine = "CYCLES"
        scene.cycles.device = "GPU" if use_gpu else "CPU"
        scene.cycles.transparent_max_bounces = 16
        scene.cycles.use_adaptive_sampling = False
        scene.render.image_settings.compression = 15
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

        # Precompute shared orthographic camera transforms for every view
        view_cam_transforms = {}
        for v in views:
            rot_mat = _look_at_matrix(v["dir"], v["up"])
            rot_np = np.array(rot_mat.to_3x3(), dtype=np.float32)
            centered = world_pts - np.array([bbox_center.x, bbox_center.y, bbox_center.z], dtype=np.float32)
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

            view_cam_transforms[v["id"]] = (cam_mw, ortho_scale, clip_start, clip_end)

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

        view_manifest = []
        layer_views_manifest = {}
        file_entries = []

        def apply_exr_settings():
            scene.cycles.samples = 1
            scene.cycles.use_denoising = False
            scene.cycles.pixel_filter_type = "BOX"
            scene.cycles.filter_width = 0.01
            scene.cycles.max_bounces = 0
            scene.view_settings.view_transform = "Raw"
            if hasattr(scene.render.image_settings, "media_type"):
                scene.render.image_settings.media_type = "IMAGE"
            scene.render.image_settings.file_format = "OPEN_EXR"
            scene.render.image_settings.color_mode = "RGBA"
            scene.render.image_settings.color_depth = "32"
            scene.render.image_settings.exr_codec = "ZIP"

        with tempfile.TemporaryDirectory() as tmpdir:
            for job in render_jobs:
                job_meshes = job["meshes"]
                job_set = set(job_meshes)
                rel_prefix = job["rel_prefix"]
                shadow_only_set = job["shadow_casters"] - job_set

                if not job["is_base"]:
                    layer_views_manifest[job["id"]] = {}

                # --- PASS 1: Transparency-aware UV ST-map lookup ---
                restore_original_materials()
                set_scene_render_visibility(job_set)
                if sun_obj is not None:
                    sun_obj.hide_render = True
                view_layer.material_override = None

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
                else:
                    touched_datas = {obj.data for obj in job_meshes}
                    for mesh_data in touched_datas:
                        mats_list = orig_data_mats[mesh_data]
                        for i, orig_m in enumerate(mats_list):
                            if orig_m and orig_m.name in sheet_id_by_name and i < len(mesh_data.materials):
                                mesh_data.materials[i] = get_uv_mat(sheet_id_by_name[orig_m.name], orig_m)
                    for obj, idx, orig_link, orig_m in orig_all_obj_slots:
                        if obj in job_set and orig_link == "OBJECT" and orig_m and orig_m.name in sheet_id_by_name:
                            obj.material_slots[idx].material = get_uv_mat(sheet_id_by_name[orig_m.name], orig_m)

                apply_exr_settings()

                for v in views:
                    print(f"[3XAMER] ({step_idx + 1}/{total_steps}) [{job['id']}] UV pass: {v['id']}")
                    mw, ortho_scale, c_start, c_end = view_cam_transforms[v["id"]]
                    cam_obj.matrix_world = mw
                    cam_data.ortho_scale = ortho_scale
                    cam_data.clip_start = c_start
                    cam_data.clip_end = c_end

                    view_dir = os.path.join(tmpdir, *rel_prefix.split("/"), v["id"])
                    os.makedirs(view_dir, exist_ok=True)
                    temp_exr = os.path.join(view_dir, "uv_raw.exr")
                    uv_hi_abs = os.path.join(view_dir, "uv_hi.png")
                    uv_lo_abs = os.path.join(view_dir, "uv_lo.png")

                    scene.render.filepath = temp_exr
                    bpy.ops.render.render(write_still=True)
                    _pack_exr_to_uv_pngs(temp_exr, uv_hi_abs, uv_lo_abs, wrap_uvs=wrap_uvs)
                    os.remove(temp_exr)

                    file_entries.append((f"{rel_prefix}/{v['id']}/uv_hi.png", uv_hi_abs))
                    file_entries.append((f"{rel_prefix}/{v['id']}/uv_lo.png", uv_lo_abs))
                    step_idx += 1
                    if wm is not None:
                        wm.progress_update(step_idx)

                # --- PASS 2: Unlit original base texture pass ---
                restore_original_materials()
                set_scene_render_visibility(job_set)
                if sun_obj is not None:
                    sun_obj.hide_render = True
                view_layer.material_override = None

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

                scene.cycles.samples = max(1, min(shading_samples, 8))
                scene.cycles.use_denoising = False
                scene.cycles.pixel_filter_type = orig_cycles_filter_type
                scene.cycles.filter_width = orig_cycles_filter_width
                scene.cycles.max_bounces = 0
                scene.view_settings.view_transform = "Standard"
                scene.render.image_settings.file_format = "PNG"
                scene.render.image_settings.color_mode = "RGBA"
                scene.render.image_settings.color_depth = "8"

                for v in views:
                    print(f"[3XAMER] ({step_idx + 1}/{total_steps}) [{job['id']}] Base pass: {v['id']}")
                    mw, ortho_scale, c_start, c_end = view_cam_transforms[v["id"]]
                    cam_obj.matrix_world = mw
                    cam_data.ortho_scale = ortho_scale
                    cam_data.clip_start = c_start
                    cam_data.clip_end = c_end

                    view_dir = os.path.join(tmpdir, *rel_prefix.split("/"), v["id"])
                    base_abs = os.path.join(view_dir, "base.png")
                    scene.render.filepath = base_abs
                    bpy.ops.render.render(write_still=True)
                    file_entries.append((f"{rel_prefix}/{v['id']}/base.png", base_abs))

                    if job["is_base"]:
                        view_entry = {
                            "id": v["id"],
                            "label": v["label"],
                            "category": v["category"],
                            "ortho_scale": round(ortho_scale, 4),
                            "uv_hi": f"{rel_prefix}/{v['id']}/uv_hi.png",
                            "uv_lo": f"{rel_prefix}/{v['id']}/uv_lo.png",
                            "base": f"{rel_prefix}/{v['id']}/base.png",
                        }
                        if include_shading_pass:
                            view_entry["shading"] = f"{rel_prefix}/{v['id']}/shading.png"
                        if include_depth:
                            view_entry["depth"] = f"{rel_prefix}/{v['id']}/depth.png"
                        view_manifest.append(view_entry)
                    else:
                        layer_view_entry = {
                            "uv_hi": f"{rel_prefix}/{v['id']}/uv_hi.png",
                            "uv_lo": f"{rel_prefix}/{v['id']}/uv_lo.png",
                            "base": f"{rel_prefix}/{v['id']}/base.png",
                        }
                        if include_shading_pass:
                            layer_view_entry["shading"] = f"{rel_prefix}/{v['id']}/shading.png"
                        if include_depth:
                            layer_view_entry["depth"] = f"{rel_prefix}/{v['id']}/depth.png"
                        layer_views_manifest[job["id"]][v["id"]] = layer_view_entry

                    step_idx += 1
                    if wm is not None:
                        wm.progress_update(step_idx)

                # --- PASS 3 (optional): Transparency-aware direct-sun cel pass ---
                if include_shading_pass and sun_obj is not None:
                    restore_original_materials()
                    set_scene_render_visibility(job_set, shadow_only_set)
                    pass3_objs = job_set | shadow_only_set
                    for obj in pass3_objs:
                        if len(obj.material_slots) == 0:
                            obj.data.materials.append(None)
                        for slot in obj.material_slots:
                            orig_m = slot.material
                            slot.link = "OBJECT"
                            slot.material = get_cel_mat(orig_m)

                    sun_obj.hide_render = False
                    view_layer.material_override = None
                    scene.cycles.samples = shading_samples
                    scene.cycles.use_denoising = False
                    scene.cycles.max_bounces = 0
                    scene.view_settings.view_transform = "Raw"
                    scene.render.image_settings.file_format = "PNG"
                    scene.render.image_settings.color_mode = "RGBA"
                    scene.render.image_settings.color_depth = "8"

                    for v in views:
                        print(f"[3XAMER] ({step_idx + 1}/{total_steps}) [{job['id']}] Cel pass: {v['id']}")
                        mw, ortho_scale, c_start, c_end = view_cam_transforms[v["id"]]
                        cam_obj.matrix_world = mw
                        cam_data.ortho_scale = ortho_scale
                        cam_data.clip_start = c_start
                        cam_data.clip_end = c_end

                        horiz_cam = Vector((v["dir"].x, v["dir"].y, 0.0))
                        if horiz_cam.length < 1e-4:
                            horiz_cam = (fwd * 0.8 + right * 0.4).normalized()
                        else:
                            horiz_cam.normalize()
                        cam_right = up.cross(horiz_cam).normalized()
                        sun_dir_to_sun = (up * 0.87 + horiz_cam * 0.46 + cam_right * 0.16).normalized()
                        sun_obj.matrix_world = _look_at_matrix(sun_dir_to_sun, up)

                        view_dir = os.path.join(tmpdir, *rel_prefix.split("/"), v["id"])
                        shading_abs = os.path.join(view_dir, "shading.png")
                        scene.render.filepath = shading_abs
                        bpy.ops.render.render(write_still=True)
                        file_entries.append((f"{rel_prefix}/{v['id']}/shading.png", shading_abs))
                        step_idx += 1
                        if wm is not None:
                            wm.progress_update(step_idx)

                # --- PASS 4 (customization only): 24-bit linear orthographic depth pass ---
                if include_depth:
                    restore_original_materials()
                    set_scene_render_visibility(job_set)
                    if sun_obj is not None:
                        sun_obj.hide_render = True
                    view_layer.material_override = None

                    for obj in job_meshes:
                        if len(obj.material_slots) == 0:
                            obj.data.materials.append(None)
                        for slot in obj.material_slots:
                            orig_m = slot.material
                            slot.link = "OBJECT"
                            slot.material = get_depth_mat(orig_m)

                    apply_exr_settings()

                    for v in views:
                        print(f"[3XAMER] ({step_idx + 1}/{total_steps}) [{job['id']}] Depth pass: {v['id']}")
                        mw, ortho_scale, c_start, c_end = view_cam_transforms[v["id"]]
                        cam_obj.matrix_world = mw
                        cam_data.ortho_scale = ortho_scale
                        cam_data.clip_start = c_start
                        cam_data.clip_end = c_end

                        view_dir = os.path.join(tmpdir, *rel_prefix.split("/"), v["id"])
                        depth_exr = os.path.join(view_dir, "depth_raw.exr")
                        depth_abs = os.path.join(view_dir, "depth.png")

                        scene.render.filepath = depth_exr
                        bpy.ops.render.render(write_still=True)
                        _pack_exr_to_depth_png(depth_exr, depth_abs, c_start, c_end)
                        os.remove(depth_exr)

                        file_entries.append((f"{rel_prefix}/{v['id']}/depth.png", depth_abs))
                        step_idx += 1
                        if wm is not None:
                            wm.progress_update(step_idx)

            checksums = {rel: _sha256_file(abs_p) for rel, abs_p in file_entries}
            manifest = {
                "schema_version": SCHEMA_VERSION_CUSTOM if has_customization else SCHEMA_VERSION_STANDARD,
                "shading_model": "direct_lambert" if include_shading_pass else "unlit",
                "sheet_grouping": sheet_grouping.lower(),
                "aircraft_name": aircraft_name.strip()
                or _safe_slug(bpy.path.basename(bpy.data.filepath) or "aircraft"),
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
                    layers_manifest[layer_id] = {
                        "id": layer_info["id"],
                        "label": layer_info["label"],
                        "path": layer_info["path"],
                        "mesh_count": len(layer_info["meshes"]),
                        "views": layer_views_manifest.get(layer_id, {}),
                    }
                manifest["customization"] = {
                    "root_collection": cust_plan["root_name"],
                    "depth_encoding": "rgb24_norm",
                    "layers": layers_manifest,
                    "categories": cust_plan["categories"],
                }

            manifest_abs = os.path.join(tmpdir, "manifest.json")
            with open(manifest_abs, "w", encoding="utf-8") as mf:
                json.dump(manifest, mf, indent=2)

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

        layer_count = len(cust_plan["layers"]) if (has_customization and cust_plan is not None) else 0
        return resolved_zip, len(sheets), len(views), layer_count, warnings

    finally:
        if progress_started and wm is not None:
            wm.progress_end()

        restore_original_materials()
        view_layer.material_override = orig_override
        scene.camera = orig_cam
        scene.world = orig_world

        for obj in temp_objects:
            bpy.data.objects.remove(obj, do_unlink=True)
        for data in temp_datas:
            if isinstance(data, bpy.types.Camera):
                bpy.data.cameras.remove(data)
            elif isinstance(data, bpy.types.Light):
                bpy.data.lights.remove(data)
        for mat in temp_mats:
            bpy.data.materials.remove(mat)
        if temp_world:
            bpy.data.worlds.remove(temp_world)

        for obj, was_hidden in orig_hide_render.items():
            try:
                obj.hide_render = was_hidden
            except ReferenceError:
                pass
        for obj, was_visible in orig_visible_camera.items():
            try:
                obj.visible_camera = was_visible
            except ReferenceError:
                pass
        for col, was_hidden in orig_coll_hide_render.items():
            try:
                col.hide_render = was_hidden
            except ReferenceError:
                pass

        scene.render.engine = orig_engine
        scene.render.resolution_x = orig_res_x
        scene.render.resolution_y = orig_res_y
        scene.render.resolution_percentage = orig_res_pct
        scene.render.film_transparent = orig_film_transp
        scene.render.use_compositing = orig_use_comp
        scene.render.use_sequencer = orig_use_seq
        scene.render.dither_intensity = orig_dither
        scene.render.filepath = orig_filepath
        scene.render.use_file_extension = orig_use_ext
        if orig_media_type is not None:
            try:
                scene.render.image_settings.media_type = orig_media_type
            except (TypeError, ValueError):
                pass
        for attr, val in (
            ("file_format", orig_file_format),
            ("color_mode", orig_color_mode),
            ("color_depth", orig_color_depth),
            ("exr_codec", orig_exr_codec),
            ("compression", orig_png_compression),
        ):
            try:
                setattr(scene.render.image_settings, attr, val)
            except (TypeError, ValueError):
                pass
        scene.view_settings.view_transform = orig_view_transform
        scene.view_settings.look = orig_look
        scene.view_settings.exposure = orig_exposure
        scene.view_settings.gamma = orig_gamma

        scene.cycles.device = orig_cycles_device
        scene.cycles.samples = orig_cycles_samples
        scene.cycles.use_denoising = orig_cycles_denoise
        scene.cycles.use_adaptive_sampling = orig_adaptive
        scene.cycles.pixel_filter_type = orig_cycles_filter_type
        scene.cycles.filter_width = orig_cycles_filter_width
        scene.cycles.max_bounces = orig_cycles_bounces
        scene.cycles.transparent_max_bounces = orig_transp_bounces