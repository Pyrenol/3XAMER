import { perfMark } from "./perf";
import { BaseFallback, LiveryBlend, RenderMode, RenderSource, ShadingModel } from "./types";

const VERT_SRC = `#version 300 es
in vec2 a_pos;
out vec2 v_uv;
void main() {
  v_uv = vec2(a_pos.x * 0.5 + 0.5, 0.5 - a_pos.y * 0.5);
  gl_Position = vec4(a_pos, 0.0, 1.0);
}
`;

const LIGHT_FN = `
float computeLight(float shR, int mode, int legacyShading) {
  if (mode == 2) return 1.0; // flat
  if (legacyShading == 1) {
    if (mode == 0) {
      float band = smoothstep(0.54, 0.62, shR);
      return mix(0.66, 1.0, band);
    }
    return clamp(shR * 1.08 + 0.05, 0.08, 1.0);
  }
  if (mode == 0) {
    float band = smoothstep(0.08, 0.12, shR);
    return mix(0.68, 1.0, band);
  }
  return clamp(shR * 0.45 + 0.60, 0.55, 1.0);
}
`;

const DEPTH_FN = `
float computeDepth(sampler2D depthTex, vec2 uv) {
  vec4 d = texture(depthTex, uv);
  if (d.a < 0.5) return 0.999999;
  float d24 = floor(d.r * 255.0 + 0.5) * 65536.0
            + floor(d.g * 255.0 + 0.5) * 256.0
            + floor(d.b * 255.0 + 0.5);
  return clamp(d24 / 16777215.0, 0.0, 0.99999);
}
`;

const BASE_FRAG_SRC = `#version 300 es
precision highp float;
in vec2 v_uv;
out vec4 fragColor;

uniform sampler2D u_uvHi;
uniform sampler2D u_uvLo;
uniform sampler2D u_shading;
uniform sampler2D u_base;
uniform sampler2D u_highlightMask; // 256x1 NEAREST: highlightMask OR paintedMask
#ifdef USE_DEPTH
uniform sampler2D u_depth;
#endif
uniform int u_mode; // 0 = cel, 1 = smooth, 2 = flat, 3 = sheets, 4 = uv
uniform int u_useBase;
uniform int u_legacyShading;
uniform int u_highlightActive;
uniform int u_alphaPass; // 0 = all, 1 = opaque core, 2 = AA edges
uniform int u_skipPainted;

const vec3 CLAY_RGB = vec3(0.84);
const vec3 HIGHLIGHT_RGB = vec3(0.43, 0.78, 1.0);

${LIGHT_FN}
#ifdef USE_DEPTH
${DEPTH_FN}
#endif

vec3 hsv2rgb(vec3 c) {
  vec4 K = vec4(1.0, 2.0/3.0, 1.0/3.0, 3.0);
  vec3 p = abs(fract(c.xxx + K.xyz) * 6.0 - K.www);
  return c.z * mix(K.xxx, clamp(p - K.xxx, 0.0, 1.0), c.y);
}

void main() {
  vec4 sh = texture(u_shading, v_uv);
  if (sh.a < 0.005) discard;
  if (u_alphaPass == 1 && sh.a < 0.98) discard;
  if (u_alphaPass == 2 && sh.a >= 0.98) discard;

  vec4 hi = texture(u_uvHi, v_uv);
  float sheetId = floor(hi.b * 255.0 + 0.5);

  if (u_skipPainted == 1) {
    float painted = texelFetch(u_highlightMask, ivec2(clamp(int(sheetId), 0, 255), 0), 0).r;
    if (painted > 0.5) discard;
  }

  vec4 lo = texture(u_uvLo, v_uv);
  float u16 = floor(hi.r * 255.0 + 0.5) * 256.0 + floor(lo.r * 255.0 + 0.5);
  float v16 = floor(hi.g * 255.0 + 0.5) * 256.0 + floor(lo.g * 255.0 + 0.5);
  vec2 st = vec2(u16 / 65535.0, v16 / 65535.0);

  vec3 color;
  if (u_mode == 3) {
    color = sheetId > 0.5 ? hsv2rgb(vec3(fract(sheetId * 0.6180339), 0.72, 0.92)) : vec3(0.35);
    color *= computeLight(sh.r, 0, u_legacyShading);
  } else if (u_mode == 4) {
    color = sheetId > 0.5 ? vec3(st.x, st.y, 0.2) : vec3(0.35);
  } else {
    vec3 underRgb = u_useBase == 1 ? texture(u_base, v_uv).rgb : CLAY_RGB;
    float lightFactor = (u_useBase == 1 && u_mode == 0) ? 1.0 : computeLight(sh.r, u_mode, u_legacyShading);
    color = underRgb * lightFactor;
  }

  if (u_highlightActive == 1) {
    float mask = texelFetch(u_highlightMask, ivec2(clamp(int(sheetId), 0, 255), 0), 0).r;
    float celLight = computeLight(sh.r, 0, u_legacyShading);
    if (mask > 0.5) {
      color = mix(HIGHLIGHT_RGB, vec3(1.0), 0.15) * mix(0.75, 1.0, celLight);
    } else {
      float lum = dot(color, vec3(0.299, 0.587, 0.114));
      color = vec3(lum * 0.38);
    }
  }

#ifdef USE_DEPTH
  gl_FragDepth = computeDepth(u_depth, v_uv);
#endif
  fragColor = vec4(color * sh.a, sh.a);
}
`;

