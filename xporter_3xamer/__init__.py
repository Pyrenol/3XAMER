bl_info = {
    "name": "3XAMER Exporter",
    "author": "Saltaire",
    "version": (1, 5, 0),
    "blender": (3, 6, 0),
    "location": "View3D > Sidebar (N) > 3XAMER",
    "description": "One-click export of all currently visible meshes to 10 ST-map + unlit base views",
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
    from . import png_writer
    importlib.reload(png_writer)
    importlib.reload(exporter)
else:
    from . import exporter

_sheet_cache = {"key": None, "sheets": [], "warnings": []}


def _get_cached_sheet_info(context, group_by: str):
    visible = exporter.get_visible_meshes(context)
    key = (
        context.view_layer.name,
        group_by,
        tuple(
            (
                o.name,
                len(o.data.polygons),
                tuple(s.material.name if s.material else "" for s in o.material_slots),
            )
            for o in visible
        ),
    )
    if _sheet_cache["key"] != key:
        sheets, warnings = exporter.detect_uv_sheets(context, group_by=group_by, meshes=visible)
        _sheet_cache["key"] = key
        _sheet_cache["sheets"] = sheets
        _sheet_cache["warnings"] = warnings
    return _sheet_cache["sheets"], _sheet_cache["warnings"], len(visible)


class XAMER_Props(bpy.types.PropertyGroup):
    aircraft_name: StringProperty(
        name="Aircraft Name",
        description="Name stored in manifest.json and shown in 3XAMER Viewer",
        default="A319",
    )
    output_zip: StringProperty(
        name="Output ZIP",
        description="Where to save the exported preview package (.zip)",
        default="//3xamer_preview.zip",
        subtype="FILE_PATH",
    )
    sheet_grouping: EnumProperty(
        name="Group Sheets By",
        description="How to split UV sheet IDs for the web Config Editor",
        items=[
            ("MESH", "Mesh Object (Recommended)", "Each visible mesh object gets its own UV sheet ID"),
            ("MATERIAL", "Material", "Each unique material gets its own UV sheet ID"),
        ],
        default="MESH",
    )
    resolution: EnumProperty(
        name="Resolution",
        items=[
            ("2048", "2K (2048 x 2048)", "Fastest bake, crisp alignment checks"),
            ("4096", "4K (4096 x 4096)", "Default sharpness and speed balance"),
            ("8192", "8K (8192 x 8192)", "Ultra-sharp; uses heavy RAM, disk, and GPU VRAM"),
        ],
        default="4096",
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
        default=8.0,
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


class XAMER_OT_export(bpy.types.Operator):
    bl_idname = "xamer.export_package"
    bl_label = "Export 3XAMER ZIP"
    bl_description = "Exports all mesh objects currently visible in the viewport (eye icon ON)"

    def execute(self, context):
        props = context.scene.xamer_exporter_props
        try:
            zip_path, sheet_count, view_count, warnings = exporter.export_aircraft_package(
                context=context,
                aircraft_name=props.aircraft_name,
                output_zip=props.output_zip,
                resolution=int(props.resolution),
                forward_axis=props.forward_axis,
                margin_percent=props.margin_percent,
                shading_samples=props.shading_samples,
                wrap_uvs=props.wrap_uvs,
                use_gpu=props.use_gpu,
                sheet_grouping=props.sheet_grouping,
                include_shading_pass=props.include_shading_pass,
            )
        except Exception as exc:
            traceback.print_exc()
            self.report({"ERROR"}, f"Export failed: {exc}")
            return {"CANCELLED"}

        summary = f"Exported {view_count} views ({sheet_count} UV sheet(s)) to {zip_path}"
        if warnings:
            summary += f" | {len(warnings)} warning(s) - check System Console"
            for w in warnings:
                print(f"[3XAMER WARNING] {w}")
        self.report({"INFO"}, summary)
        return {"FINISHED"}


class XAMER_PT_panel(bpy.types.Panel):
    bl_label = "3XAMER Exporter"
    bl_idname = "XAMER_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "3XAMER"

    def draw(self, context):
        layout = self.layout
        props = context.scene.xamer_exporter_props

        col = layout.column(align=True)
        col.prop(props, "aircraft_name")
        col.prop(props, "output_zip")

        layout.separator()
        col = layout.column(align=True)
        col.prop(props, "sheet_grouping")
        col.prop(props, "resolution")
        if props.resolution == "8192":
            warn_box = layout.box()
            warn_box.label(text="8K needs several GB free RAM during bake", icon="ERROR")
            warn_box.label(text="and a GPU with 8192+ max texture size.")
        col.prop(props, "forward_axis")
        col.prop(props, "margin_percent")
        col.prop(props, "include_shading_pass")
        col.prop(props, "shading_samples")
        col.prop(props, "wrap_uvs")
        col.prop(props, "use_gpu")

        box = layout.box()
        sheets, warnings, visible_count = _get_cached_sheet_info(context, props.sheet_grouping)
        label_kind = "Mesh" if props.sheet_grouping == "MESH" else "Material"
        icon_kind = "MESH_DATA" if props.sheet_grouping == "MESH" else "MATERIAL"
        box.label(text=f"Visible Meshes: {visible_count}", icon="HIDE_OFF")
        box.label(text=f"UV Sheets ({label_kind}): {len(sheets)}", icon="UV")
        for sheet in sheets[:8]:
            box.label(
                text=f"  #{sheet['sheet_id']} {sheet['name']}",
                icon=icon_kind,
            )
        if len(sheets) > 8:
            box.label(text=f"  ...and {len(sheets) - 8} more")
        if warnings:
            box.label(text=f"{len(warnings)} warning(s) (see console)", icon="ERROR")

        layout.separator()
        row = layout.row()
        row.scale_y = 1.5
        row.operator(XAMER_OT_export.bl_idname, icon="EXPORT")


classes = (
    XAMER_Props,
    XAMER_OT_export,
    XAMER_PT_panel,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.xamer_exporter_props = PointerProperty(type=XAMER_Props)


def unregister():
    _sheet_cache["key"] = None
    _sheet_cache["sheets"] = []
    _sheet_cache["warnings"] = []
    if hasattr(bpy.types.Scene, "xamer_exporter_props"):
        del bpy.types.Scene.xamer_exporter_props
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()