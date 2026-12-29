import { BaseFallback, LiveryBlend, RenderMode, ShadingModel, ViewDef } from "./types";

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

const BASE_FRAG_SRC = `#version 300 es
precision highp float;
in vec2 v_uv;
out vec4 fragColor;

uniform sampler2D u_uvHi;
uniform sampler2D u_uvLo;
uniform sampler2D u_shading;
uniform sampler2D u_base;
uniform sampler2D u_highlightMask; // 256x1 NEAREST mask: r > 0.5 means highlighted
uniform int u_mode; // 0 = cel, 1 = smooth, 2 = flat, 3 = sheets, 4 = uv
uniform int u_useBase;
uniform int u_legacyShading;
uniform int u_highlightActive;

const vec3 CLAY_RGB = vec3(0.84);
const vec3 HIGHLIGHT_RGB = vec3(0.43, 0.78, 1.0);

${LIGHT_FN}

vec3 hsv2rgb(vec3 c) {
  vec4 K = vec4(1.0, 2.0/3.0, 1.0/3.0, 3.0);
  vec3 p = abs(fract(c.xxx + K.xyz) * 6.0 - K.www);
  return c.z * mix(K.xxx, clamp(p - K.xxx, 0.0, 1.0), c.y);
}

void main() {
  vec4 sh = texture(u_shading, v_uv);
  if (sh.a < 0.005) discard;

  vec4 hi = texture(u_uvHi, v_uv);
  vec4 lo = texture(u_uvLo, v_uv);

  float sheetId = floor(hi.b * 255.0 + 0.5);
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
uniform int u_mode; // 0 = cel, 1 = smooth, 2 = flat
uniform int u_useBase;
uniform int u_multiplyBase;
uniform int u_legacyShading;

const vec3 CLAY_RGB = vec3(0.84);

${LIGHT_FN}

void main() {
  vec4 hi = texture(u_uvHi, v_uv);
  float sheetId = floor(hi.b * 255.0 + 0.5);
  if (sheetId < 0.5) discard;
  float mask = texelFetch(u_sheetMask, ivec2(clamp(int(sheetId), 0, 255), 0), 0).r;
  if (mask < 0.5) discard;

  vec4 sh = texture(u_shading, v_uv);
  if (sh.a < 0.005) discard;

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

  fragColor = vec4((baseRgb * lightFactor) * sh.a, sh.a);
}
`;

const MAX_FULL_RES_CACHE_ENTRIES = 2;
const MAX_THUMB_CACHE_ENTRIES = 12;
const THUMB_CACHE_THRESHOLD = 1024;

type DecodableSource = HTMLImageElement | ImageBitmap;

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
}

interface BaseUniforms {
  uvHi: WebGLUniformLocation | null;
  uvLo: WebGLUniformLocation | null;
  shading: WebGLUniformLocation | null;
  base: WebGLUniformLocation | null;
  highlightMask: WebGLUniformLocation | null;
  mode: WebGLUniformLocation | null;
  useBase: WebGLUniformLocation | null;
  legacyShading: WebGLUniformLocation | null;
  highlightActive: WebGLUniformLocation | null;
}

interface SheetUniforms {
  uvHi: WebGLUniformLocation | null;
  uvLo: WebGLUniformLocation | null;
  shading: WebGLUniformLocation | null;
  base: WebGLUniformLocation | null;
  livery: WebGLUniformLocation | null;
  sheetMask: WebGLUniformLocation | null;
  mode: WebGLUniformLocation | null;
  useBase: WebGLUniformLocation | null;
  multiplyBase: WebGLUniformLocation | null;
  legacyShading: WebGLUniformLocation | null;
}