const SHEET_FRAG_SRC = `#version 300 es
precision highp float;
in vec2 v_uv;
out vec4 fragColor;

uniform sampler2D u_uvHi;
uniform sampler2D u_uvLo;
uniform sampler2D u_shading;
uniform sampler2D u_base;
uniform sampler2D u_livery;
uniform sampler2D u_sheetMask; // 256x1 NEAREST mask: r > 0.5 means apply this livery texture
#ifdef USE_DEPTH
uniform sampler2D u_depth;
#endif
uniform int u_mode; // 0 = cel, 1 = smooth, 2 = flat
uniform int u_useBase;
uniform int u_multiplyBase;
uniform int u_legacyShading;
uniform int u_alphaPass; // 0 = all, 1 = opaque core, 2 = AA edges

const vec3 CLAY_RGB = vec3(0.84);

${LIGHT_FN}
#ifdef USE_DEPTH
${DEPTH_FN}
#endif

void main() {
  vec4 sh = texture(u_shading, v_uv);
  if (sh.a < 0.005) discard;
  if (u_alphaPass == 1 && sh.a < 0.98) discard;
  if (u_alphaPass == 2 && sh.a >= 0.98) discard;

  vec4 hi = texture(u_uvHi, v_uv);
  float sheetId = floor(hi.b * 255.0 + 0.5);
  if (sheetId < 0.5) discard;
  float mask = texelFetch(u_sheetMask, ivec2(clamp(int(sheetId), 0, 255), 0), 0).r;
  if (mask < 0.5) discard;

  vec4 lo = texture(u_uvLo, v_uv);
  float u16 = floor(hi.r * 255.0 + 0.5) * 256.0 + floor(lo.r * 255.0 + 0.5);
  float v16 = floor(hi.g * 255.0 + 0.5) * 256.0 + floor(lo.g * 255.0 + 0.5);
  vec2 st = vec2(u16 / 65535.0, v16 / 65535.0);

  vec4 liv = texture(u_livery, vec2(st.x, 1.0 - st.y));
  vec3 underRgb = u_useBase == 1 ? texture(u_base, v_uv).rgb : CLAY_RGB;

  vec3 paintedRgb;
  if (u_useBase == 1 && u_multiplyBase == 1) {
    paintedRgb = liv.rgb * underRgb;
  } else if (u_useBase == 1 && u_mode == 0) {
    float baseLum = clamp(dot(underRgb, vec3(0.299, 0.587, 0.114)), 0.0, 1.0);
    paintedRgb = liv.rgb * baseLum;
  } else {
    paintedRgb = liv.rgb;
  }

  vec3 baseRgb = mix(underRgb, paintedRgb, liv.a);
  float lightFactor = (u_useBase == 1 && u_mode == 0) ? 1.0 : computeLight(sh.r, u_mode, u_legacyShading);

#ifdef USE_DEPTH
  gl_FragDepth = computeDepth(u_depth, v_uv);
#endif
  fragColor = vec4((baseRgb * lightFactor) * sh.a, sh.a);
}
`;

const MAX_THUMB_CACHE_ENTRIES = 64;
const MAX_FULL_RES_CACHE_BYTES = 1024 * 1024 * 1024; // 1 GB cap for >1024px entries
const THUMB_CACHE_THRESHOLD = 1024;
const LAYER_LOAD_CONCURRENCY = 2;

type DecodableSource = HTMLImageElement | ImageBitmap;

interface Dims {
  width: number;
  height: number;
}

interface DecodedImage {
  img: DecodableSource;
  width: number;
  height: number;
  revoke: () => void;
}

interface CachedViewTextures {
  hiTex: WebGLTexture;
  loTex: WebGLTexture;
  shTex: WebGLTexture;
  baseTex: WebGLTexture | null;
  depthTex: WebGLTexture | null;
  bytes: number;
}

interface BaseUniforms {
  uvHi: WebGLUniformLocation | null;
  uvLo: WebGLUniformLocation | null;
  shading: WebGLUniformLocation | null;
  base: WebGLUniformLocation | null;
  highlightMask: WebGLUniformLocation | null;
  depth: WebGLUniformLocation | null;
  mode: WebGLUniformLocation | null;
  useBase: WebGLUniformLocation | null;
  legacyShading: WebGLUniformLocation | null;
  highlightActive: WebGLUniformLocation | null;
  alphaPass: WebGLUniformLocation | null;
  skipPainted: WebGLUniformLocation | null;
}

interface SheetUniforms {
  uvHi: WebGLUniformLocation | null;
  uvLo: WebGLUniformLocation | null;
  shading: WebGLUniformLocation | null;
  base: WebGLUniformLocation | null;
  livery: WebGLUniformLocation | null;
  sheetMask: WebGLUniformLocation | null;
  depth: WebGLUniformLocation | null;
  mode: WebGLUniformLocation | null;
  useBase: WebGLUniformLocation | null;
  multiplyBase: WebGLUniformLocation | null;
  legacyShading: WebGLUniformLocation | null;
  alphaPass: WebGLUniformLocation | null;
}

interface ProgramEntry<U> {
  prog: WebGLProgram;
  uniforms: U;
}

interface SourcePlan {
  source: RenderSource;
  wantBase: boolean;
}

function withDepthDefine(src: string, useDepth: boolean): string {
  if (!useDepth) return src;
  return src.replace("#version 300 es\n", "#version 300 es\n#define USE_DEPTH 1\n");
}

