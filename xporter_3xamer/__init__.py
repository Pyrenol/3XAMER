bl_info = {
    "name": "3XAMER Exporter",
    "author": "Saltaire",
    "version": (3, 0, 0),
    "blender": (3, 6, 0),
    "location": "View3D > Sidebar (N) > 3XAMER",
    "description": "Export aircraft meshes to .3xamer packages with tight framing and non-blocking rendering",
    "category": "Import-Export",
}

import traceback

import bpy
from bpy.props import (
    BoolProperty,
    EnumProperty,
    FloatProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)

if "exporter" in locals():
    import importlib

    from . import common, container, materials, packing, png_writer, render_state, scene_scan

    importlib.reload(common)
    importlib.reload(container)
    importlib.reload(png_writer)
    importlib.reload(packing)
    importlib.reload(materials)
    importlib.reload(scene_scan)
    importlib.reload(render_state)
    importlib.reload(exporter)
else:
    from . import exporter, scene_scan

_preview_cache = {"key": None, "data": None}


def _tag_view3d_redraw(context):
    screen = getattr(context, "screen", None)
    if screen is None:
        return
    for area in screen.areas:
        if area.type == "VIEW_3D":
            area.tag_redraw()


def _layer_coll_signature(layer_coll):
    return (
        layer_coll.collection.name,
        layer_coll.exclude,
        layer_coll.hide_viewport,
        layer_coll.collection.hide_viewport,
        tuple(_layer_coll_signature(c) for c in layer_coll.children),
    )


def _get_cached_preview_info(context, props, cust_coll):
    vl = context.view_layer
    cust_coll_name = cust_coll.name if cust_coll is not None else ""

    mesh_sig = tuple(
        (
            o.name,
            o.hide_viewport,
            scene_scan.safe_hide_get(o, vl),
            o.visible_get(view_layer=vl),
            len(o.data.polygons),
            tuple(s.material.name if s.material else "" for s in o.material_slots),
        )
        for o in vl.objects
        if o.type == "MESH"
    )
    tree_sig = _layer_coll_signature(vl.layer_collection) if props.has_customization else ()

    key = (
        vl.name,
        props.sheet_grouping,
        props.auto_group_from_names,
        props.has_customization,
        cust_coll_name,
        props.respect_variant_visibility,
        mesh_sig,
        tree_sig,
    )

    if _preview_cache["key"] != key:
        warnings = []
        cust_plan = None
        if props.has_customization:
            cust_plan = scene_scan.scan_customization_plan(
                context,
                customization_collection=props.customization_collection,
                respect_variant_visibility=props.respect_variant_visibility,
            )
            warnings.extend(cust_plan["warnings"])
            base_meshes = cust_plan["base_meshes"]
            all_meshes = cust_plan["all_meshes"]
        else:
            base_meshes = scene_scan.get_visible_meshes(context)
            all_meshes = base_meshes

        used_mats_cache = {}
        sheets, sheet_warnings = scene_scan.detect_uv_sheets(
            context,
            group_by=props.sheet_grouping,
            meshes=all_meshes,
            used_mats_cache=used_mats_cache,
        )
        warnings.extend(sheet_warnings)

        groups = []
        if props.auto_group_from_names and sheets:
            groups, group_warnings = scene_scan.detect_livery_groups(
                sheets,
                all_meshes,
                group_by=props.sheet_grouping,
                used_mats_cache=used_mats_cache,
            )
            warnings.extend(group_warnings)

        assigned_ids = {sid for g in groups for sid in g["sheet_ids"]}
        unassigned_count = sum(1 for s in sheets if s["sheet_id"] not in assigned_ids)

        _preview_cache["key"] = key
        _preview_cache["data"] = {
            "base_count": len(base_meshes),
            "sheets": sheets,
            "groups": groups,
            "unassigned_count": unassigned_count,
            "cust_plan": cust_plan,
            "warnings": warnings,
        }

    return _preview_cache["data"]


def _format_export_summary(pkg_path, sheet_count, view_count, layer_count, warnings):
    if layer_count > 0:
        summary = f"Exported {view_count} views + {layer_count} layer(s) ({sheet_count} UV sheets) to {pkg_path}"
    else:
        summary = f"Exported {view_count} views ({sheet_count} UV sheet(s)) to {pkg_path}"
    if warnings:
        summary += f" | {len(warnings)} warning(s) - check System Console"
        for w in warnings:
            print(f"[3XAMER WARNING] {w}")
    return summary