async function decodeBlobAsImage(blob: Blob): Promise<DecodedImage> {
  if (typeof createImageBitmap === "function") {
    const bmp = await createImageBitmap(blob, {
      imageOrientation: "none",
      premultiplyAlpha: "none",
      colorSpaceConversion: "none",
    });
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
  private baseProg: WebGLProgram;
  private sheetProg: WebGLProgram;
  private baseUniforms: BaseUniforms;
  private sheetUniforms: SheetUniforms;
  private vao: WebGLVertexArrayObject;
  private vbo: WebGLBuffer;
  private dummyTex: WebGLTexture;
  private highlightTex: WebGLTexture;

  // Shared reference-counted livery textures so groups don't duplicate GPU memory
  private liveryTextures = new Map<number, WebGLTexture>();
  private liveryRefCounts = new Map<WebGLTexture, number>();

  // Bounded LRU caches for decoded view textures
  private thumbViewCache = new Map<string, CachedViewTextures>();
  private fullResViewCache = new Map<string, CachedViewTextures>();

  private maxTexSize: number;

  constructor(onContextLost?: () => void) {
    this.canvas = document.createElement("canvas");
    const gl = this.canvas.getContext("webgl2", {
      alpha: true,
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
      this.onContextLost?.();
    });
    this.maxTexSize = gl.getParameter(gl.MAX_TEXTURE_SIZE) as number;

    this.baseProg = linkProgram(gl, BASE_FRAG_SRC);
    this.sheetProg = linkProgram(gl, SHEET_FRAG_SRC);

    this.baseUniforms = {
      uvHi: gl.getUniformLocation(this.baseProg, "u_uvHi"),
      uvLo: gl.getUniformLocation(this.baseProg, "u_uvLo"),
      shading: gl.getUniformLocation(this.baseProg, "u_shading"),
      base: gl.getUniformLocation(this.baseProg, "u_base"),
      highlightMask: gl.getUniformLocation(this.baseProg, "u_highlightMask"),
      mode: gl.getUniformLocation(this.baseProg, "u_mode"),
      useBase: gl.getUniformLocation(this.baseProg, "u_useBase"),
      legacyShading: gl.getUniformLocation(this.baseProg, "u_legacyShading"),
      highlightActive: gl.getUniformLocation(this.baseProg, "u_highlightActive"),
    };

    this.sheetUniforms = {
      uvHi: gl.getUniformLocation(this.sheetProg, "u_uvHi"),
      uvLo: gl.getUniformLocation(this.sheetProg, "u_uvLo"),
      shading: gl.getUniformLocation(this.sheetProg, "u_shading"),
      base: gl.getUniformLocation(this.sheetProg, "u_base"),
      livery: gl.getUniformLocation(this.sheetProg, "u_livery"),
      sheetMask: gl.getUniformLocation(this.sheetProg, "u_sheetMask"),
      mode: gl.getUniformLocation(this.sheetProg, "u_mode"),
      useBase: gl.getUniformLocation(this.sheetProg, "u_useBase"),
      multiplyBase: gl.getUniformLocation(this.sheetProg, "u_multiplyBase"),
      legacyShading: gl.getUniformLocation(this.sheetProg, "u_legacyShading"),
    };

    // Bind constant sampler unit uniforms once per program
    gl.useProgram(this.baseProg);
    gl.uniform1i(this.baseUniforms.uvHi, 0);
    gl.uniform1i(this.baseUniforms.uvLo, 1);
    gl.uniform1i(this.baseUniforms.shading, 2);
    gl.uniform1i(this.baseUniforms.base, 4);
    gl.uniform1i(this.baseUniforms.highlightMask, 5);

    gl.useProgram(this.sheetProg);
    gl.uniform1i(this.sheetUniforms.sheetMask, 5);
    gl.uniform1i(this.sheetUniforms.uvHi, 0);
    gl.uniform1i(this.sheetUniforms.uvLo, 1);
    gl.uniform1i(this.sheetUniforms.shading, 2);
    gl.uniform1i(this.sheetUniforms.livery, 3);
    gl.uniform1i(this.sheetUniforms.base, 4);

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

    for (const p of [this.baseProg, this.sheetProg]) {
      const loc = gl.getAttribLocation(p, "a_pos");
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    }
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

    const hl = gl.createTexture();
    if (!hl) throw new Error("Failed to allocate highlight mask texture.");
    this.highlightTex = hl;
    gl.bindTexture(gl.TEXTURE_2D, hl);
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
  }

  getMaxTextureSize(): number {
    return this.maxTexSize;
  }

  private deleteViewEntry(entry: CachedViewTextures): void {
    this.gl.deleteTexture(entry.hiTex);
    this.gl.deleteTexture(entry.loTex);
    this.gl.deleteTexture(entry.shTex);
    if (entry.baseTex) this.gl.deleteTexture(entry.baseTex);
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

  private updateHighlightMask(sheetIds?: number[]): boolean {
    const active = Array.isArray(sheetIds) && sheetIds.length > 0;
    const data = new Uint8Array(256 * 4);
    if (active && sheetIds) {
      for (const id of sheetIds) {
        if (id >= 1 && id <= 255) {
          data[id * 4] = 255;
        }
      }
    }
    const gl = this.gl;
    gl.activeTexture(gl.TEXTURE5);
    gl.bindTexture(gl.TEXTURE_2D, this.highlightTex);
    gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, 256, 1, gl.RGBA, gl.UNSIGNED_BYTE, data);
    return active;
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
    const c = document.createElement("canvas");
    c.width = Math.max(1, Math.floor(w * scale));
    c.height = Math.max(1, Math.floor(h * scale));
    const ctx = c.getContext("2d");
    if (!ctx) throw new Error("Failed to allocate downscale canvas.");
    ctx.imageSmoothingEnabled = !nearest;
    ctx.drawImage(decoded.img, 0, 0, c.width, c.height);
    return c;
  }

  private uploadTexture(
    decoded: DecodedImage,
    nearest: boolean,
    repeat: boolean,
    targetMaxDim?: number,
    useMipmaps = false
  ): WebGLTexture {
    const gl = this.gl;
    const tex = gl.createTexture();
    if (!tex) throw new Error("Failed to allocate WebGL texture.");

    const src = this.prepareSource(decoded, nearest, targetMaxDim);
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, 0);
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, 0);
    gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, src);

    const wrap = repeat ? gl.REPEAT : gl.CLAMP_TO_EDGE;
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, wrap);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, wrap);

    if (useMipmaps && !nearest) {
      gl.generateMipmap(gl.TEXTURE_2D);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    } else {
      const filter = nearest ? gl.NEAREST : gl.LINEAR;
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, filter);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, filter);
    }
    return tex;
  }

  private async getOrLoadViewTextures(
    view: ViewDef,
    fileBlobs: Map<string, Blob>,
    wantBase: boolean,
    maxDim: number
  ): Promise<CachedViewTextures> {
    const isThumb = maxDim <= THUMB_CACHE_THRESHOLD;
    const cache = isThumb ? this.thumbViewCache : this.fullResViewCache;
    const maxEntries = isThumb
      ? MAX_THUMB_CACHE_ENTRIES
      : maxDim > 4096
      ? 1
      : MAX_FULL_RES_CACHE_ENTRIES;
    const key = isThumb ? `${view.id}:${maxDim}` : view.id;

    const existing = cache.get(key);
    if (existing) {
      // Touch entry for LRU order
      cache.delete(key);
      cache.set(key, existing);

      if (wantBase && !existing.baseTex && view.base) {
        const baseBlob = fileBlobs.get(view.base);
        if (baseBlob) {
          const baseDec = await decodeBlobAsImage(baseBlob);
          try {
            existing.baseTex = this.uploadTexture(
              baseDec,
              false,
              false,
              isThumb ? maxDim : undefined
            );
          } finally {
            baseDec.revoke();
          }
        }
      }
      return existing;
    }

    const hiBlob = fileBlobs.get(view.uv_hi);
    const loBlob = fileBlobs.get(view.uv_lo);
    const shBlob = view.shading ? fileBlobs.get(view.shading) : undefined;
    const baseBlob = view.base ? fileBlobs.get(view.base) : undefined;
    if (!hiBlob || !loBlob) {
      throw new Error(`Missing UV texture blobs for view "${view.id}".`);
    }
    const alphaBlob = shBlob ?? baseBlob;
    if (!alphaBlob) {
      throw new Error(`Missing shading/base blob for view "${view.id}".`);
    }

    const [hiDec, loDec, shDec, baseDec] = await Promise.all([
      decodeBlobAsImage(hiBlob),
      decodeBlobAsImage(loBlob),
      decodeBlobAsImage(alphaBlob),
      wantBase && baseBlob ? decodeBlobAsImage(baseBlob) : Promise.resolve(null),
    ]);

    const texMaxDim = isThumb ? maxDim : undefined;
    let entry: CachedViewTextures;
    try {
      entry = {
        hiTex: this.uploadTexture(hiDec, true, false, texMaxDim),
        loTex: this.uploadTexture(loDec, true, false, texMaxDim),
        shTex: this.uploadTexture(shDec, false, false, texMaxDim),
        baseTex: baseDec ? this.uploadTexture(baseDec, false, false, texMaxDim) : null,
      };
    } finally {
      hiDec.revoke();
      loDec.revoke();
      shDec.revoke();
      baseDec?.revoke();
    }

    // Evict oldest entry when cache exceeds budget
    while (cache.size >= maxEntries) {
      const oldestKey = cache.keys().next().value;
      if (oldestKey === undefined) break;
      const oldest = cache.get(oldestKey);
      if (oldest) this.deleteViewEntry(oldest);
      cache.delete(oldestKey);
    }

    cache.set(key, entry);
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
      const tex = this.uploadTexture(decoded, false, uvMode === "repeat", undefined, false);
      this.liveryRefCounts.set(tex, uniqueIds.length);
      for (const sheetId of uniqueIds) {
        const old = this.liveryTextures.get(sheetId);
        if (old) this.releaseLiveryTexture(old);
        this.liveryTextures.set(sheetId, tex);
      }
    } finally {
      decoded.revoke();
    }
  }

  clearLiverySheet(sheetId: number): void {
    const tex = this.liveryTextures.get(sheetId);
    if (tex) {
      this.liveryTextures.delete(sheetId);
      this.releaseLiveryTexture(tex);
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
  }

  private runExclusive<T>(task: () => Promise<T>): Promise<T> {
    const run = this.renderQueue.then(task, task);
    this.renderQueue = run.catch(() => {});
    return run;
  }

  private async drawView(
    view: ViewDef,
    fileBlobs: Map<string, Blob>,
    outWidth: number,
    outHeight: number,
    mode: RenderMode,
    baseFallback: BaseFallback,
    shadingModel: ShadingModel,
    highlightSheetIds: number[] | undefined,
    liveryBlend: LiveryBlend,
    destCanvas: HTMLCanvasElement | null
  ): Promise<void> {
    if (this.gl.isContextLost()) {
      throw new Error("WebGL2 context was lost (likely out of GPU memory). Reload the page and try again.");
    }

    const w = Math.min(outWidth, this.maxTexSize);
    const h = Math.min(outHeight, this.maxTexSize);
    const maxDim = Math.max(w, h);

    const wantBase =
      baseFallback === "base" &&
      Boolean(view.base && fileBlobs.has(view.base)) &&
      (mode === "cel" || mode === "smooth" || mode === "flat");

    const { hiTex, loTex, shTex, baseTex } = await this.getOrLoadViewTextures(
      view,
      fileBlobs,
      wantBase,
      maxDim
    );

    const gl = this.gl;
    if (this.canvas.width !== w || this.canvas.height !== h) {
      this.canvas.width = w;
      this.canvas.height = h;
    }
    gl.viewport(0, 0, w, h);
    gl.disable(gl.BLEND);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT);

    gl.bindVertexArray(this.vao);

    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, hiTex);
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_2D, loTex);
    gl.activeTexture(gl.TEXTURE2);
    gl.bindTexture(gl.TEXTURE_2D, shTex);
    gl.activeTexture(gl.TEXTURE4);
    gl.bindTexture(gl.TEXTURE_2D, wantBase && baseTex ? baseTex : this.dummyTex);

    const hlActive = this.updateHighlightMask(highlightSheetIds);
    const modeInt =
      shadingModel === "unlit" && (mode === "cel" || mode === "smooth") ? 2 : modeToInt(mode);
    const useBaseInt = wantBase && baseTex ? 1 : 0;
    const legacyInt = shadingModel === "legacy_ao" ? 1 : 0;

    // Pass 0: Base texture / clay / highlight / debug pass
    gl.useProgram(this.baseProg);
    gl.uniform1i(this.baseUniforms.mode, modeInt);
    gl.uniform1i(this.baseUniforms.useBase, useBaseInt);
    gl.uniform1i(this.baseUniforms.legacyShading, legacyInt);
    gl.uniform1i(this.baseUniforms.highlightActive, hlActive ? 1 : 0);
    gl.drawArrays(gl.TRIANGLES, 0, 6);

    // Pass 1..K: One pass per unique uploaded livery texture (reuses TEXTURE5 mask)
    if (
      !hlActive &&
      (mode === "cel" || mode === "smooth" || mode === "flat") &&
      this.liveryTextures.size > 0
    ) {
      gl.useProgram(this.sheetProg);
      gl.uniform1i(this.sheetUniforms.mode, modeInt);
      gl.uniform1i(this.sheetUniforms.useBase, useBaseInt);
      gl.uniform1i(this.sheetUniforms.multiplyBase, liveryBlend === "multiply" ? 1 : 0);
      gl.uniform1i(this.sheetUniforms.legacyShading, legacyInt);

      const texToSheets = new Map<WebGLTexture, number[]>();
      for (const [sheetId, livTex] of this.liveryTextures.entries()) {
        let list = texToSheets.get(livTex);
        if (!list) {
          list = [];
          texToSheets.set(livTex, list);
        }
        list.push(sheetId);
      }

      for (const [livTex, sheetIds] of texToSheets.entries()) {
        this.updateHighlightMask(sheetIds);
        // Keep activeTexture AFTER updateHighlightMask (which switches to TEXTURE5)
        gl.activeTexture(gl.TEXTURE3);
        gl.bindTexture(gl.TEXTURE_2D, livTex);
        gl.drawArrays(gl.TRIANGLES, 0, 6);
      }
    }

    gl.bindVertexArray(null);

    if (destCanvas) {
      const ctx = destCanvas.getContext("2d");
      if (!ctx) throw new Error("Failed to acquire 2D canvas context.");
      ctx.clearRect(0, 0, destCanvas.width, destCanvas.height);
      ctx.drawImage(this.canvas, 0, 0, destCanvas.width, destCanvas.height);
    }
  }

  renderViewToBlob(
    view: ViewDef,
    fileBlobs: Map<string, Blob>,
    outWidth: number,
    outHeight: number,
    mode: RenderMode,
    baseFallback: BaseFallback,
    shadingModel: ShadingModel,
    highlightSheetIds?: number[],
    liveryBlend: LiveryBlend = "replace"
  ): Promise<Blob> {
    return this.runExclusive(async () => {
      await this.drawView(
        view,
        fileBlobs,
        outWidth,
        outHeight,
        mode,
        baseFallback,
        shadingModel,
        highlightSheetIds,
        liveryBlend,
        null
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
    view: ViewDef,
    fileBlobs: Map<string, Blob>,
    destCanvas: HTMLCanvasElement,
    mode: RenderMode,
    baseFallback: BaseFallback,
    shadingModel: ShadingModel,
    highlightSheetIds?: number[],
    liveryBlend: LiveryBlend = "replace"
  ): Promise<void> {
    return this.runExclusive(() =>
      this.drawView(
        view,
        fileBlobs,
        destCanvas.width,
        destCanvas.height,
        mode,
        baseFallback,
        shadingModel,
        highlightSheetIds,
        liveryBlend,
        destCanvas
      )
    );
  }

  dispose(): void {
    this.clearViewCache();
    this.clearAllLiveries();
    this.gl.deleteTexture(this.dummyTex);
    this.gl.deleteTexture(this.highlightTex);
    this.gl.deleteBuffer(this.vbo);
    this.gl.deleteVertexArray(this.vao);
    this.gl.deleteProgram(this.baseProg);
    this.gl.deleteProgram(this.sheetProg);
  }
}