async function decodeBlobAsImage(
  blob: Blob,
  targetMaxDim?: number,
  nearest = false,
  hintDims?: Dims
): Promise<DecodedImage> {
  if (typeof createImageBitmap === "function") {
    const baseOpts: ImageBitmapOptions = {
      imageOrientation: "none",
      premultiplyAlpha: "none",
      colorSpaceConversion: "none",
    };

    // Use decoder-side downscaling only for linear textures so UV/sheet/depth bytes stay exact.
    if (
      !nearest &&
      targetMaxDim &&
      hintDims &&
      Math.max(hintDims.width, hintDims.height) > targetMaxDim
    ) {
      const scale = targetMaxDim / Math.max(hintDims.width, hintDims.height);
      const rw = Math.max(1, Math.round(hintDims.width * scale));
      const rh = Math.max(1, Math.round(hintDims.height * scale));
      try {
        const bmp = await createImageBitmap(blob, {
          ...baseOpts,
          resizeWidth: rw,
          resizeHeight: rh,
          resizeQuality: "high",
        });
        return { img: bmp, width: bmp.width, height: bmp.height, revoke: () => bmp.close() };
      } catch {
        // Fall back to unresized decode + canvas downscale if browser rejects resize options.
      }
    }

    const bmp = await createImageBitmap(blob, baseOpts);
    return { img: bmp, width: bmp.width, height: bmp.height, revoke: () => bmp.close() };
  }

  const url = URL.createObjectURL(blob);
  const img = new Image();
  img.src = url;
  try {
    await img.decode();
    return {
      img,
      width: img.naturalWidth,
      height: img.naturalHeight,
      revoke: () => URL.revokeObjectURL(url),
    };
  } catch (err) {
    URL.revokeObjectURL(url);
    throw err;
  }
}

function compileShader(gl: WebGL2RenderingContext, type: number, src: string): WebGLShader {
  const shader = gl.createShader(type);
  if (!shader) throw new Error("Failed to allocate WebGL shader.");
  gl.shaderSource(shader, src);
  gl.compileShader(shader);
  if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
    const info = gl.getShaderInfoLog(shader);
    gl.deleteShader(shader);
    throw new Error(`Shader compile error: ${info}`);
  }
  return shader;
}

function linkProgram(gl: WebGL2RenderingContext, fragSrc: string): WebGLProgram {
  const vs = compileShader(gl, gl.VERTEX_SHADER, VERT_SRC);
  const fs = compileShader(gl, gl.FRAGMENT_SHADER, fragSrc);
  const prog = gl.createProgram();
  if (!prog) throw new Error("Failed to allocate WebGL program.");
  gl.attachShader(prog, vs);
  gl.attachShader(prog, fs);
  gl.bindAttribLocation(prog, 0, "a_pos");
  gl.linkProgram(prog);
  gl.deleteShader(vs);
  gl.deleteShader(fs);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
    const info = gl.getProgramInfoLog(prog);
    gl.deleteProgram(prog);
    throw new Error(`Program link error: ${info}`);
  }
  return prog;
}

function modeToInt(mode: RenderMode): number {
  switch (mode) {
    case "cel":
      return 0;
    case "smooth":
      return 1;
    case "flat":
      return 2;
    case "sheets":
      return 3;
    case "uv":
      return 4;
  }
}

export class LiveryCompositor {
  private canvas: HTMLCanvasElement;
  private gl: WebGL2RenderingContext;
  private renderQueue: Promise<unknown> = Promise.resolve();
  private onContextLost?: () => void;

  private baseNoDepth: ProgramEntry<BaseUniforms>;
  private baseDepth: ProgramEntry<BaseUniforms>;
  private sheetNoDepth: ProgramEntry<SheetUniforms>;
  private sheetDepth: ProgramEntry<SheetUniforms>;

  private vao: WebGLVertexArrayObject;
  private vbo: WebGLBuffer;
  private dummyTex: WebGLTexture;
  private highlightTex: WebGLTexture;
  private paintedMaskTex: WebGLTexture;

  private maskScratch = new Uint8Array(256 * 4);
  private lastHighlightKey = "";
  private paintedMaskDirty = true;

  private scaleCanvas: HTMLCanvasElement | null = null;
  private scaleCtx: CanvasRenderingContext2D | null = null;

  private liveryTextures = new Map<number, WebGLTexture>();
  private liveryRefCounts = new Map<WebGLTexture, number>();

  private thumbViewCache = new Map<string, CachedViewTextures>();
  private fullResViewCache = new Map<string, CachedViewTextures>();
  private fullResCacheBytes = 0;

  private maxTexSize: number;

