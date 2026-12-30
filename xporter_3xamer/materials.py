import bpy

from .common import ensure_nodes

_BSDF_TYPES = {
    "BSDF_PRINCIPLED",
    "BSDF_DIFFUSE",
    "BSDF_GLOSSY",
    "BSDF_GLASS",
    "BSDF_REFRACTION",
    "BSDF_TOON",
    "BSDF_TRANSLUCENT",
    "SUBSURFACE_SCATTERING",
}


def _find_active_output(nt):
    for n in nt.nodes:
        if n.type == "OUTPUT_MATERIAL" and n.is_active_output:
            return n
    for n in nt.nodes:
        if n.type == "OUTPUT_MATERIAL":
            return n
    return None


def _wrap_with_alpha(nt, alpha_sock, shader_sock):
    if alpha_sock is None or (not alpha_sock.is_linked and alpha_sock.default_value >= 0.999):
        return shader_sock
    transp = nt.nodes.new("ShaderNodeBsdfTransparent")
    mix = nt.nodes.new("ShaderNodeMixShader")
    if alpha_sock.is_linked:
        nt.links.new(alpha_sock.links[0].from_socket, mix.inputs["Fac"])
    else:
        mix.inputs["Fac"].default_value = float(alpha_sock.default_value)
    nt.links.new(transp.outputs["BSDF"], mix.inputs[1])
    nt.links.new(shader_sock, mix.inputs[2])
    return mix.outputs["Shader"]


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

    if node.type in {"MIX_SHADER", "ADD_SHADER"}:
        indices = (1, 2) if node.type == "MIX_SHADER" else (0, 1)
        for idx in indices:
            inp = node.inputs[idx]
            if inp.is_linked:
                nt.links.new(
                    _replace_opaque_with_shader(nt, inp.links[0].from_socket, target_sock, cache),
                    inp,
                )
        cache[from_socket] = from_socket
        return from_socket

    alpha_sock = node.inputs.get("Alpha") if node.type == "BSDF_PRINCIPLED" else None
    out_sock = _wrap_with_alpha(nt, alpha_sock, target_sock)
    cache[from_socket] = out_sock
    return out_sock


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

    if node.type in _BSDF_TYPES:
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

        alpha_sock = node.inputs.get("Alpha") if node.type == "BSDF_PRINCIPLED" else None
        out_sock = _wrap_with_alpha(nt, alpha_sock, emit.outputs["Emission"])
        cache[from_socket] = out_sock
        return out_sock

    if node.type in {"MIX_SHADER", "ADD_SHADER"}:
        indices = (1, 2) if node.type == "MIX_SHADER" else (0, 1)
        for idx in indices:
            inp = node.inputs[idx]
            if inp.is_linked:
                nt.links.new(
                    _convert_shader_socket_to_unlit(nt, inp.links[0].from_socket, cache),
                    inp,
                )
        cache[from_socket] = from_socket
        return from_socket

    cache[from_socket] = from_socket
    return from_socket


def _wrap_material_surface(orig_mat, temp_name: str, build_target_socket):
    """Clone orig_mat and swap opaque surfaces for build_target_socket(nt), preserving alpha."""
    if orig_mat is not None and getattr(orig_mat, "use_nodes", True) and orig_mat.node_tree is not None:
        temp_mat = orig_mat.copy()
        temp_mat.name = temp_name
        nt = temp_mat.node_tree
        out_node = _find_active_output(nt)
        if out_node is not None and out_node.inputs["Surface"].is_linked:
            target_sock = build_target_socket(nt)
            orig_src = out_node.inputs["Surface"].links[0].from_socket
            new_src = _replace_opaque_with_shader(nt, orig_src, target_sock, {})
            if new_src != orig_src:
                nt.links.new(new_src, out_node.inputs["Surface"])
            return temp_mat
        bpy.data.materials.remove(temp_mat)

    mat = bpy.data.materials.new(name=temp_name)
    ensure_nodes(mat)
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(build_target_socket(nt), out.inputs["Surface"])
    return mat


def make_uv_material(sheet_id: int, wrap_uvs: bool, orig_mat=None):
    """Build a UV-lookup material. If orig_mat has transparency, rays pass straight through."""
    name = f"_3XAMERTemp_UV_{sheet_id}_{orig_mat.name}" if orig_mat is not None else f"_3XAMERTemp_UV_{sheet_id}"
    return _wrap_material_surface(
        orig_mat,
        name,
        lambda nt: _make_uv_emit_nodes(nt, sheet_id, wrap_uvs),
    )


def make_depth_material(orig_mat=None):
    """Build a linear View-Z-Depth emission material preserving transparency/alpha cutouts."""

    def build_emit(nt):
        cam = nt.nodes.new("ShaderNodeCameraData")
        emit = nt.nodes.new("ShaderNodeEmission")
        emit.inputs["Strength"].default_value = 1.0
        nt.links.new(cam.outputs["View Z Depth"], emit.inputs["Color"])
        return emit.outputs["Emission"]

    name = f"_3XAMERTemp_Depth_{orig_mat.name}" if orig_mat is not None else "_3XAMERTemp_Depth"
    return _wrap_material_surface(orig_mat, name, build_emit)


def make_cel_white_material(orig_mat=None):
    """White diffuse shader that preserves Transparent BSDF and Alpha cutouts for Pass 3."""

    def build_diffuse(nt):
        diff = nt.nodes.new("ShaderNodeBsdfDiffuse")
        diff.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
        diff.inputs["Roughness"].default_value = 0.0
        return diff.outputs["BSDF"]

    name = f"_3XAMERTemp_CelWhite_{orig_mat.name}" if orig_mat is not None else "_3XAMERTemp_CelWhite"
    return _wrap_material_surface(orig_mat, name, build_diffuse)


def make_unlit_base_material(orig_mat):
    """Clone a material and turn its surface shader into unlit Base Color emission."""
    if orig_mat is None:
        m = bpy.data.materials.new(name="_3XAMERTemp_Base_Empty")
        ensure_nodes(m)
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
        ensure_nodes(m)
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