def _session_kwargs_from_context(context):
    props = context.scene.xamer_exporter_props
    return dict(
        context=context,
        aircraft_name=props.aircraft_name,
        output_path=props.output_path,
        resolution=int(props.resolution),
        aspect_mode=props.aspect_mode,
        forward_axis=props.forward_axis,
        margin_percent=props.margin_percent,
        shading_samples=props.shading_samples,
        wrap_uvs=props.wrap_uvs,
        use_gpu=props.use_gpu,
        sheet_grouping=props.sheet_grouping,
        include_shading_pass=props.include_shading_pass,
        auto_group_from_names=props.auto_group_from_names,
        has_customization=props.has_customization,
        customization_collection=props.customization_collection,
        respect_variant_visibility=props.respect_variant_visibility,
        use_webp_base=props.use_webp_base,
        data_map_format=props.data_map_format,
        skip_occluded_views=props.skip_occluded_views,
        include_thumbnails=props.include_thumbnails,
    )


class XAMER_Props(bpy.types.PropertyGroup):
    aircraft_name: StringProperty(
        name="Aircraft Name",
        description="Name stored in manifest.json and shown in 3XAMER Viewer",
        default="A319",
    )
    output_path: StringProperty(
        name="Output File",
        description="Where to save the exported package (.3xamer)",
        default="//3xamer_preview.3xamer",
        subtype="FILE_PATH",
    )
    sheet_grouping: EnumProperty(
        name="Group Sheets By",
        description="How to split UV sheet IDs for the web Config Editor",
        items=[
            ("MESH", "Mesh Object (Recommended)", "Each eligible mesh object gets its own UV sheet ID"),
            ("MATERIAL", "Material", "Each unique material gets its own UV sheet ID"),
        ],
        default="MESH",
    )
    auto_group_from_names: BoolProperty(
        name="Auto-Group from __Name",
        description="Automatically populate livery_groups from {mesh}__{group} object names (untagged stay unassigned)",
        default=True,
    )
    has_customization: BoolProperty(
        name="Has Customization",
        description="Export customization sub-collections as depth-composited layers",
        default=False,
    )
    customization_collection: PointerProperty(
        name="Root Collection",
        type=bpy.types.Collection,
        description="Collection containing categories (e.g. Wingroot, Nose, Engine). Leave empty to auto-detect 'Customization'",
    )
    respect_variant_visibility: BoolProperty(
        name="Skip Hidden Objects in Variants",
        description="Skip meshes whose own eye icon is OFF inside variants (collection eye icons are ignored so hidden variants export)",
        default=True,
    )
    resolution: EnumProperty(
        name="Resolution",
        items=[
            ("2048", "2K (2048 x 2048 budget)", "Fastest bake, crisp alignment checks"),
            ("4096", "4K (4096 x 4096 budget)", "Default sharpness and speed balance"),
            ("8192", "8K (8192 x 8192 budget)", "Ultra-sharp; uses heavy RAM, disk, and GPU VRAM"),
        ],
        default="2048",
    )
    aspect_mode: EnumProperty(
        name="Framing Ratio",
        description="How each view removes empty transparent space",
        items=[
            ("MATCH_AREA", "Keep Pixel Budget (Sharpest)", "Match total pixel count of the preset so side views get sharper detail in roughly the same render time"),
            ("FIT_MAX_DIM", "Fit Longest Side (Fastest/Smallest)", "Set the longest edge to the preset resolution and crop the short side for faster exports and smaller files"),
            ("SQUARE", "Square 1:1 (Legacy)", "Always render square textures with empty padding"),
        ],
        default="MATCH_AREA",
    )
    forward_axis: EnumProperty(
        name="Nose Points Toward",
        description="World axis the aircraft nose faces in Blender",
        items=[
            ("-Y", "-Y (Blender Front Default)", "Nose points along -Y"),
            ("+Y", "+Y", "Nose points along +Y"),
            ("+X", "+X", "Nose points along +X"),
            ("-X", "-X", "Nose points along -X"),
        ],
        default="-Y",
    )
    margin_percent: FloatProperty(
        name="Frame Margin (%)",
        default=6.0,
        min=1.0,
        max=40.0,
    )
    include_shading_pass: BoolProperty(
        name="Include Cel Shading Pass",
        description="Renders directional shadow pass (transparency-aware for window planes)",
        default=True,
    )
    shading_samples: IntProperty(
        name="Edge AA Samples",
        description="Samples for edges (4-8 is plenty for unlit emission)",
        default=8,
        min=1,
        max=64,
    )
    wrap_uvs: BoolProperty(
        name="Wrap Out-of-Range UVs",
        default=True,
    )
    use_gpu: BoolProperty(
        name="Use GPU if Configured",
        default=False,
    )
    use_webp_base: BoolProperty(
        name="WebP for Base Textures",
        description="Export base.webp as lossy WebP (q=88) to shrink package size",
        default=True,
    )
    data_map_format: EnumProperty(
        name="Data Map Format",
        description="Lossless format for uv_hi, uv_lo, depth, and shading maps",
        items=[
            ("PNG", "PNG (Safe Default)", "Adaptive lossless PNG via custom writer"),
            ("WEBP_LOSSLESS", "WebP Lossless (q=100)", "Smaller package via Blender native lossless WebP"),
        ],
        default="PNG",
    )
    skip_occluded_views: BoolProperty(
        name="Skip Empty/Occluded Layers",
        description="Omit customization layer views that are empty or fully hidden behind the opaque base aircraft",
        default=True,
    )
    include_thumbnails: BoolProperty(
        name="Include 640px Thumbnails",
        description="Export lightweight base thumb.webp previews for each of the 10 views",
        default=True,
    )


