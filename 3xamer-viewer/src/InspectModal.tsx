import React, { useCallback, useEffect, useRef, useState } from "react";
import { ContentBounds, isEditableTarget, measureCanvasBounds } from "./canvasUtils";
import { LiveryCompositor } from "./glCompositor";
import { perfMark } from "./perf";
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
  const sourcesKey = sources.map((s) => s.key).join("|");

  const [viewState, setViewState] = useState({ zoom: 1, tx: 0, ty: 0 });
  const { zoom, tx, ty } = viewState;
  const [pixelated, setPixelated] = useState(true);
  const [rendering, setRendering] = useState(true);
  const [downloading, setDownloading] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const maxTex = compositor.getMaxTextureSize();
  const clampScale = Math.min(1, maxTex / Math.max(resolution.width, resolution.height));
  const renderedW = Math.max(1, Math.round(resolution.width * clampScale));
  const renderedH = Math.max(1, Math.round(resolution.height * clampScale));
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
  }, [fitToStage, view.id, sourcesKey]);

  useEffect(() => {
    let cancelled = false;
    let rafId = 0;
    const canvas = canvasRef.current;
    if (!canvas) return;

    const PREVIEW_MAX_DIM = 1600;
    const needsUpgrade = Math.max(renderedW, renderedH) > PREVIEW_MAX_DIM;
    const previewScale = needsUpgrade
      ? PREVIEW_MAX_DIM / Math.max(renderedW, renderedH)
      : 1;
    const previewW = Math.max(64, Math.round(renderedW * previewScale));
    const previewH = Math.max(64, Math.round(renderedH * previewScale));

    setRendering(true);
    setErr(null);
    const t0 = performance.now();

    const runFullRes = async () => {
      if (cancelled) return;
      if (canvas.width !== renderedW || canvas.height !== renderedH) {
        canvas.width = renderedW;
        canvas.height = renderedH;
      }
      await compositor.renderViewToCanvas(
        view.id,
        sources,
        fileBlobs,
        canvas,
        mode,
        baseFallback,
        shadingModel,
        highlightSheetIds,
        liveryBlend,
        resolution
      );
      if (cancelled) return;
      const bounds = measureCanvasBounds(canvas, 0.04);
      contentBoundsRef.current = bounds;
      if (bounds) fitToStage(bounds);
      perfMark("modal", view.id, performance.now() - t0);
    };

    (async () => {
      try {
        if (needsUpgrade) {
          canvas.width = previewW;
          canvas.height = previewH;
          await compositor.renderViewToCanvas(
            view.id,
            sources,
            fileBlobs,
            canvas,
            mode,
            baseFallback,
            shadingModel,
            highlightSheetIds,
            liveryBlend,
            resolution
          );
          if (cancelled) return;
          const previewBounds = measureCanvasBounds(canvas, 0.04);
          if (previewBounds) {
            const inv = 1 / previewScale;
            const scaledBounds: ContentBounds = {
              x: previewBounds.x * inv,
              y: previewBounds.y * inv,
              w: previewBounds.w * inv,
              h: previewBounds.h * inv,
            };
            contentBoundsRef.current = scaledBounds;
            fitToStage(scaledBounds);
          }
          await new Promise<void>((resolve) => {
            rafId = requestAnimationFrame(() => resolve());
          });
        }
        await runFullRes();
      } catch (e) {
        if (!cancelled) setErr(e instanceof Error ? e.message : String(e));
      } finally {
        if (!cancelled) setRendering(false);
      }
    })();

    return () => {
      cancelled = true;
      if (rafId) cancelAnimationFrame(rafId);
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
    resolution,
    renderedW,
    renderedH,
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
          {rendering && (
            <span className="pill warn pill-busy">
              <span className="spinner sm" aria-hidden="true" />
              Rendering…
            </span>
          )}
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
        className={`modal-stage checker ${previewBg === "light" ? "checker-light" : ""} ${
          rendering ? "is-rendering" : ""
        }`}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerUp}
      >
        {err && <div className="error-banner floating">{err}</div>}
        {rendering && (
          <div className="modal-loading-overlay" role="status" aria-live="polite">
            <div className="modal-loading-card">
              <span className="spinner xl" aria-hidden="true" />
              <div className="modal-loading-text">
                <strong>Rendering view…</strong>
                <span>
                  {renderedW} × {renderedH}
                  {isClamped ? " (clamped)" : ""}
                </span>
              </div>
            </div>
          </div>
        )}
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