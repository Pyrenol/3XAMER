export interface ContentBounds {
  x: number;
  y: number;
  w: number;
  h: number;
}

let probeCanvas: HTMLCanvasElement | null = null;
let probeCtx: CanvasRenderingContext2D | null = null;
let cropCanvas: HTMLCanvasElement | null = null;
let cropCtx: CanvasRenderingContext2D | null = null;

export function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  const tag = target.tagName;
  if (tag === "TEXTAREA" || tag === "SELECT") return true;
  if (tag === "INPUT") {
    const type = (target as HTMLInputElement).type.toLowerCase();
    return !["checkbox", "radio", "button", "submit", "file"].includes(type);
  }
  return false;
}

export function measureCanvasBounds(
  canvas: HTMLCanvasElement,
  padRatio = 0.04,
  probeMax = 256
): ContentBounds | null {
  const cw = canvas.width;
  const ch = canvas.height;
  if (cw === 0 || ch === 0) return null;

  const scale = Math.min(1, probeMax / Math.max(cw, ch));
  const pw = Math.max(1, Math.round(cw * scale));
  const ph = Math.max(1, Math.round(ch * scale));

  if (!probeCanvas) {
    probeCanvas = document.createElement("canvas");
    probeCtx = probeCanvas.getContext("2d", { willReadFrequently: true });
  }
  if (!probeCtx) return null;

  probeCanvas.width = pw;
  probeCanvas.height = ph;
  probeCtx.drawImage(canvas, 0, 0, pw, ph);

  const { data } = probeCtx.getImageData(0, 0, pw, ph);
  let minX = pw;
  let minY = ph;
  let maxX = -1;
  let maxY = -1;

  for (let y = 0; y < ph; y++) {
    const row = y * pw * 4;
    for (let x = 0; x < pw; x++) {
      if (data[row + x * 4 + 3] > 8) {
        if (x < minX) minX = x;
        if (x > maxX) maxX = x;
        if (y < minY) minY = y;
        if (y > maxY) maxY = y;
      }
    }
  }

  if (maxX < minX || maxY < minY) return null;

  const invX = cw / pw;
  const invY = ch / ph;
  const bx = minX * invX;
  const by = minY * invY;
  const bw = (maxX - minX + 1) * invX;
  const bh = (maxY - minY + 1) * invY;

  const padX = bw * padRatio;
  const padY = bh * padRatio;
  const x = Math.max(0, bx - padX);
  const y = Math.max(0, by - padY);
  const w = Math.min(cw - x, bw + padX * 2);
  const h = Math.min(ch - y, bh + padY * 2);

  return { x, y, w, h };
}

export function cropCanvasToBounds(
  canvas: HTMLCanvasElement,
  bounds: ContentBounds
): void {
  const w = canvas.width;
  const h = canvas.height;
  if (w === 0 || h === 0) return;

  const sx = Math.max(0, Math.floor(bounds.x));
  const sy = Math.max(0, Math.floor(bounds.y));
  const sw = Math.min(w - sx, Math.ceil(bounds.w));
  const sh = Math.min(h - sy, Math.ceil(bounds.h));
  if (sw <= 0 || sh <= 0) return;
  if (sw >= w * 0.96 && sh >= h * 0.96) return;

  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  if (!cropCanvas) {
    cropCanvas = document.createElement("canvas");
    cropCtx = cropCanvas.getContext("2d");
  }
  if (!cropCtx) return;

  cropCanvas.width = sw;
  cropCanvas.height = sh;
  cropCtx.drawImage(canvas, sx, sy, sw, sh, 0, 0, sw, sh);

  canvas.width = sw;
  canvas.height = sh;
  ctx.drawImage(cropCanvas, 0, 0);
}