class XAMER_OT_cancel_export(bpy.types.Operator):
    bl_idname = "xamer.cancel_export"
    bl_label = "Cancel Export"
    bl_description = "Cancel the running 3XAMER export (press Esc to abort the active Cycles render immediately)"

    def execute(self, context):
        exporter.request_cancel()
        self.report({"INFO"}, "Cancelling export… (press Esc if a render pass is active)")
        _tag_view3d_redraw(context)
        return {"FINISHED"}


class XAMER_OT_export(bpy.types.Operator):
    bl_idname = "xamer.export_package"
    bl_label = "Export .3xamer"
    bl_description = "Exports base aircraft meshes (and optional customization layers) to a .3xamer package"

    _timer = None
    _session = None
    _last_label = ""
    _ticking = False

    def _finish_modal(self, context):
        if self._timer is not None:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None
        if self._session is not None:
            self._session.cleanup()
            self._session = None
        _tag_view3d_redraw(context)

    def execute(self, context):
        if exporter.is_export_running():
            self.report({"WARNING"}, "A 3XAMER export is already running.")
            return {"CANCELLED"}
        try:
            summary = _format_export_summary(
                *exporter.export_aircraft_package(**_session_kwargs_from_context(context))
            )
        except Exception as exc:
            traceback.print_exc()
            self.report({"ERROR"}, f"Export failed: {exc}")
            return {"CANCELLED"}
        self.report({"INFO"}, summary)
        return {"FINISHED"}

    def invoke(self, context, event):
        if bpy.app.background or context.window is None:
            return self.execute(context)
        if exporter.is_export_running():
            self.report({"WARNING"}, "A 3XAMER export is already running.")
            return {"CANCELLED"}

        session = exporter.ExportSession(use_async=True, **_session_kwargs_from_context(context))
        try:
            session.start()
        except Exception as exc:
            traceback.print_exc()
            self.report({"ERROR"}, f"Export failed: {exc}")
            return {"CANCELLED"}

        self._session = session
        self._last_label = ""
        self._ticking = False
        self._timer = context.window_manager.event_timer_add(0.1, window=context.window)
        context.window_manager.modal_handler_add(self)
        _tag_view3d_redraw(context)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        if event.type == "ESC" and event.value == "PRESS":
            if self._session is not None:
                self._session.request_cancel()
            return {"PASS_THROUGH"}

        if event.type != "TIMER" or self._ticking:
            return {"PASS_THROUGH"}

        if self._session is None:
            self._finish_modal(context)
            return {"CANCELLED"}

        self._ticking = True
        try:
            outcome = self._session.tick()
            if outcome == "FINISHED":
                summary = _format_export_summary(*self._session.summary_tuple())
                self._finish_modal(context)
                self.report({"INFO"}, summary)
                return {"FINISHED"}
            if outcome == "CANCELLED":
                self._finish_modal(context)
                self.report({"WARNING"}, "3XAMER export cancelled.")
                return {"CANCELLED"}

            label = self._session.status_label
            if label != self._last_label:
                self._last_label = label
                ws = getattr(context, "workspace", None)
                if ws is not None:
                    ws.status_text_set(
                        f"3XAMER ({self._session.step_idx}/{self._session.total_steps}): {label}"
                    )
                _tag_view3d_redraw(context)
        except Exception as exc:
            traceback.print_exc()
            self._finish_modal(context)
            self.report({"ERROR"}, f"Export failed: {exc}")
            return {"CANCELLED"}
        finally:
            self._ticking = False

        return {"PASS_THROUGH"}


