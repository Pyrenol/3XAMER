import bpy

_RENDERABLE_TYPES = {"MESH", "CURVE", "SURFACE", "META", "FONT", "LIGHT"}


class RenderStateBackup:
    """Context manager saving/restoring render settings, visibility, materials, and temp datablocks."""

    def __init__(
        self,
        scene,
        view_layer,
        all_meshes,
        unlock_collections: bool = False,
        suppress_render_window: bool = False,
    ):
        self.scene = scene
        self.view_layer = view_layer
        self.unlock_collections = unlock_collections
        self.suppress_render_window = suppress_render_window
        prefs = getattr(bpy.context, "preferences", None)
        prefs_view = getattr(prefs, "view", None) if prefs is not None else None
        self.orig_render_display_type = (
            getattr(prefs_view, "render_display_type", None) if prefs_view is not None else None
        )

        self.orig_cam = scene.camera
        self.orig_world = scene.world
        self.orig_override = view_layer.material_override

        self.orig_engine = scene.render.engine
        self.orig_res_x = scene.render.resolution_x
        self.orig_res_y = scene.render.resolution_y
        self.orig_res_pct = scene.render.resolution_percentage
        self.orig_film_transp = scene.render.film_transparent
        self.orig_use_comp = scene.render.use_compositing
        self.orig_use_seq = scene.render.use_sequencer
        self.orig_dither = scene.render.dither_intensity
        self.orig_filepath = scene.render.filepath
        self.orig_use_ext = scene.render.use_file_extension

        img_s = scene.render.image_settings
        self.orig_media_type = getattr(img_s, "media_type", None)
        self.orig_image_attrs = {
            "file_format": img_s.file_format,
            "color_mode": img_s.color_mode,
            "color_depth": img_s.color_depth,
            "exr_codec": img_s.exr_codec,
            "compression": img_s.compression,
            "quality": img_s.quality,
        }

        self.orig_view_transform = scene.view_settings.view_transform
        self.orig_look = scene.view_settings.look
        self.orig_exposure = scene.view_settings.exposure
        self.orig_gamma = scene.view_settings.gamma

        cyc = scene.cycles
        self.orig_cycles_device = cyc.device
        self.orig_cycles_samples = cyc.samples
        self.orig_cycles_denoise = cyc.use_denoising
        self.orig_adaptive = cyc.use_adaptive_sampling
        self.orig_cycles_filter_type = cyc.pixel_filter_type
        self.orig_cycles_filter_width = cyc.filter_width
        self.orig_cycles_bounces = cyc.max_bounces
        self.orig_transp_bounces = cyc.transparent_max_bounces

        self.orig_hide_render = {obj: obj.hide_render for obj in scene.objects}
        self.orig_visible_camera = {
            obj: obj.visible_camera for obj in scene.objects if hasattr(obj, "visible_camera")
        }
        self.orig_coll_hide_render = (
            {col: col.hide_render for col in bpy.data.collections}
            if unlock_collections
            else {}
        )

        self.orig_data_mats = {obj.data: list(obj.data.materials) for obj in all_meshes}
        self.orig_all_obj_slots = [
            (obj, i, slot.link, slot.material)
            for obj in all_meshes
            for i, slot in enumerate(obj.material_slots)
        ]

        self.temp_objects = []
        self._temp_obj_set = set()
        self.temp_datas = []
        self.temp_mats = []
        self.temp_world = None

    def __enter__(self):
        # Ensure no parent collection's camera icon blocks rendering of hidden variant collections
        if self.unlock_collections:
            for col in bpy.data.collections:
                if col.hide_render:
                    col.hide_render = False
        if self.suppress_render_window and self.orig_render_display_type is not None:
            try:
                bpy.context.preferences.view.render_display_type = "NONE"
            except (AttributeError, TypeError, ValueError):
                pass
        return self

    def track_object(self, obj):
        self.temp_objects.append(obj)
        self._temp_obj_set.add(obj)
        return obj

    def track_data(self, data):
        self.temp_datas.append(data)
        return data

    def track_mat(self, mat):
        self.temp_mats.append(mat)
        return mat

    def set_world(self, world):
        self.temp_world = world
        self.scene.world = world
        return world

    def restore_materials(self):
        for obj, idx, orig_link, orig_m in self.orig_all_obj_slots:
            if idx < len(obj.material_slots):
                slot = obj.material_slots[idx]
                if slot.link != orig_link:
                    slot.link = orig_link
                if orig_link == "OBJECT" and slot.material != orig_m:
                    slot.material = orig_m
        for mesh_data, mats_list in self.orig_data_mats.items():
            for i, m in enumerate(mats_list):
                if i < len(mesh_data.materials):
                    if mesh_data.materials[i] != m:
                        mesh_data.materials[i] = m
                else:
                    mesh_data.materials.append(m)
            while len(mesh_data.materials) > len(mats_list):
                mesh_data.materials.pop()

    def set_visibility(self, visible_set, shadow_only_set=None):
        shadow_only = shadow_only_set or set()
        combined = visible_set | shadow_only
        for obj in self.scene.objects:
            if obj in self._temp_obj_set:
                continue
            if obj.type in _RENDERABLE_TYPES:
                should_hide = obj not in combined
                if obj.hide_render != should_hide:
                    obj.hide_render = should_hide
                if hasattr(obj, "visible_camera"):
                    should_cam = obj in visible_set
                    if obj.visible_camera != should_cam:
                        obj.visible_camera = should_cam

    def __exit__(self, exc_type, exc_val, exc_tb):
        scene = self.scene
        self.restore_materials()
        self.view_layer.material_override = self.orig_override
        scene.camera = self.orig_cam
        scene.world = self.orig_world

        for obj in self.temp_objects:
            bpy.data.objects.remove(obj, do_unlink=True)
        for data in self.temp_datas:
            if isinstance(data, bpy.types.Camera):
                bpy.data.cameras.remove(data)
            elif isinstance(data, bpy.types.Light):
                bpy.data.lights.remove(data)
        for mat in self.temp_mats:
            bpy.data.materials.remove(mat)
        if self.temp_world is not None:
            bpy.data.worlds.remove(self.temp_world)

        for obj, was_hidden in self.orig_hide_render.items():
            try:
                if obj.hide_render != was_hidden:
                    obj.hide_render = was_hidden
            except ReferenceError:
                pass
        for obj, was_visible in self.orig_visible_camera.items():
            try:
                if obj.visible_camera != was_visible:
                    obj.visible_camera = was_visible
            except ReferenceError:
                pass
        for col, was_hidden in self.orig_coll_hide_render.items():
            try:
                if col.hide_render != was_hidden:
                    col.hide_render = was_hidden
            except ReferenceError:
                pass

        scene.render.engine = self.orig_engine
        scene.render.resolution_x = self.orig_res_x
        scene.render.resolution_y = self.orig_res_y
        scene.render.resolution_percentage = self.orig_res_pct
        scene.render.film_transparent = self.orig_film_transp
        scene.render.use_compositing = self.orig_use_comp
        scene.render.use_sequencer = self.orig_use_seq
        scene.render.dither_intensity = self.orig_dither
        scene.render.filepath = self.orig_filepath
        scene.render.use_file_extension = self.orig_use_ext

        img_s = scene.render.image_settings
        if self.orig_media_type is not None:
            try:
                img_s.media_type = self.orig_media_type
            except (TypeError, ValueError):
                pass
        for attr, val in self.orig_image_attrs.items():
            try:
                setattr(img_s, attr, val)
            except (TypeError, ValueError):
                pass

        scene.view_settings.view_transform = self.orig_view_transform
        scene.view_settings.look = self.orig_look
        scene.view_settings.exposure = self.orig_exposure
        scene.view_settings.gamma = self.orig_gamma

        cyc = scene.cycles
        cyc.device = self.orig_cycles_device
        cyc.samples = self.orig_cycles_samples
        cyc.use_denoising = self.orig_cycles_denoise
        cyc.use_adaptive_sampling = self.orig_adaptive
        cyc.pixel_filter_type = self.orig_cycles_filter_type
        cyc.filter_width = self.orig_cycles_filter_width
        cyc.max_bounces = self.orig_cycles_bounces
        cyc.transparent_max_bounces = self.orig_transp_bounces

        if self.suppress_render_window and self.orig_render_display_type is not None:
            try:
                bpy.context.preferences.view.render_display_type = self.orig_render_display_type
            except (AttributeError, TypeError, ValueError):
                pass

        return False