import re

import bpy
import numpy as np

from .common import slug_segment, unique_id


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


def safe_hide_get(obj, view_layer) -> bool:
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
    if safe_hide_get(obj, context.view_layer):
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


def _extract_mesh_materials(obj, cache=None):
    """Read unique polygon material slot indices once per mesh and optionally cache the result."""
    if cache is not None and obj.name in cache:
        return cache[obj.name]

    mat_names = []
    issues = []
    n_polys = len(obj.data.polygons)
    if n_polys > 0:
        mat_idx = np.empty(n_polys, dtype=np.int32)
        obj.data.polygons.foreach_get("material_index", mat_idx)
        used_indices = np.unique(mat_idx).tolist()
    else:
        used_indices = []

    for idx in used_indices:
        if idx < 0 or idx >= len(obj.material_slots):
            issues.append(f"Mesh '{obj.name}' has a polygon with an invalid material slot.")
            continue
        mat = obj.material_slots[idx].material
        if mat is None:
            issues.append(f"Mesh '{obj.name}' slot {idx} has no material assigned.")
            continue
        mat_names.append(mat.name)

    result = (mat_names, issues)
    if cache is not None:
        cache[obj.name] = result
    return result


def get_visible_meshes(context):
    """Return every mesh currently visible in the 3D Viewport."""
    vl = context.view_layer
    return [obj for obj in vl.objects if obj.type == "MESH" and obj.visible_get(view_layer=vl)]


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
    raw_node_id = "__".join(slug_segment(p) for p in node_path)
    node_id = unique_id(raw_node_id, used_node_ids)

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
        raw_layer_id = node_id if not suffix else f"{node_id}__{slug_segment(suffix)}"
        layer_id = unique_id(raw_layer_id, used_layer_ids)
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

    default_option_id = (
        visible_option_ids[0] if visible_option_ids else (options[0]["id"] if options else None)
    )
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
        visible = get_visible_meshes(context)
        return {
            "found": False,
            "root_name": "",
            "categories": [],
            "layers": {},
            "base_meshes": visible,
            "all_meshes": visible,
            "root_direct_meshes": [],
            "warnings": ["No customization collection selected and no 'Customization' collection found."],
        }

    root_lc = _find_layer_collection(context.view_layer.layer_collection, root_coll)
    if root_lc is None:
        visible = get_visible_meshes(context)
        return {
            "found": False,
            "root_name": root_coll.name,
            "categories": [],
            "layers": {},
            "base_meshes": visible,
            "all_meshes": visible,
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


def detect_uv_sheets(context, group_by: str = "MESH", meshes=None, used_mats_cache=None):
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

        mat_names, issues = _extract_mesh_materials(obj, cache=used_mats_cache)
        warnings.extend(issues)
        for mat_name in mat_names:
            mat_to_meshes.setdefault(mat_name, set()).add(obj.name)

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


def detect_livery_groups(sheets, meshes, group_by: str = "MESH", used_mats_cache=None):
    """Build manifest livery_groups automatically from '{mesh name}__{group name}' naming."""
    warnings = []
    if not sheets:
        return [], warnings

    groups_map = {}

    if group_by == "MESH":
        for s in sheets:
            grp = parse_livery_group_name(s["name"])
            if grp:
                groups_map.setdefault(grp, []).append(s["sheet_id"])
    else:
        mat_groups = {}
        for obj in meshes:
            grp = parse_livery_group_name(obj.name)
            mat_names, _ = _extract_mesh_materials(obj, cache=used_mats_cache)
            for mat_name in mat_names:
                mat_groups.setdefault(mat_name, set()).add(grp)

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
                "id": unique_id(slug_segment(label), used_ids),
                "label": label,
                "sheet_ids": sorted(set(groups_map[label])),
            }
        )
    return livery_groups, warnings