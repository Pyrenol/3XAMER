import React, { useCallback, useEffect, useRef, useState } from "react";
import { LiveryCompositor } from "./glCompositor";
import {
  BaseFallback,
  LiveryBlend,
  makePreviewFilename,
  RenderMode,
  RenderSource,
  ShadingModel,
  triggerBlobDownload,
  ViewDef,
  MODE_OPTIONS,
} from "./types";

interface Props {
  aircraftName: string;
  view: ViewDef;
  sources: RenderSource[];
  viewIndex: number;
  viewCount: number;
  resolution: { width: number; height: number };
  fileBlobs: Map<string, Blob>;
  compositor: LiveryCompositor;
  mode: RenderMode;
  baseFallback: BaseFallback;
  hasBaseTextures: boolean;
  shadingModel: ShadingModel;
  highlightSheetIds?: number[];
  highlightLabel?: string | null;
  liveryVersion: number;
  liveryBlend: LiveryBlend;
  previewBg: "dark" | "light";
  onPreviewBgChange: (bg: "dark" | "light") => void;
  onModeChange: (m: RenderMode) => void;
  onBaseFallbackChange: (b: BaseFallback) => void;
  onPrevView: () => void;
  onNextView: () => void;
  onClose: () => void;
}

function isEditableTarget(target: EventTarget | null): boolean {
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

interface ContentBounds {
  x: number;
  y: number;
  w: number;
  h: number;
}

function measureCanvasBounds(canvas: HTMLCanvasElement, padRatio = 0.04): ContentBounds | null {
  const cw = canvas.width;
  const ch = canvas.height;
  if (cw === 0 || ch === 0) return null;

  const probeMax = 256;
  const scale = Math.min(1, probeMax / Math.max(cw, ch));
  const pw = Math.max(1, Math.round(cw * scale));
  const ph = Math.max(1, Math.round(ch * scale));

  const probe = document.createElement("canvas");
  probe.width = pw;
  probe.height = ph;
  const pctx = probe.getContext("2d", { willReadFrequently: true });
  if (!pctx) return null;
  pctx.drawImage(canvas, 0, 0, pw, ph);

  const { data } = pctx.getImageData(0, 0, pw, ph);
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

export default function InspectModal({
  aircraftName,
  view,
  sources,
  viewIndex,
  viewCount,
  resolution,
  fileBlobs,
  compositor,
  mode,
  baseFallback,
  hasBaseTextures,
  shadingModel,
  highlightSheetIds,
  highlightLabel,
  liveryVersion,
  liveryBlend,
  previewBg,
  onPreviewBgChange,
  onModeChange,
  onBaseFallbackChange,
  onPrevView,
  onNextView,
  onClose,
}: Props) {
  const stageRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const dragRef = useRef<{ x: number; y: number; tx: number; ty: number } | null>(null);
  const contentBoundsRef = useRef<ContentBounds | null>(null);

  const [viewState, setViewState] = useState({ zoom: 1, tx: 0, ty: 0 });
  const { zoom, tx, ty } = viewState;
  const [pixelated, setPixelated] = useState(true);
  const [rendering, setRendering] = useState(true);
  const [downloading, setDownloading] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const maxTex = compositor.getMaxTextureSize();
  const renderedW = Math.min(resolution.width, maxTex);
  const renderedH = Math.min(resolution.height, maxTex);
  const isClamped = renderedW < resolution.width || renderedH < resolution.height;

  const fitToStage = useCallback(
    (bounds?: ContentBounds | null) => {
      const stage = stageRef.current;
      if (!stage) return;
      const rect = stage.getBoundingClientRect();
      if (rect.width === 0 || rect.height === 0) return;

      const target = bounds ?? contentBoundsRef.current ?? {
        x: 0,
        y: 0,
        w: renderedW,
        h: renderedH,
      };

      const fit = Math.min(rect.width / target.w, rect.height / target.h) * 0.92;
      setViewState({
        zoom: fit,
        tx: (rect.width - target.w * fit) / 2 - target.x * fit,
        ty: (rect.height - target.h * fit) / 2 - target.y * fit,
      });
    },
    [renderedW, renderedH]
  );

  useEffect(() => {
    contentBoundsRef.current = null;
    fitToStage(null);
  }, [fitToStage, view.id]);

  useEffect(() => {
    let cancelled = false;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const texLimit = compositor.getMaxTextureSize();
    canvas.width = Math.min(resolution.width, texLimit);
    canvas.height = Math.min(resolution.height, texLimit);
    setRendering(true);
    setErr(null);

    compositor
      .renderViewToCanvas(
        view.id,
        sources,
        fileBlobs,
        canvas,
        mode,
        baseFallback,
        shadingModel,
        highlightSheetIds,
        liveryBlend
      )
      .then(() => {
        if (cancelled) return;
        const shouldAutoFit = contentBoundsRef.current === null;
        const bounds = measureCanvasBounds(canvas, 0.04);
        contentBoundsRef.current = bounds;
        if (shouldAutoFit && bounds) {
          fitToStage(bounds);
        }
      })
      .catch((e) => {
        if (!cancelled) setErr(e instanceof Error ? e.message : String(e));
      })
      .finally(() => {
        if (!cancelled) setRendering(false);
      });

    return () => {
      cancelled = true;
    };
  }, [
    view.id,
    sources,
    fileBlobs,
    compositor,
    mode,
    baseFallback,
    shadingModel,
    highlightSheetIds,
    liveryBlend,
    liveryVersion,
    resolution.width,
    resolution.height,
    fitToStage,
  ]);

  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const rect = stage.getBoundingClientRect();
      const cx = e.clientX - rect.left;
      const cy = e.clientY - rect.top;
      const factor = Math.exp(-e.deltaY * 0.0015);

      setViewState((prev) => {
        const nextZoom = Math.min(16, Math.max(0.05, prev.zoom * factor));
        return {
          zoom: nextZoom,
          tx: cx - ((cx - prev.tx) / prev.zoom) * nextZoom,
          ty: cy - ((cy - prev.ty) / prev.zoom) * nextZoom,
        };
      });
    };

    stage.addEventListener("wheel", onWheel, { passive: false });
    return () => stage.removeEventListener("wheel", onWheel);
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.altKey || e.ctrlKey || e.metaKey) return;
      if (e.key === "Escape") {
        onClose();
        return;
      }
      if (isEditableTarget(e.target)) return;
      if (e.key === "ArrowLeft" && viewCount > 1) {
        e.preventDefault();
        onPrevView();
      } else if (e.key === "ArrowRight" && viewCount > 1) {
        e.preventDefault();
        onNextView();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, onPrevView, onNextView, viewCount]);

  const handleDownload = async () => {
    const canvas = canvasRef.current;
    if (!canvas || rendering) return;
    setDownloading(true);
    setErr(null);
    try {
      const blob = await new Promise<Blob>((resolve, reject) => {
        canvas.toBlob(
          (b) => (b ? resolve(b) : reject(new Error("Failed to export PNG."))),
          "image/png"
        );
      });
      triggerBlobDownload(
        blob,
        makePreviewFilename(aircraftName, view.id, mode, canvas.width, canvas.height)
      );
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setDownloading(false);
    }
  };

  const handlePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    dragRef.current = { x: e.clientX, y: e.clientY, tx, ty };
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (!drag) return;
    setViewState((prev) => ({
      ...prev,
      tx: drag.tx + (e.clientX - drag.x),
      ty: drag.ty + (e.clientY - drag.y),
    }));
  };

  const handlePointerUp = () => {
    dragRef.current = null;
  };

  const zoomBy = (factor: number) => {
    const stage = stageRef.current;
    if (!stage) return;
    const rect = stage.getBoundingClientRect();
    const cx = rect.width / 2;
    const cy = rect.height / 2;
    setViewState((prev) => {
      const nextZoom = Math.min(16, Math.max(0.05, prev.zoom * factor));
      return {
        zoom: nextZoom,
        tx: cx - ((cx - prev.tx) / prev.zoom) * nextZoom,
        ty: cy - ((cy - prev.ty) / prev.zoom) * nextZoom,
      };
    });
  };

  return (
    <div className="modal-backdrop">
      <div className="modal-toolbar">
        <div className="modal-title">
          <div className="modal-nav">
            <button
              className="small"
              onClick={onPrevView}
              disabled={viewCount <= 1}
              title="Previous view (←)"
            >
              ←
            </button>
            <button
              className="small"
              onClick={onNextView}
              disabled={viewCount <= 1}
              title="Next view (→)"
            >
              →
            </button>
          </div>
          <strong>{view.label}</strong>
          <span className="pill">
            {viewIndex + 1} / {viewCount}
          </span>
          <span className="pill">
            {renderedW} × {renderedH}
            {isClamped ? " (clamped)" : ""}
          </span>
          <span className="pill">{Math.round(zoom * 100)}%</span>
          {highlightLabel && <span className="pill highlight">Highlighting: {highlightLabel}</span>}
          {rendering && <span className="pill warn">Rendering…</span>}
        </div>

        <div className="modal-controls">
          <div className="segmented">
            {MODE_OPTIONS.map((m) => {
              const unavailable =
                shadingModel === "unlit" && (m.id === "cel" || m.id === "smooth");
              return (
                <button
                  key={m.id}
                  className={mode === m.id ? "active" : ""}
                  disabled={unavailable}
                  title={
                    unavailable
                      ? "Re-export with Include Cel Shading Pass enabled to use shadows"
                      : undefined
                  }
                  onClick={() => onModeChange(m.id)}
                >
                  {m.label}
                </button>
              );
            })}
          </div>

          {hasBaseTextures && (
            <div className="segmented">
              <button
                className={baseFallback === "base" ? "active" : ""}
                onClick={() => onBaseFallbackChange("base")}
              >
                Base
              </button>
              <button
                className={baseFallback === "clay" ? "active" : ""}
                onClick={() => onBaseFallbackChange("clay")}
              >
                Clay
              </button>
            </div>
          )}
          <div className="segmented" title="Preview background backdrop">
            <button
              className={previewBg === "dark" ? "active" : ""}
              onClick={() => onPreviewBgChange("dark")}
            >
              Dark
            </button>
            <button
              className={previewBg === "light" ? "active" : ""}
              onClick={() => onPreviewBgChange("light")}
            >
              Light
            </button>
          </div>
          <label className="check-label">
            <input
              type="checkbox"
              checked={pixelated}
              onChange={(e) => setPixelated(e.target.checked)}
            />
            Crisp Pixels
          </label>
          <button onClick={() => zoomBy(1.35)} title="Zoom in">
            +
          </button>
          <button onClick={() => zoomBy(1 / 1.35)} title="Zoom out">
            −
          </button>
          <button onClick={() => fitToStage()}>Reset</button>
          <button onClick={handleDownload} disabled={rendering || downloading}>
            {downloading ? "Saving…" : "Download PNG"}
          </button>
          <button className="primary" onClick={onClose}>
            Close (Esc)
          </button>
        </div>
      </div>

      <div
        ref={stageRef}
        className={`modal-stage checker ${previewBg === "light" ? "checker-light" : ""}`}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerUp}
      >
        {err && <div className="error-banner floating">{err}</div>}
        <canvas
          ref={canvasRef}
          style={{
            transformOrigin: "0 0",
            transform: `translate3d(${tx}px, ${ty}px, 0) scale(${zoom})`,
            imageRendering: pixelated ? "pixelated" : "auto",
            willChange: "transform",
          }}
        />
      </div>
    </div>
  );
}