class XAMER_PT_panel(bpy.types.Panel):
    bl_label = "3XAMER Exporter"
    bl_idname = "XAMER_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "3XAMER"

    def draw(self, context):
        layout = self.layout
        props = context.scene.xamer_exporter_props

        status = exporter.get_export_status()
        if status["running"]:
            box = layout.box()
            pct = int(round((status["step"] / max(1, status["total"])) * 100))
            box.label(text=f"Exporting… {pct}% ({status['step']}/{status['total']})", icon="RENDER_ANIMATION")
            box.label(text=status["label"])
            box.label(text="Avoid editing objects until finished.", icon="INFO")
            row = box.row()
            row.enabled = not status["cancelling"]
            row.operator(XAMER_OT_cancel_export.bl_idname, icon="CANCEL")
            return

        col = layout.column(align=True)
        col.prop(props, "aircraft_name")
        col.prop(props, "output_path")

        layout.separator()
        col = layout.column(align=True)
        col.prop(props, "sheet_grouping")
        col.prop(props, "auto_group_from_names")
        col.prop(props, "resolution")
        col.prop(props, "aspect_mode")
        if props.resolution == "8192":
            warn_box = layout.box()
            warn_box.label(text="8K needs several GB free RAM during bake", icon="ERROR")
            warn_box.label(text="Long edge caps at 8192 px for GPU limits.")
        col.prop(props, "forward_axis")
        col.prop(props, "margin_percent")
        col.prop(props, "include_shading_pass")
        col.prop(props, "shading_samples")
        col.prop(props, "wrap_uvs")
        col.prop(props, "use_gpu")

        # Optimization section
        layout.separator()
        opt_box = layout.box()
        opt_box.label(text="Packaging & Size", icon="PACKAGE")
        opt_box.prop(props, "use_webp_base")
        opt_box.prop(props, "data_map_format")
        opt_box.prop(props, "include_thumbnails")
        opt_box.prop(props, "skip_occluded_views")

        # Customization section
        resolved_cust = scene_scan.resolve_customization_collection(props.customization_collection)
        layout.separator()
        cust_box = layout.box()
        cust_box.prop(props, "has_customization", icon="OUTLINER_COLLECTION")
        if props.has_customization:
            cust_box.prop(props, "customization_collection")
            cust_box.prop(props, "respect_variant_visibility")
            if props.customization_collection is None and resolved_cust is not None:
                cust_box.label(text=f"Auto-detected: {resolved_cust.name}", icon="INFO")
            elif resolved_cust is None:
                cust_box.label(text="Select a Customization collection", icon="ERROR")

        # Live export preview summary
        info = _get_cached_preview_info(context, props, resolved_cust)
        sheets = info["sheets"]
        groups = info["groups"]
        warnings = info["warnings"]
        cust_plan = info["cust_plan"]

        box = layout.box()
        label_kind = "Mesh" if props.sheet_grouping == "MESH" else "Material"
        icon_kind = "MESH_DATA" if props.sheet_grouping == "MESH" else "MATERIAL"
        box.label(text=f"Base Meshes: {info['base_count']}", icon="HIDE_OFF")
        box.label(text=f"UV Sheets ({label_kind}): {len(sheets)}", icon="UV")

        if props.auto_group_from_names:
            box.label(
                text=f"Auto Groups: {len(groups)} | Unassigned: {info['unassigned_count']}",
                icon="GROUP",
            )
            for g in groups[:6]:
                box.label(text=f"  {g['label']} ({len(g['sheet_ids'])})", icon="OUTLINER_DATA_MESH")
            if len(groups) > 6:
                box.label(text=f"  ...and {len(groups) - 6} more group(s)")
        else:
            for sheet in sheets[:6]:
                box.label(text=f"  #{sheet['sheet_id']} {sheet['name']}", icon=icon_kind)
            if len(sheets) > 6:
                box.label(text=f"  ...and {len(sheets) - 6} more")

        if props.has_customization and cust_plan is not None and cust_plan["found"]:
            box.separator()
            box.label(
                text=f"Customization: {len(cust_plan['categories'])} cat | {len(cust_plan['layers'])} layers",
                icon="OUTLINER",
            )
            for cat in cust_plan["categories"]:
                opt_labels = []
                for opt in cat.get("options", []):
                    if opt.get("options"):
                        sub = "/".join(o["label"] for o in opt["options"])
                        shared_tag = "+Shared" if opt.get("shared_layer_ids") else ""
                        opt_labels.append(f"{opt['label']}[{sub}{shared_tag}]")
                    elif opt.get("empty"):
                        opt_labels.append(f"{opt['label']}(empty)")
                    else:
                        opt_labels.append(opt["label"])
                box.label(text=f"  {cat['label']}: {', '.join(opt_labels)}")

        if warnings:
            box.label(text=f"{len(warnings)} warning(s) (see console)", icon="ERROR")

        layout.separator()
        row = layout.row()
        row.scale_y = 1.5
        row.operator(XAMER_OT_export.bl_idname, icon="EXPORT")


classes = (
    XAMER_Props,
    XAMER_OT_export,
    XAMER_OT_cancel_export,
    XAMER_PT_panel,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.xamer_exporter_props = PointerProperty(type=XAMER_Props)


def unregister():
    exporter.abort_active_export()
    _preview_cache["key"] = None
    _preview_cache["data"] = None
    if hasattr(bpy.types.Scene, "xamer_exporter_props"):
        del bpy.types.Scene.xamer_exporter_props
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()