  constructor(onContextLost?: () => void) {
    this.canvas = document.createElement("canvas");
    const gl = this.canvas.getContext("webgl2", {
      alpha: true,
      depth: true,
      premultipliedAlpha: true,
      preserveDrawingBuffer: true,
      antialias: false,
    });
    if (!gl) {
      throw new Error(
        "WebGL2 is unavailable in this browser. Enable hardware acceleration or try a modern desktop browser."
      );
    }
    this.gl = gl;
    this.onContextLost = onContextLost;
    this.canvas.addEventListener("webglcontextlost", (e) => {
      e.preventDefault();
      this.lastHighlightKey = "";
      this.paintedMaskDirty = true;
      this.onContextLost?.();
    });
    this.maxTexSize = gl.getParameter(gl.MAX_TEXTURE_SIZE) as number;

    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, 0);
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, 0);
    gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE);

    this.baseNoDepth = this.createBaseEntry(false);
    this.baseDepth = this.createBaseEntry(true);
    this.sheetNoDepth = this.createSheetEntry(false);
    this.sheetDepth = this.createSheetEntry(true);

    const vao = gl.createVertexArray();
    const vbo = gl.createBuffer();
    if (!vao || !vbo) throw new Error("Failed to create WebGL quad buffer.");
    this.vao = vao;
    this.vbo = vbo;

    gl.bindVertexArray(vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
    gl.bufferData(
      gl.ARRAY_BUFFER,
      new Float32Array([-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1]),
      gl.STATIC_DRAW
    );
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    gl.bindVertexArray(null);

    const dummy = gl.createTexture();
    if (!dummy) throw new Error("Failed to allocate fallback texture.");
    this.dummyTex = dummy;
    gl.bindTexture(gl.TEXTURE_2D, dummy);
    gl.texImage2D(
      gl.TEXTURE_2D,
      0,
      gl.RGBA,
      1,
      1,
      0,
      gl.RGBA,
      gl.UNSIGNED_BYTE,
      new Uint8Array([255, 255, 255, 255])
    );
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);

    this.highlightTex = this.createMaskTexture();
    this.paintedMaskTex = this.createMaskTexture();
  }

  private createBaseEntry(useDepth: boolean): ProgramEntry<BaseUniforms> {
    const gl = this.gl;
    const prog = linkProgram(gl, withDepthDefine(BASE_FRAG_SRC, useDepth));
    const uniforms: BaseUniforms = {
      uvHi: gl.getUniformLocation(prog, "u_uvHi"),
      uvLo: gl.getUniformLocation(prog, "u_uvLo"),
      shading: gl.getUniformLocation(prog, "u_shading"),
      base: gl.getUniformLocation(prog, "u_base"),
      highlightMask: gl.getUniformLocation(prog, "u_highlightMask"),
      depth: useDepth ? gl.getUniformLocation(prog, "u_depth") : null,
      mode: gl.getUniformLocation(prog, "u_mode"),
      useBase: gl.getUniformLocation(prog, "u_useBase"),
      legacyShading: gl.getUniformLocation(prog, "u_legacyShading"),
      highlightActive: gl.getUniformLocation(prog, "u_highlightActive"),
      alphaPass: gl.getUniformLocation(prog, "u_alphaPass"),
      skipPainted: gl.getUniformLocation(prog, "u_skipPainted"),
    };
    gl.useProgram(prog);
    gl.uniform1i(uniforms.uvHi, 0);
    gl.uniform1i(uniforms.uvLo, 1);
    gl.uniform1i(uniforms.shading, 2);
    gl.uniform1i(uniforms.base, 4);
    gl.uniform1i(uniforms.highlightMask, 5);
    if (uniforms.depth !== null) gl.uniform1i(uniforms.depth, 6);
    return { prog, uniforms };
  }

  private createSheetEntry(useDepth: boolean): ProgramEntry<SheetUniforms> {
    const gl = this.gl;
    const prog = linkProgram(gl, withDepthDefine(SHEET_FRAG_SRC, useDepth));
    const uniforms: SheetUniforms = {
      uvHi: gl.getUniformLocation(prog, "u_uvHi"),
      uvLo: gl.getUniformLocation(prog, "u_uvLo"),
      shading: gl.getUniformLocation(prog, "u_shading"),
      base: gl.getUniformLocation(prog, "u_base"),
      livery: gl.getUniformLocation(prog, "u_livery"),
      sheetMask: gl.getUniformLocation(prog, "u_sheetMask"),
      depth: useDepth ? gl.getUniformLocation(prog, "u_depth") : null,
      mode: gl.getUniformLocation(prog, "u_mode"),
      useBase: gl.getUniformLocation(prog, "u_useBase"),
      multiplyBase: gl.getUniformLocation(prog, "u_multiplyBase"),
      legacyShading: gl.getUniformLocation(prog, "u_legacyShading"),
      alphaPass: gl.getUniformLocation(prog, "u_alphaPass"),
    };
    gl.useProgram(prog);
    gl.uniform1i(uniforms.uvHi, 0);
    gl.uniform1i(uniforms.uvLo, 1);
    gl.uniform1i(uniforms.shading, 2);
    gl.uniform1i(uniforms.livery, 3);
    gl.uniform1i(uniforms.base, 4);
    gl.uniform1i(uniforms.sheetMask, 5);
    if (uniforms.depth !== null) gl.uniform1i(uniforms.depth, 6);
    return { prog, uniforms };
  }

  private createMaskTexture(): WebGLTexture {
    const gl = this.gl;
    const tex = gl.createTexture();
    if (!tex) throw new Error("Failed to allocate mask texture.");
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texImage2D(
      gl.TEXTURE_2D,
      0,
      gl.RGBA,
      256,
      1,
      0,
      gl.RGBA,
      gl.UNSIGNED_BYTE,
      new Uint8Array(256 * 4)
    );
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    return tex;
  }

  getMaxTextureSize(): number {
    return this.maxTexSize;
  }

  private deleteViewEntry(entry: CachedViewTextures): void {
    this.gl.deleteTexture(entry.hiTex);
    this.gl.deleteTexture(entry.loTex);
    this.gl.deleteTexture(entry.shTex);
    if (entry.baseTex) this.gl.deleteTexture(entry.baseTex);
    if (entry.depthTex) this.gl.deleteTexture(entry.depthTex);
  }

  private evictCacheIfNeeded(
    cache: Map<string, CachedViewTextures>,
    isThumb: boolean,
    incomingBytes: number,
    protectedKeys?: Set<string>
  ): void {
    if (isThumb) {
      if (cache.size < MAX_THUMB_CACHE_ENTRIES) return;
      for (const [k, entry] of cache) {
        if (cache.size < MAX_THUMB_CACHE_ENTRIES) break;
        if (protectedKeys?.has(k)) continue;
        this.deleteViewEntry(entry);
        cache.delete(k);
      }
      return;
    }

    if (this.fullResCacheBytes + incomingBytes <= MAX_FULL_RES_CACHE_BYTES) return;
    for (const [k, entry] of cache) {
      if (this.fullResCacheBytes + incomingBytes <= MAX_FULL_RES_CACHE_BYTES) break;
      if (protectedKeys?.has(k)) continue;
      this.fullResCacheBytes = Math.max(0, this.fullResCacheBytes - entry.bytes);
      this.deleteViewEntry(entry);
      cache.delete(k);
    }
  }

  clearViewCache(): void {
    for (const entry of this.thumbViewCache.values()) {
      this.deleteViewEntry(entry);
    }
    this.thumbViewCache.clear();

    for (const entry of this.fullResViewCache.values()) {
      this.deleteViewEntry(entry);
    }
    this.fullResViewCache.clear();
    this.fullResCacheBytes = 0;
  }

  private releaseLiveryTexture(tex: WebGLTexture): void {
    const count = (this.liveryRefCounts.get(tex) ?? 1) - 1;
    if (count <= 0) {
      this.liveryRefCounts.delete(tex);
      this.gl.deleteTexture(tex);
    } else {
      this.liveryRefCounts.set(tex, count);
    }
  }

  private maskKey(sheetIds?: number[]): string {
    if (!sheetIds || sheetIds.length === 0) return "";
    if (sheetIds.length === 1) return String(sheetIds[0]);
    return [...sheetIds].sort((a, b) => a - b).join(",");
  }

  private updateHighlightMask(sheetIds?: number[]): boolean {
    const active = Array.isArray(sheetIds) && sheetIds.length > 0;
    const key = active ? this.maskKey(sheetIds) : "";
    const gl = this.gl;
    gl.activeTexture(gl.TEXTURE5);
    gl.bindTexture(gl.TEXTURE_2D, this.highlightTex);
    if (key === this.lastHighlightKey) return active;

    this.maskScratch.fill(0);
    if (active && sheetIds) {
      for (const id of sheetIds) {
        if (id >= 1 && id <= 255) {
          this.maskScratch[id * 4] = 255;
        }
      }
    }
    gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, 256, 1, gl.RGBA, gl.UNSIGNED_BYTE, this.maskScratch);
    this.lastHighlightKey = key;
    return active;
  }

  private updatePaintedMask(): void {
    const gl = this.gl;
    gl.activeTexture(gl.TEXTURE5);
    gl.bindTexture(gl.TEXTURE_2D, this.paintedMaskTex);
    if (!this.paintedMaskDirty) return;

    this.maskScratch.fill(0);
    for (const sheetId of this.liveryTextures.keys()) {
      if (sheetId >= 1 && sheetId <= 255) {
        this.maskScratch[sheetId * 4] = 255;
      }
    }
    gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, 256, 1, gl.RGBA, gl.UNSIGNED_BYTE, this.maskScratch);
    this.paintedMaskDirty = false;
  }

  private prepareSource(
    decoded: DecodedImage,
    nearest: boolean,
    targetMaxDim?: number
  ): DecodableSource | HTMLCanvasElement {
    const w = decoded.width;
    const h = decoded.height;
    const limit = targetMaxDim ? Math.min(targetMaxDim, this.maxTexSize) : this.maxTexSize;
    if (w <= limit && h <= limit) return decoded.img;
    const scale = limit / Math.max(w, h);
    const dw = Math.max(1, Math.floor(w * scale));
    const dh = Math.max(1, Math.floor(h * scale));
    if (!this.scaleCanvas) {
      this.scaleCanvas = document.createElement("canvas");
      this.scaleCtx = this.scaleCanvas.getContext("2d");
    }
    if (!this.scaleCtx) throw new Error("Failed to allocate downscale canvas.");
    this.scaleCanvas.width = dw;
    this.scaleCanvas.height = dh;
    this.scaleCtx.imageSmoothingEnabled = !nearest;
    this.scaleCtx.drawImage(decoded.img, 0, 0, dw, dh);
    return this.scaleCanvas;
  }

  private uploadTexture(
    decoded: DecodedImage,
    nearest: boolean,
    repeat: boolean,
    targetMaxDim?: number
  ): { tex: WebGLTexture; bytes: number } {
    const gl = this.gl;
    const tex = gl.createTexture();
    if (!tex) throw new Error("Failed to allocate WebGL texture.");

    const src = this.prepareSource(decoded, nearest, targetMaxDim);
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, src);

    const wrap = repeat ? gl.REPEAT : gl.CLAMP_TO_EDGE;
    const filter = nearest ? gl.NEAREST : gl.LINEAR;
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, wrap);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, wrap);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, filter);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, filter);
    return { tex, bytes: src.width * src.height * 4 };
  }

  private async getOrLoadSourceTextures(
    source: RenderSource,
    viewId: string,
    fileBlobs: Map<string, Blob>,
    wantBase: boolean,
    wantDepth: boolean,
    maxDim: number,
    hintDims?: Dims,
    protectedKeys?: Set<string>
  ): Promise<CachedViewTextures> {
    const isThumb = maxDim <= THUMB_CACHE_THRESHOLD;
    const cache = isThumb ? this.thumbViewCache : this.fullResViewCache;
    const key = `${maxDim}:${source.key}:${viewId}`;

    const existing = cache.get(key);
    if (existing) {
      cache.delete(key);
      cache.set(key, existing);

      if (wantBase && !existing.baseTex && source.base) {
        const baseBlob = fileBlobs.get(source.base);
        if (baseBlob) {
          const baseDec = await decodeBlobAsImage(baseBlob, maxDim, false, hintDims);
          try {
            const up = this.uploadTexture(baseDec, false, false, maxDim);
            existing.baseTex = up.tex;
            existing.bytes += up.bytes;
            if (!isThumb) {
              this.fullResCacheBytes += up.bytes;
              this.evictCacheIfNeeded(cache, false, 0, protectedKeys);
            }
          } finally {
            baseDec.revoke();
          }
        }
      }
      if (wantDepth && !existing.depthTex && source.depth) {
        const depthBlob = fileBlobs.get(source.depth);
        if (depthBlob) {
          const depthDec = await decodeBlobAsImage(depthBlob);
          try {
            const up = this.uploadTexture(depthDec, true, false, maxDim);
            existing.depthTex = up.tex;
            existing.bytes += up.bytes;
            if (!isThumb) {
              this.fullResCacheBytes += up.bytes;
              this.evictCacheIfNeeded(cache, false, 0, protectedKeys);
            }
          } finally {
            depthDec.revoke();
          }
        }
      }
      return existing;
    }

    const hiBlob = fileBlobs.get(source.uv_hi);
    const loBlob = fileBlobs.get(source.uv_lo);
    const shBlob = source.shading ? fileBlobs.get(source.shading) : undefined;
    const baseBlob = source.base ? fileBlobs.get(source.base) : undefined;
    const depthBlob = source.depth ? fileBlobs.get(source.depth) : undefined;
    if (!hiBlob || !loBlob) {
      throw new Error(`Missing UV texture blobs for "${source.key}" / "${viewId}".`);
    }
    const alphaBlob = shBlob ?? baseBlob;
    if (!alphaBlob) {
      throw new Error(`Missing shading/base blob for "${source.key}" / "${viewId}".`);
    }

    const tDec = performance.now();
    const [hiDec, loDec, shDec, baseDec, depthDec] = await Promise.all([
      decodeBlobAsImage(hiBlob),
      decodeBlobAsImage(loBlob),
      decodeBlobAsImage(alphaBlob, maxDim, false, hintDims),
      wantBase && baseBlob ? decodeBlobAsImage(baseBlob, maxDim, false, hintDims) : Promise.resolve(null),
      wantDepth && depthBlob ? decodeBlobAsImage(depthBlob) : Promise.resolve(null),
    ]);
    perfMark("gl-decode", `${viewId}:${source.key}@${maxDim}`, performance.now() - tDec);

    const tUp = performance.now();
    let entry: CachedViewTextures;
    try {
      const hiUp = this.uploadTexture(hiDec, true, false, maxDim);
      const loUp = this.uploadTexture(loDec, true, false, maxDim);
      const shUp = this.uploadTexture(shDec, false, false, maxDim);
      const baseUp = baseDec ? this.uploadTexture(baseDec, false, false, maxDim) : null;
      const depthUp = depthDec ? this.uploadTexture(depthDec, true, false, maxDim) : null;
      entry = {
        hiTex: hiUp.tex,
        loTex: loUp.tex,
        shTex: shUp.tex,
        baseTex: baseUp?.tex ?? null,
        depthTex: depthUp?.tex ?? null,
        bytes:
          hiUp.bytes +
          loUp.bytes +
          shUp.bytes +
          (baseUp?.bytes ?? 0) +
          (depthUp?.bytes ?? 0),
      };
    } finally {
      hiDec.revoke();
      loDec.revoke();
      shDec.revoke();
      baseDec?.revoke();
      depthDec?.revoke();
    }
    perfMark("gl-upload", `${viewId}:${source.key}@${maxDim}`, performance.now() - tUp);

    this.evictCacheIfNeeded(cache, isThumb, entry.bytes, protectedKeys);
    cache.set(key, entry);
    if (!isThumb) {
      this.fullResCacheBytes += entry.bytes;
    }

    return entry;
  }

  async setLiverySheet(sheetId: number, file: File, uvMode: "repeat" | "clamp"): Promise<void> {
    await this.setLiverySheets([sheetId], file, uvMode);
  }

  async setLiverySheets(sheetIds: number[], file: File, uvMode: "repeat" | "clamp"): Promise<void> {
    const uniqueIds = Array.from(new Set(sheetIds));
    if (uniqueIds.length === 0) return;
    const decoded = await decodeBlobAsImage(file);
    try {
      const { tex } = this.uploadTexture(decoded, false, uvMode === "repeat");
      this.liveryRefCounts.set(tex, uniqueIds.length);
      for (const sheetId of uniqueIds) {
        const old = this.liveryTextures.get(sheetId);
        if (old) this.releaseLiveryTexture(old);
        this.liveryTextures.set(sheetId, tex);
      }
      this.paintedMaskDirty = true;
    } finally {
      decoded.revoke();
    }
  }

  clearLiverySheet(sheetId: number): void {
    const tex = this.liveryTextures.get(sheetId);
    if (tex) {
      this.liveryTextures.delete(sheetId);
      this.releaseLiveryTexture(tex);
      this.paintedMaskDirty = true;
    }
  }

  clearLiverySheets(sheetIds: number[]): void {
    for (const id of sheetIds) {
      this.clearLiverySheet(id);
    }
  }

  clearAllLiveries(): void {
    for (const tex of this.liveryRefCounts.keys()) {
      this.gl.deleteTexture(tex);
    }
    this.liveryRefCounts.clear();
    this.liveryTextures.clear();
    this.paintedMaskDirty = true;
  }

  private runExclusive<T>(task: () => Promise<T>): Promise<T> {
    const run = this.renderQueue.then(task, task);
    this.renderQueue = run.catch(() => {});
    return run;
  }

  private bindSourceTextures(
    tex: CachedViewTextures,
    wantBase: boolean,
    wantDepth: boolean
  ): void {
    const gl = this.gl;
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, tex.hiTex);
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_2D, tex.loTex);
    gl.activeTexture(gl.TEXTURE2);
    gl.bindTexture(gl.TEXTURE_2D, tex.shTex);
    gl.activeTexture(gl.TEXTURE4);
    gl.bindTexture(gl.TEXTURE_2D, wantBase && tex.baseTex ? tex.baseTex : this.dummyTex);
    if (wantDepth) {
      gl.activeTexture(gl.TEXTURE6);
      gl.bindTexture(gl.TEXTURE_2D, tex.depthTex ? tex.depthTex : this.dummyTex);
    }
  }

  private drawPass(
    alphaPass: 0 | 1 | 2,
    useDepth: boolean,
    depthWrite: boolean,
    sourcePlans: SourcePlan[],
    loaded: CachedViewTextures[],
    modeInt: number,
    legacyInt: number,
    hlActive: boolean,
    drawLiveries: boolean,
    multiplyBaseInt: number,
    texToSheets: Map<WebGLTexture, number[]>
  ): void {
    const gl = this.gl;
    const baseEntry = useDepth ? this.baseDepth : this.baseNoDepth;
    const sheetEntry = useDepth ? this.sheetDepth : this.sheetNoDepth;
    const skipPaintedInt = drawLiveries ? 1 : 0;

    if (useDepth) gl.depthMask(depthWrite);

    for (let i = 0; i < sourcePlans.length; i++) {
      const plan = sourcePlans[i];
      const tex = loaded[i];
      const useBaseInt = plan.wantBase && tex.baseTex ? 1 : 0;

      this.bindSourceTextures(tex, plan.wantBase, useDepth);
      gl.activeTexture(gl.TEXTURE5);
      gl.bindTexture(gl.TEXTURE_2D, hlActive ? this.highlightTex : this.paintedMaskTex);

      gl.useProgram(baseEntry.prog);
      gl.uniform1i(baseEntry.uniforms.mode, modeInt);
      gl.uniform1i(baseEntry.uniforms.useBase, useBaseInt);
      gl.uniform1i(baseEntry.uniforms.legacyShading, legacyInt);
      gl.uniform1i(baseEntry.uniforms.highlightActive, hlActive ? 1 : 0);
      gl.uniform1i(baseEntry.uniforms.alphaPass, alphaPass);
      gl.uniform1i(baseEntry.uniforms.skipPainted, skipPaintedInt);
      gl.drawArrays(gl.TRIANGLES, 0, 6);

      if (drawLiveries) {
        gl.useProgram(sheetEntry.prog);
        gl.uniform1i(sheetEntry.uniforms.mode, modeInt);
        gl.uniform1i(sheetEntry.uniforms.useBase, useBaseInt);
        gl.uniform1i(sheetEntry.uniforms.multiplyBase, multiplyBaseInt);
        gl.uniform1i(sheetEntry.uniforms.legacyShading, legacyInt);
        gl.uniform1i(sheetEntry.uniforms.alphaPass, alphaPass);

        for (const [livTex, sheetIds] of texToSheets.entries()) {
          this.updateHighlightMask(sheetIds);
          gl.activeTexture(gl.TEXTURE3);
          gl.bindTexture(gl.TEXTURE_2D, livTex);
          gl.drawArrays(gl.TRIANGLES, 0, 6);
        }
      }
    }
  }

  private async drawView(
    viewId: string,
    sources: RenderSource[],
    fileBlobs: Map<string, Blob>,
    outWidth: number,
    outHeight: number,
    mode: RenderMode,
    baseFallback: BaseFallback,
    shadingModel: ShadingModel,
    highlightSheetIds: number[] | undefined,
    liveryBlend: LiveryBlend,
    destCanvas: HTMLCanvasElement | null,
    hintDims?: Dims
  ): Promise<void> {
    if (this.gl.isContextLost()) {
      throw new Error(
        "WebGL2 context was lost (likely out of GPU memory). Reload the page and try again."
      );
    }

    const w = Math.min(outWidth, this.maxTexSize);
    const h = Math.min(outHeight, this.maxTexSize);
    const maxDim = Math.max(w, h);

    const gl = this.gl;
    if (this.canvas.width !== w || this.canvas.height !== h) {
      this.canvas.width = w;
      this.canvas.height = h;
    }
    gl.viewport(0, 0, w, h);
    gl.depthMask(true);
    gl.clearDepth(1.0);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);

    if (sources.length === 0) {
      if (destCanvas) {
        const ctx = destCanvas.getContext("2d");
        if (!ctx) throw new Error("Failed to acquire 2D canvas context.");
        ctx.clearRect(0, 0, destCanvas.width, destCanvas.height);
      }
      return;
    }

    const useDepth =
      sources.length > 1 &&
      sources.every((s) => Boolean(s.depth && fileBlobs.has(s.depth)));

    const modeSupportsBase = mode === "cel" || mode === "smooth" || mode === "flat";
    const hlActive = Array.isArray(highlightSheetIds) && highlightSheetIds.length > 0;
    const modeInt =
      shadingModel === "unlit" && (mode === "cel" || mode === "smooth") ? 2 : modeToInt(mode);
    const legacyInt = shadingModel === "legacy_ao" ? 1 : 0;
    const drawLiveries = !hlActive && modeSupportsBase && this.liveryTextures.size > 0;
    const multiplyBaseInt = liveryBlend === "multiply" ? 1 : 0;

    const sourcePlans: SourcePlan[] = sources.map((source) => ({
      source,
      wantBase:
        baseFallback === "base" &&
        Boolean(source.base && fileBlobs.has(source.base)) &&
        modeSupportsBase,
    }));
    const protectedKeys = new Set(sourcePlans.map((p) => `${maxDim}:${p.source.key}:${viewId}`));

    // Resolve all layer textures before drawing so Stage 2 never re-awaits or evicts active layers.
    const tLoad = performance.now();
    const loaded: CachedViewTextures[] = new Array(sourcePlans.length);
    for (let i = 0; i < sourcePlans.length; i += LAYER_LOAD_CONCURRENCY) {
      const batch = sourcePlans.slice(i, i + LAYER_LOAD_CONCURRENCY);
      const batchRes = await Promise.all(
        batch.map((p) =>
          this.getOrLoadSourceTextures(
            p.source,
            viewId,
            fileBlobs,
            p.wantBase,
            useDepth,
            maxDim,
            hintDims,
            protectedKeys
          )
        )
      );
      for (let j = 0; j < batchRes.length; j++) {
        loaded[i + j] = batchRes[j];
      }
    }
    perfMark("gl-load", `${viewId}@${maxDim} (${sourcePlans.length}L)`, performance.now() - tLoad);

    const texToSheets = new Map<WebGLTexture, number[]>();
    if (drawLiveries) {
      for (const [sheetId, livTex] of this.liveryTextures.entries()) {
        let list = texToSheets.get(livTex);
        if (!list) {
          list = [];
          texToSheets.set(livTex, list);
        }
        list.push(sheetId);
      }
    }

    const tDraw = performance.now();
    gl.bindVertexArray(this.vao);

    if (hlActive) {
      this.updateHighlightMask(highlightSheetIds);
    } else if (drawLiveries) {
      this.updatePaintedMask();
    }

    if (!useDepth) {
      gl.disable(gl.DEPTH_TEST);
      if (sources.length > 1) {
        gl.enable(gl.BLEND);
        gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      } else {
        gl.disable(gl.BLEND);
      }
      this.drawPass(
        0,
        false,
        false,
        sourcePlans,
        loaded,
        modeInt,
        legacyInt,
        hlActive,
        drawLiveries,
        multiplyBaseInt,
        texToSheets
      );
    } else {
      // Stage 1: opaque core establishes exact 24-bit depth buffer
      gl.enable(gl.DEPTH_TEST);
      gl.depthFunc(gl.LEQUAL);
      gl.disable(gl.BLEND);
      this.drawPass(
        1,
        true,
        true,
        sourcePlans,
        loaded,
        modeInt,
        legacyInt,
        hlActive,
        drawLiveries,
        multiplyBaseInt,
        texToSheets
      );

      // Stage 2: AA silhouette & transparent edges blended over opaque core without double-blending
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      this.drawPass(
        2,
        true,
        false,
        sourcePlans,
        loaded,
        modeInt,
        legacyInt,
        hlActive,
        drawLiveries,
        multiplyBaseInt,
        texToSheets
      );

      gl.depthMask(true);
      gl.disable(gl.DEPTH_TEST);
      gl.disable(gl.BLEND);
    }

    gl.bindVertexArray(null);

    if (destCanvas) {
      const ctx = destCanvas.getContext("2d");
      if (!ctx) throw new Error("Failed to acquire 2D canvas context.");
      ctx.clearRect(0, 0, destCanvas.width, destCanvas.height);
      ctx.drawImage(this.canvas, 0, 0, destCanvas.width, destCanvas.height);
    }
    perfMark("gl-draw", `${viewId}@${maxDim}`, performance.now() - tDraw);
  }

  renderViewToBlob(
    viewId: string,
    sources: RenderSource[],
    fileBlobs: Map<string, Blob>,
    outWidth: number,
    outHeight: number,
    mode: RenderMode,
    baseFallback: BaseFallback,
    shadingModel: ShadingModel,
    highlightSheetIds?: number[],
    liveryBlend: LiveryBlend = "replace",
    hintDims?: Dims
  ): Promise<Blob> {
    return this.runExclusive(async () => {
      await this.drawView(
        viewId,
        sources,
        fileBlobs,
        outWidth,
        outHeight,
        mode,
        baseFallback,
        shadingModel,
        highlightSheetIds,
        liveryBlend,
        null,
        hintDims
      );
      return new Promise<Blob>((resolve, reject) => {
        this.canvas.toBlob(
          (b) => (b ? resolve(b) : reject(new Error("PNG encode failed"))),
          "image/png"
        );
      });
    });
  }

  renderViewToCanvas(
    viewId: string,
    sources: RenderSource[],
    fileBlobs: Map<string, Blob>,
    destCanvas: HTMLCanvasElement,
    mode: RenderMode,
    baseFallback: BaseFallback,
    shadingModel: ShadingModel,
    highlightSheetIds?: number[],
    liveryBlend: LiveryBlend = "replace",
    hintDims?: Dims
  ): Promise<void> {
    return this.runExclusive(() =>
      this.drawView(
        viewId,
        sources,
        fileBlobs,
        destCanvas.width,
        destCanvas.height,
        mode,
        baseFallback,
        shadingModel,
        highlightSheetIds,
        liveryBlend,
        destCanvas,
        hintDims
      )
    );
  }

  dispose(): void {
    this.clearViewCache();
    this.clearAllLiveries();
    this.scaleCanvas = null;
    this.scaleCtx = null;
    this.gl.deleteTexture(this.dummyTex);
    this.gl.deleteTexture(this.highlightTex);
    this.gl.deleteTexture(this.paintedMaskTex);
    this.gl.deleteBuffer(this.vbo);
    this.gl.deleteVertexArray(this.vao);
    this.gl.deleteProgram(this.baseNoDepth.prog);
    this.gl.deleteProgram(this.baseDepth.prog);
    this.gl.deleteProgram(this.sheetNoDepth.prog);
    this.gl.deleteProgram(this.sheetDepth.prog);
  }
}