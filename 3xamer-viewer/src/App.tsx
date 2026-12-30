import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import logoBanner from "../assets/3XAMER_BannerLogo.png";
import uploadIcon from "../assets/upload-simple.svg";
import downloadIcon from "../assets/download-simple.svg";
import zipIcon from "../assets/file-zip.svg";
import {
  ContentBounds,
  cropCanvasToBounds,
  isEditableTarget,
  measureCanvasBounds,
} from "./canvasUtils";
import { LiveryCompositor } from "./glCompositor";
import InspectModal from "./InspectModal";
import { perfMark, perfSetMeta } from "./perf";
import {
  AircraftManifest,
  AppMode,
  BaseFallback,
  buildDefaultCustomizationSelection,
  CustomizationNodeDef,
  getRenderSourcesForView,
  LiveryBlend,
  LiveryGroupDef,
  LoadedPackage,
  makePreviewFilename,
  RenderMode,
  resolveActiveLayerIds,
  safeSlug,
  ShadingModel,
  triggerBlobDownload,
  ViewDef,
  MODE_OPTIONS,
  getViewResolution,
} from "./types";
import {
  exportUpdatedPackage,
  loadAndValidatePackage,
  sanitizeLiveryGroups,
} from "./zipLoader";

const THUMB_MAX_DIM = 640;
// Bump to 2048 if you want sharper overview side cards on high-DPI monitors.
const HERO_WIDE_MAX_DIM = 1600;
const LIVERY_BLEND: LiveryBlend = "replace";
const VIEWER_VERSION = "2.0";

const HERO_VIEW_ORDER = ["left", "top", "right", "bottom"] as const;
const STRIP_VIEW_ORDER = [
  "front",
  "rear",
  "iso_front_top_left",
  "iso_front_top_right",
  "iso_rear_bottom_left",
  "iso_rear_bottom_right",
] as const;

type HighlightTarget =
  | { type: "sheet"; id: number; label: string }
  | { type: "group"; id: string; label: string }
  | null;

function stripViewSuffix(label: string): string {
  return label.replace(/\s*\((?:ortho|iso)\)\s*$/i, "").trim();
}

function nextGroupId(existing: LiveryGroupDef[]): string {
  const taken = new Set(existing.map((g) => g.id));
  let n = existing.length + 1;
  while (taken.has(`group_${n}`)) n++;
  return `group_${n}`;
}

export default function App() {
  const compositorRef = useRef<LiveryCompositor | null>(null);
  const sidebarRef = useRef<HTMLElement | null>(null);
  const cardCanvasRefs = useRef<Record<string, HTMLCanvasElement | null>>({});
  const cardRefs = useRef<Record<string, HTMLDivElement | null>>({});
  const cardOpenBtnRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const cropBoundsRef = useRef<Map<string, ContentBounds | null>>(new Map());
  const lastViewSigRef = useRef<Map<string, string>>(new Map());

  const [pkg, setPkg] = useState<LoadedPackage | null>(null);
  const [pkgVersion, setPkgVersion] = useState(0);
  const [appMode, setAppMode] = useState<AppMode>("preview");
  const [maxTexSize, setMaxTexSize] = useState<number>(4096);
  const [error, setError] = useState<string | null>(null);
  const [busyText, setBusyText] = useState<string | null>(null);
  const [savingZip, setSavingZip] = useState(false);
  const [downloadingViewId, setDownloadingViewId] = useState<string | null>(null);
  const [dragOverZip, setDragOverZip] = useState(false);

  const [loadedSheets, setLoadedSheets] = useState<Record<number, string>>({});
  const [loadedGroups, setLoadedGroups] = useState<Record<string, string>>({});
  const [liveryGroups, setLiveryGroups] = useState<LiveryGroupDef[]>([]);
  const [customSelection, setCustomSelection] = useState<Record<string, string>>({});
  const [manifestName, setManifestName] = useState("");
  const [newGroupName, setNewGroupName] = useState("");
  const [configDirty, setConfigDirty] = useState(false);
  const [highlightTarget, setHighlightTarget] = useState<HighlightTarget>(null);
  const [showUnassigned, setShowUnassigned] = useState(false);
  const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>({});
  const [configTab, setConfigTab] = useState<"groups" | "assign">("groups");
  const [expandedConfigGroups, setExpandedConfigGroups] = useState<Record<string, boolean>>({});
  const [assignQuery, setAssignQuery] = useState("");
  const [assignFilter, setAssignFilter] = useState<string>("all");
  const [selectedSheetIds, setSelectedSheetIds] = useState<Set<number>>(() => new Set());
  const [bulkTargetGroupId, setBulkTargetGroupId] = useState("");

  const [readyViews, setReadyViews] = useState<Record<string, boolean>>({});
  const [renderingViews, setRenderingViews] = useState<Record<string, boolean>>({});
  const [mode, setMode] = useState<RenderMode>("flat");
  const [baseFallback, setBaseFallback] = useState<BaseFallback>("base");
  const [liveryVersion, setLiveryVersion] = useState(0);
  const [activeView, setActiveView] = useState<ViewDef | null>(null);
  const [selectedViewId, setSelectedViewId] = useState<string | null>(null);

  const [previewBg, setPreviewBg] = useState<"dark" | "light">(() => {
    try {
      return window.localStorage.getItem("3xamer_preview_bg") === "light" ? "light" : "dark";
    } catch {
      return "dark";
    }
  });

  useEffect(() => {
    try {
      window.localStorage.setItem("3xamer_preview_bg", previewBg);
    } catch {
      // ignore storage errors in restricted contexts
    }
  }, [previewBg]);

  const shadingModel: ShadingModel =
    pkg?.manifest.shading_model === "unlit"
      ? "unlit"
      : pkg?.manifest.shading_model === "direct_lambert"
      ? "direct_lambert"
      : "legacy_ao";
  const effectiveBaseFallback: BaseFallback = pkg?.hasBaseTextures ? baseFallback : "clay";
  const currentAircraftName = pkg ? manifestName.trim() || pkg.manifest.aircraft_name : "";

  const customization = pkg?.manifest.customization;
  const activeLayerIds = useMemo(
    () => resolveActiveLayerIds(customization, customSelection),
    [customization, customSelection]
  );
  const activeLayerIdsKey = activeLayerIds.join("|");

  const activeViewSources = useMemo(() => {
    if (!pkg || !activeView) return [];
    return getRenderSourcesForView(pkg.manifest, activeView, activeLayerIds);
  }, [pkg, activeView, activeLayerIds]);

  const [thumbUrls, setThumbUrls] = useState<Record<string, string>>({});

  useEffect(() => {
    if (!pkg) {
      setThumbUrls({});
      return;
    }
    const created: Record<string, string> = {};
    for (const v of pkg.manifest.views) {
      if (!v.thumb) continue;
      const blob = pkg.fileBlobs.get(v.thumb);
      if (blob) created[v.id] = URL.createObjectURL(blob);
    }
    setThumbUrls(created);
    return () => {
      for (const url of Object.values(created)) {
        URL.revokeObjectURL(url);
      }
    };
  }, [pkg]);

  const orderedViews = useMemo(() => {
    if (!pkg) {
      return {
        hero: [] as ViewDef[],
        strip: [] as ViewDef[],
        extra: [] as ViewDef[],
        all: [] as ViewDef[],
      };
    }
    const byId = new Map(pkg.manifest.views.map((v) => [v.id, v]));
    const hero: ViewDef[] = [];
    const strip: ViewDef[] = [];
    const used = new Set<string>();

    for (const id of HERO_VIEW_ORDER) {
      const v = byId.get(id);
      if (v) {
        hero.push(v);
        used.add(id);
      }
    }
    for (const id of STRIP_VIEW_ORDER) {
      const v = byId.get(id);
      if (v) {
        strip.push(v);
        used.add(id);
      }
    }
    const extra = pkg.manifest.views.filter((v) => !used.has(v.id));
    return { hero, strip, extra, all: [...hero, ...strip, ...extra] };
  }, [pkg]);

  const sheetToGroup = useMemo(() => {
    const map = new Map<number, LiveryGroupDef>();
    for (const g of liveryGroups) {
      for (const sId of g.sheet_ids) {
        map.set(sId, g);
      }
    }
    return map;
  }, [liveryGroups]);

  const sheetNameById = useMemo(() => {
    const map = new Map<number, string>();
    if (pkg) {
      for (const s of pkg.manifest.uv_sheets) {
        map.set(s.sheet_id, s.name);
      }
    }
    return map;
  }, [pkg]);

  const unassignedSheets = useMemo(() => {
    if (!pkg) return [];
    return pkg.manifest.uv_sheets.filter((s) => !sheetToGroup.has(s.sheet_id));
  }, [pkg, sheetToGroup]);

  const filteredSheets = useMemo(() => {
    if (!pkg) return [];
    const q = assignQuery.trim().toLowerCase();
    return pkg.manifest.uv_sheets.filter((s) => {
      const grp = sheetToGroup.get(s.sheet_id);
      if (assignFilter === "unassigned" && grp) return false;
      if (assignFilter !== "all" && assignFilter !== "unassigned" && grp?.id !== assignFilter) {
        return false;
      }
      if (!q) return true;
      return (
        s.name.toLowerCase().includes(q) ||
        String(s.sheet_id).includes(q) ||
        (grp?.label.toLowerCase().includes(q) ?? false)
      );
    });
  }, [pkg, sheetToGroup, assignQuery, assignFilter]);

  const highlightSheetIds = useMemo<number[] | undefined>(() => {
    if (appMode !== "config" || !highlightTarget) return undefined;
    if (highlightTarget.type === "sheet") return [highlightTarget.id];
    const grp = liveryGroups.find((g) => g.id === highlightTarget.id);
    if (!grp || grp.sheet_ids.length === 0) return undefined;
    return grp.sheet_ids;
  }, [appMode, highlightTarget, liveryGroups]);

  useEffect(() => {
    try {
      const comp = new LiveryCompositor(() => {
        setError(
          "WebGL2 context was lost (likely out of GPU memory). Reload the page and try a lower resolution if this repeats."
        );
      });
      compositorRef.current = comp;
      setMaxTexSize(comp.getMaxTextureSize());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
    return () => {
      compositorRef.current?.dispose();
      compositorRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (activeView) {
      setSelectedViewId(activeView.id);
    }
  }, [activeView]);

  useEffect(() => {
    if (!pkg || activeView) return;

    const getNextGridViewId = (currentId: string | null, key: string): string | null => {
      const all = orderedViews.all;
      if (all.length === 0) return null;

      const currentIdx = currentId ? all.findIndex((v) => v.id === currentId) : -1;
      if (currentIdx === -1) return all[0].id;

      if (key === "ArrowRight") {
        return all[(currentIdx + 1) % all.length].id;
      }
      if (key === "ArrowLeft") {
        return all[(currentIdx - 1 + all.length) % all.length].id;
      }

      const hero = orderedViews.hero;
      const strip = orderedViews.strip;
      const heroIdx = hero.findIndex((v) => v.id === currentId);
      const stripIdx = strip.findIndex((v) => v.id === currentId);

      if (key === "ArrowDown") {
        if (heroIdx === 0 && hero[2]) return hero[2].id;
        if (heroIdx === 1 && hero[3]) return hero[3].id;
        if (heroIdx === 2 && strip[0]) return strip[0].id;
        if (heroIdx === 3 && strip[strip.length - 1]) {
          return strip[strip.length - 1].id;
        }
        return null;
      }

      if (key === "ArrowUp") {
        if (heroIdx === 2 && hero[0]) return hero[0].id;
        if (heroIdx === 3 && hero[1]) return hero[1].id;
        if (stripIdx !== -1) {
          return stripIdx >= Math.max(1, strip.length - 2)
            ? hero[3]?.id ?? hero[1]?.id ?? null
            : hero[2]?.id ?? hero[0]?.id ?? null;
        }
        return null;
      }

      return null;
    };

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.altKey || e.ctrlKey || e.metaKey) return;
      if (
        e.key !== "ArrowLeft" &&
        e.key !== "ArrowRight" &&
        e.key !== "ArrowUp" &&
        e.key !== "ArrowDown"
      ) {
        return;
      }
      if (isEditableTarget(e.target)) return;

      const insideSidebar = e.target instanceof Node && sidebarRef.current?.contains(e.target);
      if (insideSidebar && (e.key === "ArrowUp" || e.key === "ArrowDown")) return;

      const nextId = getNextGridViewId(selectedViewId, e.key);
      if (!nextId) return;
      e.preventDefault();
      setSelectedViewId(nextId);
      cardOpenBtnRefs.current[nextId]?.focus({ preventScroll: true });
      cardRefs.current[nextId]?.scrollIntoView({ block: "nearest", inline: "nearest" });
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [pkg, activeView, orderedViews, selectedViewId]);

  const handlePrevView = useCallback(() => {
    setActiveView((current) => {
      if (!current || orderedViews.all.length <= 1) return current;
      const idx = orderedViews.all.findIndex((v) => v.id === current.id);
      const nextIdx =
        idx === -1 ? 0 : (idx - 1 + orderedViews.all.length) % orderedViews.all.length;
      return orderedViews.all[nextIdx];
    });
  }, [orderedViews.all]);

  const handleNextView = useCallback(() => {
    setActiveView((current) => {
      if (!current || orderedViews.all.length <= 1) return current;
      const idx = orderedViews.all.findIndex((v) => v.id === current.id);
      const nextIdx = idx === -1 ? 0 : (idx + 1) % orderedViews.all.length;
      return orderedViews.all[nextIdx];
    });
  }, [orderedViews.all]);

  const isModalOpen = activeView !== null;
  const isModalOpenRef = useRef(isModalOpen);
  const gridDirtyRef = useRef(false);
  const [gridTick, setGridTick] = useState(0);

  useEffect(() => {
    isModalOpenRef.current = isModalOpen;
    if (!isModalOpen && gridDirtyRef.current) {
      gridDirtyRef.current = false;
      setGridTick((t) => t + 1);
    }
  }, [isModalOpen]);

  useEffect(() => {
    const comp = compositorRef.current;
    if (!pkg || !comp) return;
    if (isModalOpenRef.current) {
      gridDirtyRef.current = true;
      return;
    }

    let cancelled = false;
    const heroCap = Math.min(maxTexSize, HERO_WIDE_MAX_DIM);
    const hlKey = highlightSheetIds ? [...highlightSheetIds].sort((a, b) => a - b).join(",") : "";

    // Mark all views whose signature changed as rendering right away
    const pending: Record<string, boolean> = {};
    for (const view of orderedViews.all) {
      const viewRes = getViewResolution(pkg.manifest, view);
      const isHeroWide = view.id === "left" || view.id === "right";
      const cap = isHeroWide ? heroCap : THUMB_MAX_DIM;
      const scale = Math.min(1, cap / Math.max(viewRes.width, viewRes.height));
      const targetW = Math.max(64, Math.round(viewRes.width * scale));
      const targetH = Math.max(64, Math.round(viewRes.height * scale));
      const sources = getRenderSourcesForView(pkg.manifest, view, activeLayerIds);
      const viewSourcesKey = sources.map((s) => s.key).join("|");
      const sig = `${pkgVersion}|${targetW}x${targetH}|${mode}|${effectiveBaseFallback}|${shadingModel}|${liveryVersion}|${hlKey}|${viewSourcesKey}`;
      if (lastViewSigRef.current.get(view.id) !== sig) {
        pending[view.id] = true;
      }
    }
    if (Object.keys(pending).length > 0) {
      setRenderingViews(pending);
    }

    (async () => {
      const tGrid = performance.now();
      let renderedAny = false;
      try {
        for (const view of orderedViews.all) {
          if (cancelled) break;
          const canvas = cardCanvasRefs.current[view.id];
          if (!canvas) continue;

          const viewRes = getViewResolution(pkg.manifest, view);
          const isHeroWide = view.id === "left" || view.id === "right";
          const cap = isHeroWide ? heroCap : THUMB_MAX_DIM;
          const scale = Math.min(1, cap / Math.max(viewRes.width, viewRes.height));
          const targetW = Math.max(64, Math.round(viewRes.width * scale));
          const targetH = Math.max(64, Math.round(viewRes.height * scale));

          const sources = getRenderSourcesForView(pkg.manifest, view, activeLayerIds);
          const viewSourcesKey = sources.map((s) => s.key).join("|");
          const sig = `${pkgVersion}|${targetW}x${targetH}|${mode}|${effectiveBaseFallback}|${shadingModel}|${liveryVersion}|${hlKey}|${viewSourcesKey}`;

          if (lastViewSigRef.current.get(view.id) === sig) {
            continue;
          }

          if (!renderedAny) {
            renderedAny = true;
            setBusyText(highlightSheetIds ? "Highlighting…" : "Updating previews…");
          }

          if (canvas.width !== targetW || canvas.height !== targetH) {
            canvas.width = targetW;
            canvas.height = targetH;
          }

          await comp.renderViewToCanvas(
            view.id,
            sources,
            pkg.fileBlobs,
            canvas,
            mode,
            effectiveBaseFallback,
            shadingModel,
            highlightSheetIds,
            LIVERY_BLEND,
            viewRes,
            () => cancelled
          );
          if (cancelled) break;

          if (isHeroWide) {
            const bKey = `${pkgVersion}:${view.id}:${targetW}x${targetH}:${viewSourcesKey}`;
            let bounds = cropBoundsRef.current.get(bKey);
            if (bounds === undefined) {
              const tCrop = performance.now();
              bounds = measureCanvasBounds(canvas, 0.06);
              cropBoundsRef.current.set(bKey, bounds);
              perfMark("crop", view.id, performance.now() - tCrop);
            }
            if (bounds) cropCanvasToBounds(canvas, bounds);
          }

          lastViewSigRef.current.set(view.id, sig);
          if (!cancelled) {
            setReadyViews((prev) => (prev[view.id] ? prev : { ...prev, [view.id]: true }));
            setRenderingViews((prev) => {
              if (!prev[view.id]) return prev;
              const copy = { ...prev };
              delete copy[view.id];
              return copy;
            });
          }
        }
        if (!cancelled && renderedAny) {
          perfMark("grid", "render-all-views", performance.now() - tGrid);
        }
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : String(e));
      } finally {
        if (!cancelled) {
          setRenderingViews({});
          if (renderedAny) setBusyText(null);
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [
    pkgVersion,
    mode,
    effectiveBaseFallback,
    shadingModel,
    liveryVersion,
    highlightSheetIds,
    activeLayerIdsKey,
    gridTick,
  ]);

  const handleZipFile = async (file: File) => {
    setError(null);
    setBusyText("Validating package…");
    const tZip = performance.now();
    try {
      const validated = await loadAndValidatePackage(file);
      perfMark("zip", "total-load", performance.now() - tZip);
      perfSetMeta({
        aircraftName: validated.manifest.aircraft_name,
        schemaVersion: validated.manifest.schema_version,
        resolution: validated.manifest.resolution,
        viewCount: validated.manifest.views.length,
        sheetCount: validated.manifest.uv_sheets.length,
        layerCount: Object.keys(validated.manifest.customization?.layers ?? {}).length,
        shadingModel: validated.manifest.shading_model ?? "legacy_ao",
        hasBaseTextures: validated.hasBaseTextures,
        hasDepthTextures: validated.hasDepthTextures,
        checksumStatus: validated.checksumStatus,
        sourceFormat: validated.sourceFormat,
        aspectMode: validated.manifest.aspect_mode ?? "square",
      });
      compositorRef.current?.clearAllLiveries();
      compositorRef.current?.clearViewCache();
      cropBoundsRef.current.clear();
      lastViewSigRef.current.clear();
      setReadyViews({});
      setRenderingViews({});
      setLoadedSheets({});
      setLoadedGroups({});
      setHighlightTarget(null);
      setExpandedGroups({});
      setExpandedConfigGroups({});
      setConfigTab("groups");
      setAssignQuery("");
      setAssignFilter("all");
      setSelectedSheetIds(new Set());
      setBulkTargetGroupId("");
      setActiveView(null);
      setSelectedViewId(
        validated.manifest.views.find((v) => v.id === "left")?.id ??
          validated.manifest.views[0]?.id ??
          null
      );
      setManifestName(validated.manifest.aircraft_name);
      setLiveryGroups(validated.manifest.livery_groups ?? []);
      setCustomSelection(buildDefaultCustomizationSelection(validated.manifest.customization));
      setConfigDirty(false);
      setShowUnassigned((validated.manifest.livery_groups?.length ?? 0) === 0);
      setBaseFallback(validated.hasBaseTextures ? "base" : "clay");
      setMode(validated.manifest.shading_model === "unlit" ? "flat" : "cel");
      setPkg(validated);
      setPkgVersion((v) => v + 1);
      setLiveryVersion((v) => v + 1);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyText(null);
    }
  };

  // --- Preview mode livery handlers ---
  const handleLiveryUploadSheet = async (sheetId: number, file: File) => {
    const comp = compositorRef.current;
    if (!pkg || !comp) return;
    setError(null);
    try {
      await comp.setLiverySheet(sheetId, file, pkg.manifest.uv_mode);
      setLoadedSheets((prev) => ({ ...prev, [sheetId]: file.name }));
      setLiveryVersion((v) => v + 1);
    } catch (e) {
      setError(
        `Failed to load image "${file.name}": ${e instanceof Error ? e.message : String(e)}`
      );
    }
  };

  const handleClearSheet = (sheetId: number) => {
    compositorRef.current?.clearLiverySheet(sheetId);
    setLoadedSheets((prev) => {
      const copy = { ...prev };
      delete copy[sheetId];
      return copy;
    });
    setLiveryVersion((v) => v + 1);
  };

  const handleLiveryUploadGroup = async (group: LiveryGroupDef, file: File) => {
    const comp = compositorRef.current;
    if (!pkg || !comp || group.sheet_ids.length === 0) return;
    setError(null);
    try {
      await comp.setLiverySheets(group.sheet_ids, file, pkg.manifest.uv_mode);
      setLoadedGroups((prev) => ({ ...prev, [group.id]: file.name }));
      setLoadedSheets((prev) => {
        const copy = { ...prev };
        for (const id of group.sheet_ids) copy[id] = file.name;
        return copy;
      });
      setLiveryVersion((v) => v + 1);
    } catch (e) {
      setError(
        `Failed to load image "${file.name}": ${e instanceof Error ? e.message : String(e)}`
      );
    }
  };

  const handleClearGroup = (group: LiveryGroupDef) => {
    compositorRef.current?.clearLiverySheets(group.sheet_ids);
    setLoadedGroups((prev) => {
      const copy = { ...prev };
      delete copy[group.id];
      return copy;
    });
    setLoadedSheets((prev) => {
      const copy = { ...prev };
      for (const id of group.sheet_ids) delete copy[id];
      return copy;
    });
    setLiveryVersion((v) => v + 1);
  };

  const handleClearAllLiveries = () => {
    compositorRef.current?.clearAllLiveries();
    setLoadedSheets({});
    setLoadedGroups({});
    setLiveryVersion((v) => v + 1);
  };

  // --- Config Editor handlers ---
  const handleAddGroup = () => {
    const trimmed = newGroupName.trim();
    const label = trimmed || `Group ${liveryGroups.length + 1}`;
    const id = nextGroupId(liveryGroups);
    setLiveryGroups((prev) => [...prev, { id, label, sheet_ids: [] }]);
    setNewGroupName("");
    setConfigDirty(true);
  };

  const handleRenameGroup = (groupId: string, label: string) => {
    setLiveryGroups((prev) => prev.map((g) => (g.id === groupId ? { ...g, label } : g)));
    setHighlightTarget((prev) =>
      prev?.type === "group" && prev.id === groupId ? { ...prev, label } : prev
    );
    setConfigDirty(true);
  };

  const handleDeleteGroup = (groupId: string) => {
    const target = liveryGroups.find((g) => g.id === groupId);
    const hadLoadedLivery = Boolean(
      target && target.sheet_ids.some((id) => id in loadedSheets)
    );
    if (target && hadLoadedLivery) {
      compositorRef.current?.clearLiverySheets(target.sheet_ids);
      setLoadedSheets((prev) => {
        const copy = { ...prev };
        for (const id of target.sheet_ids) delete copy[id];
        return copy;
      });
      setLiveryVersion((v) => v + 1);
    }
    setLiveryGroups((prev) => prev.filter((g) => g.id !== groupId));
    setLoadedGroups((prev) => {
      const copy = { ...prev };
      delete copy[groupId];
      return copy;
    });
    if (highlightTarget?.type === "group" && highlightTarget.id === groupId) {
      setHighlightTarget(null);
    }
    setConfigDirty(true);
  };

  const handleAssignSheetToGroup = (sheetId: number, targetGroupId: string) => {
    const hadLoadedLivery = sheetId in loadedSheets;
    if (hadLoadedLivery) {
      compositorRef.current?.clearLiverySheet(sheetId);
      setLoadedSheets((prev) => {
        const copy = { ...prev };
        delete copy[sheetId];
        return copy;
      });
    }
    const oldGroup = sheetToGroup.get(sheetId);
    if (oldGroup && oldGroup.id !== targetGroupId && oldGroup.sheet_ids.length === 1) {
      setLoadedGroups((prev) => {
        const copy = { ...prev };
        delete copy[oldGroup.id];
        return copy;
      });
    }
    setLiveryGroups((prev) =>
      prev.map((g) => {
        const without = g.sheet_ids.filter((id) => id !== sheetId);
        if (g.id === targetGroupId) {
          return { ...g, sheet_ids: [...without, sheetId].sort((a, b) => a - b) };
        }
        return { ...g, sheet_ids: without };
      })
    );
    if (hadLoadedLivery) {
      setLiveryVersion((v) => v + 1);
    }
    setConfigDirty(true);
  };

  const handleBulkAssignSheets = (targetGroupId: string) => {
    if (selectedSheetIds.size === 0) return;
    const ids = Array.from(selectedSheetIds);
    const idSet = new Set(ids);
    const hadLoadedLivery = ids.some((id) => id in loadedSheets);
    if (hadLoadedLivery) {
      compositorRef.current?.clearLiverySheets(ids);
      setLoadedSheets((prev) => {
        const copy = { ...prev };
        for (const id of ids) delete copy[id];
        return copy;
      });
    }
    setLiveryGroups((prev) =>
      prev.map((g) => {
        const without = g.sheet_ids.filter((id) => !idSet.has(id));
        if (g.id === targetGroupId) {
          return {
            ...g,
            sheet_ids: Array.from(new Set([...without, ...ids])).sort((a, b) => a - b),
          };
        }
        return { ...g, sheet_ids: without };
      })
    );
    setSelectedSheetIds(new Set());
    if (hadLoadedLivery) setLiveryVersion((v) => v + 1);
    setConfigDirty(true);
  };

  const toggleSheetSelected = (sheetId: number) => {
    setSelectedSheetIds((prev) => {
      const next = new Set(prev);
      if (next.has(sheetId)) next.delete(sheetId);
      else next.add(sheetId);
      return next;
    });
  };

  const handleToggleSelectAllVisible = () => {
    const visibleIds = filteredSheets.map((s) => s.sheet_id);
    const allSelected =
      visibleIds.length > 0 && visibleIds.every((id) => selectedSheetIds.has(id));
    setSelectedSheetIds((prev) => {
      const next = new Set(prev);
      if (allSelected) {
        for (const id of visibleIds) next.delete(id);
      } else {
        for (const id of visibleIds) next.add(id);
      }
      return next;
    });
  };

  const buildUpdatedManifest = (): AircraftManifest => {
    if (!pkg) throw new Error("No package loaded.");
    return {
      ...pkg.manifest,
      aircraft_name: manifestName.trim() || pkg.manifest.aircraft_name,
      livery_groups: liveryGroups,
    };
  };

  const handleDownloadManifestJson = () => {
    if (!pkg) return;
    const manifest = buildUpdatedManifest();
    const blob = new Blob([JSON.stringify(manifest, null, 2)], {
      type: "application/json",
    });
    triggerBlobDownload(blob, `${safeSlug(manifest.aircraft_name)}_manifest.json`);
    setConfigDirty(false);
  };

  const handleDownloadUpdatedPackage = async () => {
    if (!pkg || savingZip) return;
    setError(null);
    setSavingZip(true);
    try {
      const manifest = buildUpdatedManifest();
      const outBlob = await exportUpdatedPackage(
        pkg.sourceFormat,
        manifest,
        pkg.fileBlobs,
        pkg.fileHashes
      );
      const ext = pkg.sourceFormat === "3xamer" ? ".3xamer" : ".zip";
      const nameChanged = manifest.aircraft_name !== pkg.manifest.aircraft_name;
      const baseName = nameChanged
        ? safeSlug(manifest.aircraft_name)
        : pkg.fileName.replace(/(_grouped)?\.(3xamer|zip)$/i, "");
      const outFileName = `${baseName}_grouped${ext}`;
      triggerBlobDownload(outBlob, outFileName);
      setPkg({ ...pkg, manifest, fileName: outFileName });
      setManifestName(manifest.aircraft_name);
      setConfigDirty(false);
    } catch (e) {
      setError(`Failed to save package: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setSavingZip(false);
    }
  };

  const handleImportManifestJson = async (file: File) => {
    if (!pkg) return;
    setError(null);
    try {
      const parsed = JSON.parse(await file.text()) as Record<string, unknown>;
      const validIds = new Set(pkg.manifest.uv_sheets.map((s) => s.sheet_id));
      const importedGroups = sanitizeLiveryGroups(parsed.livery_groups, validIds);
      setLiveryGroups(importedGroups);
      if (typeof parsed.aircraft_name === "string" && parsed.aircraft_name.trim()) {
        setManifestName(parsed.aircraft_name.trim());
      }
      compositorRef.current?.clearAllLiveries();
      setLoadedSheets({});
      setLiveryVersion((v) => v + 1);
      setLoadedGroups({});
      setHighlightTarget(null);
      setConfigDirty(true);
    } catch {
      setError(`Failed to import "${file.name}": invalid JSON or manifest format.`);
    }
  };

  const handleDownloadView = async (view: ViewDef) => {
    const comp = compositorRef.current;
    if (!pkg || !comp || downloadingViewId) return;
    setError(null);
    setDownloadingViewId(view.id);
    try {
      const viewRes = getViewResolution(pkg.manifest, view);
      const clampScale = Math.min(1, maxTexSize / Math.max(viewRes.width, viewRes.height));
      const outW = Math.max(1, Math.round(viewRes.width * clampScale));
      const outH = Math.max(1, Math.round(viewRes.height * clampScale));
      const sources = getRenderSourcesForView(pkg.manifest, view, activeLayerIds);
      const blob = await comp.renderViewToBlob(
        view.id,
        sources,
        pkg.fileBlobs,
        outW,
        outH,
        mode,
        effectiveBaseFallback,
        shadingModel,
        highlightSheetIds,
        LIVERY_BLEND,
        viewRes
      );
      triggerBlobDownload(
        blob,
        makePreviewFilename(currentAircraftName, view.id, mode, outW, outH)
      );
    } catch (e) {
      setError(`Download failed: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setDownloadingViewId(null);
    }
  };

  const renderCustomizationNode = (
    node: CustomizationNodeDef,
    depth = 0
  ): ReactNode => {
    if (!node.options || node.options.length === 0) return null;
    const chosenId =
      customSelection[node.id] ?? node.default_option_id ?? node.options[0].id;
    const chosen =
      node.options.find((o) => o.id === chosenId) ?? node.options[0];
    const hasShared = Boolean(
      node.shared_layer_ids && node.shared_layer_ids.length > 0
    );

    return (
      <div
        key={node.id}
        className={`cust-tree-node ${depth === 0 ? "is-root" : "is-child"}`}
      >
        <div className={`cust-head ${depth === 0 ? "is-root-head" : "is-child-head"}`}>
          <span className="cust-label">
            <span className="cust-chevron" aria-hidden="true">▾</span>
            {node.label}
          </span>
          {hasShared && <span className="cust-badge">+ shared</span>}
        </div>

        <div className="cust-options">
          {node.options.map((opt) => {
            const isActive = opt.id === chosen.id;
            const hasSub = Boolean(opt.options && opt.options.length > 0);
            return (
              <button
                key={opt.id}
                type="button"
                className={`small ${isActive ? "active" : ""} ${
                  opt.empty ? "is-empty" : ""
                } ${hasSub ? "has-sub" : ""}`}
                title={opt.empty ? `${opt.label} (no meshes exported)` : opt.label}
                onClick={() =>
                  setCustomSelection((prev) => ({
                    ...prev,
                    [node.id]: opt.id,
                  }))
                }
              >
                {opt.label}
                {hasSub && <span className="cust-branch-dot" aria-hidden="true">›</span>}
              </button>
            );
          })}
        </div>

        {chosen.empty && (
          <div className="cust-empty-note">Empty variant (no meshes)</div>
        )}

        {chosen.options && chosen.options.length > 0 && (
          <div className="cust-tree-children">
            {renderCustomizationNode(chosen, depth + 1)}
          </div>
        )}
      </div>
    );
  };

  const renderPreviewCard = (view: ViewDef, variant: "hero-wide" | "hero-side" | "strip") => {
    const isSelected = selectedViewId === view.id;
    const isRendering = Boolean(renderingViews[view.id]) || !readyViews[view.id];
    return (
      <div
        key={view.id}
        ref={(el) => {
          cardRefs.current[view.id] = el;
        }}
        className={`preview-card ${variant} ${isSelected ? "selected" : ""}`}
      >
        <button
          ref={(el) => {
            cardOpenBtnRefs.current[view.id] = el;
          }}
          type="button"
          className="preview-open"
          onFocus={() => setSelectedViewId(view.id)}
          onClick={() => {
            setSelectedViewId(view.id);
            setActiveView(view);
          }}
          title="Click or press Enter to inspect at full resolution"
        >
          <div
            className={`preview-img checker ${previewBg === "light" ? "checker-light" : ""} ${
              isRendering ? "is-rendering" : ""
            }`}
          >
            <canvas
              ref={(el) => {
                cardCanvasRefs.current[view.id] = el;
              }}
              style={{ display: readyViews[view.id] ? "block" : "none" }}
            />
            {!readyViews[view.id] && thumbUrls[view.id] && (
              <img src={thumbUrls[view.id]} alt={view.label} />
            )}
            {isRendering && (
              <div className="preview-loading-overlay" aria-label="Rendering preview">
                <span className="spinner lg" aria-hidden="true" />
              </div>
            )}
          </div>
        </button>
        <div className="preview-label">
          <div className="preview-label-text">
            <span title={view.label}>{stripViewSuffix(view.label)}</span>
            <span className="tag">{view.category}</span>
          </div>
          <button
            type="button"
            className="btn small"
            disabled={downloadingViewId !== null}
            onClick={() => handleDownloadView(view)}
            title="Download full-resolution PNG"
          >
            <img src={downloadIcon} alt="" className="ui-icon" />
            {downloadingViewId === view.id ? "…" : "PNG"}
          </button>
        </div>
      </div>
    );
  };

  const hasLoadedAnyLivery = Object.keys(loadedSheets).length > 0;
  const exceedsGpuMax =
    pkg !== null &&
    pkg.manifest.views.some((v) => {
      const r = getViewResolution(pkg.manifest, v);
      return r.width > maxTexSize || r.height > maxTexSize;
    });
  const activeViewIndex = activeView
    ? Math.max(
        0,
        orderedViews.all.findIndex((v) => v.id === activeView.id)
      )
    : 0;

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-left">
          <div className="brand">
            <img
              src={logoBanner}
              alt="3XAMER Viewer — WebGL2 ST-map viewer for SALTAIRE"
              className="nav-logo"
            />
            <span className="version-badge">v{VIEWER_VERSION}</span>
          </div>
          {pkg && (
            <div className="segmented mode-switch">
              <button
                className={appMode === "preview" ? "active" : ""}
                onClick={() => setAppMode("preview")}
              >
                Preview
              </button>
              <button
                className={appMode === "config" ? "active" : ""}
                onClick={() => setAppMode("config")}
              >
                Config Editor{configDirty ? " *" : ""}
              </button>
            </div>
          )}
        </div>

        <div className="topbar-actions">
          {pkg && (
            <>
              <div className="control-group">
                <span className="control-label">View Mode</span>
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
                        onClick={() => setMode(m.id)}
                      >
                        {m.label}
                      </button>
                    );
                  })}
                </div>
              </div>
              {pkg.hasBaseTextures && (
                <div className="control-group" title="Fallback for unloaded UV slots">
                  <span className="control-label">Base Paint</span>
                  <div className="segmented">
                    <button
                      className={baseFallback === "base" ? "active" : ""}
                      onClick={() => setBaseFallback("base")}
                    >
                      Base
                    </button>
                    <button
                      className={baseFallback === "clay" ? "active" : ""}
                      onClick={() => setBaseFallback("clay")}
                    >
                      Clay
                    </button>
                  </div>
                </div>
              )}
              <div className="control-group" title="Preview background backdrop">
                <span className="control-label">Backdrop</span>
                <div className="segmented">
                  <button
                    className={previewBg === "dark" ? "active" : ""}
                    onClick={() => setPreviewBg("dark")}
                  >
                    Dark
                  </button>
                  <button
                    className={previewBg === "light" ? "active" : ""}
                    onClick={() => setPreviewBg("light")}
                  >
                    Light
                  </button>
                </div>
              </div>
              <label className="btn">
                <img src={zipIcon} alt="" className="ui-icon" />
                Load Package
                <input
                  type="file"
                  accept=".3xamer,.zip"
                  hidden
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    if (f) handleZipFile(f);
                    e.target.value = "";
                  }}
                />
              </label>
            </>
          )}
        </div>
      </header>

      {error && (
        <div className="error-banner">
          <span>{error}</span>
          <button onClick={() => setError(null)}>Dismiss</button>
        </div>
      )}

      {!pkg ? (
        <div
          className={`dropzone-wrap ${dragOverZip ? "dragover" : ""}`}
          onDragOver={(e) => {
            e.preventDefault();
            if (!dragOverZip) setDragOverZip(true);
          }}
          onDragLeave={(e) => {
            if (!e.currentTarget.contains(e.relatedTarget as Node)) {
              setDragOverZip(false);
            }
          }}
          onDrop={(e) => {
            e.preventDefault();
            setDragOverZip(false);
            const f = e.dataTransfer.files?.[0];
            if (f) handleZipFile(f);
          }}
        >
          <div className={`dropzone ${dragOverZip ? "dragover" : ""}`}>
            <img src={zipIcon} alt="" className="ui-icon lg" />
            <span className="pill version-pill">Viewer v{VIEWER_VERSION}</span>
            <h2>
              Drop an exported 3XAMER <code>.3xamer</code> or <code>.zip</code> package anywhere
            </h2>
            <p>
              Requires <code>manifest.json</code> (schema v1.0 / v1.1 / v2.0 / v3.0) and all 10 rendered
              views. Raw 3D models are rejected.
            </p>
            <label className="btn primary">
              Browse ZIP File
              <input
                type="file"
                accept=".3xamer,.zip"
                hidden
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) handleZipFile(f);
                  e.target.value = "";
                }}
              />
            </label>
            {busyText && (
              <p className="busy">
                <span className="spinner" aria-hidden="true" />
                <span>{busyText}</span>
              </p>
            )}
          </div>
        </div>
      ) : (
        <div className="workspace">
          <aside className="sidebar" ref={sidebarRef}>
            <div className="meta-card">
              <h2>{currentAircraftName}</h2>
              <div className="meta-pills">
                <span className="pill">
                  {pkg.manifest.resolution.width} × {pkg.manifest.resolution.height}
                </span>
                {pkg.manifest.aspect_mode && pkg.manifest.aspect_mode !== "square" && (
                  <span className="pill">{pkg.manifest.aspect_mode.replace(/_/g, " ")}</span>
                )}
                <span className="pill">
                  {pkg.manifest.uv_sheets.length}{" "}
                  {pkg.manifest.sheet_grouping === "mesh" ? "meshes" : "materials"}
                </span>
                <span className="pill">{liveryGroups.length} grp</span>
                <span className="pill">Fwd: {pkg.manifest.forward_axis}</span>
                {customization && (
                  <span className="pill highlight">
                    {activeLayerIds.length} active layer{activeLayerIds.length === 1 ? "" : "s"}
                  </span>
                )}
                {exceedsGpuMax && (
                  <span className="pill warn">Clamped {maxTexSize}px</span>
                )}
              </div>
              {busyText && (
                <div className="busy-inline">
                  <span className="spinner" aria-hidden="true" />
                  <span>{busyText}</span>
                </div>
              )}
            </div>

            {customization && customization.categories.length > 0 && (
              <div className="customization-section">
                <div className="slots-header" style={{ marginTop: 12 }}>
                  <h3>Customization</h3>
                </div>
                <div className="cust-tree-box">
                  <div className="cust-tree-list">
                    {customization.categories.map((cat) =>
                      renderCustomizationNode(cat, 0)
                    )}
                  </div>
                </div>
              </div>
            )}

            {appMode === "preview" ? (
              <>
                <div className="slots-header">
                  <h3>{liveryGroups.length > 0 ? "Livery Groups" : "UV Texture Slots"}</h3>
                  {hasLoadedAnyLivery && (
                    <button className="btn small danger" onClick={handleClearAllLiveries}>
                      Reset All
                    </button>
                  )}
                </div>

                {liveryGroups.length === 0 ? (
                  <p className="hint">
                    No groups configured yet. Switch to{" "}
                    <button
                      type="button"
                      className="inline-link"
                      onClick={() => setAppMode("config")}
                    >
                      Config Editor
                    </button>{" "}
                    to group materials (e.g. Fuselage, Wings) into single texture slots.
                  </p>
                ) : (
                  <div className="slot-list">
                    {liveryGroups.map((group) => {
                      const fileName = loadedGroups[group.id];
                      const empty = group.sheet_ids.length === 0;
                      const isExpanded = Boolean(expandedGroups[group.id]);
                      return (
                        <div
                          key={group.id}
                          className={`slot-card ${fileName ? "loaded" : ""}`}
                          onDragOver={(e) => {
                            if (!empty) e.preventDefault();
                          }}
                          onDrop={(e) => {
                            e.preventDefault();
                            if (empty) return;
                            const f = e.dataTransfer.files?.[0];
                            if (f) handleLiveryUploadGroup(group, f);
                          }}
                        >
                          <div className="slot-head-row">
                            <div className="slot-head">
                              <span className="slot-id">{group.sheet_ids.length} mat</span>
                              <strong>{group.label}</strong>
                            </div>
                            {!empty && (
                              <button
                                type="button"
                                className="slot-mats-toggle"
                                aria-expanded={isExpanded}
                                onClick={() =>
                                  setExpandedGroups((prev) => ({
                                    ...prev,
                                    [group.id]: !prev[group.id],
                                  }))
                                }
                                title={isExpanded ? "Hide materials" : "Show materials"}
                              >
                                {isExpanded ? "Hide ▾" : "List ▸"}
                              </button>
                            )}
                          </div>
                          {empty ? (
                            <div className="slot-mats">
                              No materials assigned (edit in Config Editor)
                            </div>
                          ) : (
                            isExpanded && (
                              <div className="slot-mats">
                                {group.sheet_ids
                                  .map((id) => sheetNameById.get(id) ?? `#${id}`)
                                  .join(", ")}
                              </div>
                            )
                          )}
                          <div className="slot-sub">
                            {fileName ? (
                              <span className="slot-active-file">{fileName}</span>
                            ) : effectiveBaseFallback === "base" ? (
                              "Using original base texture"
                            ) : (
                              "Showing neutral clay"
                            )}
                          </div>
                          <div className="slot-actions">
                            <label className={`btn small ${empty ? "disabled-label" : ""}`}>
                              <img src={uploadIcon} alt="" className="ui-icon" />
                              {fileName ? "Replace / Reload" : "Upload Livery"}
                              <input
                                type="file"
                                accept="image/*"
                                disabled={empty}
                                hidden
                                onChange={(e) => {
                                  const f = e.target.files?.[0];
                                  if (f) handleLiveryUploadGroup(group, f);
                                  e.target.value = "";
                                }}
                              />
                            </label>
                            {fileName && (
                              <button
                                className="btn small danger"
                                onClick={() => handleClearGroup(group)}
                              >
                                {effectiveBaseFallback === "base" ? "Reset" : "Clear"}
                              </button>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}

                {unassignedSheets.length > 0 && (
                  <div className="unassigned-section">
                    <button
                      type="button"
                      className="btn small full-width"
                      onClick={() => setShowUnassigned((v) => !v)}
                    >
                      {showUnassigned ? "Hide" : "Show"} Unassigned Materials (
                      {unassignedSheets.length})
                    </button>
                    {showUnassigned && (
                      <div className="slot-list" style={{ marginTop: 10 }}>
                        {unassignedSheets.map((sheet) => {
                          const fileName = loadedSheets[sheet.sheet_id];
                          return (
                            <div
                              key={sheet.sheet_id}
                              className={`slot-card ${fileName ? "loaded" : ""}`}
                              onDragOver={(e) => e.preventDefault()}
                              onDrop={(e) => {
                                e.preventDefault();
                                const f = e.dataTransfer.files?.[0];
                                if (f) handleLiveryUploadSheet(sheet.sheet_id, f);
                              }}
                            >
                              <div className="slot-head">
                                <span className="slot-id">#{sheet.sheet_id}</span>
                                <strong>{sheet.name}</strong>
                              </div>
                              <div className="slot-sub">
                                {fileName
                                  ? fileName
                                  : effectiveBaseFallback === "base"
                                  ? "Using original base texture"
                                  : "Showing neutral clay"}
                              </div>
                              <div className="slot-actions">
                                <label className="btn small">
                                  {fileName ? "Replace" : "Upload Image"}
                                  <input
                                    type="file"
                                    accept="image/*"
                                    hidden
                                    onChange={(e) => {
                                      const f = e.target.files?.[0];
                                      if (f) handleLiveryUploadSheet(sheet.sheet_id, f);
                                      e.target.value = "";
                                    }}
                                  />
                                </label>
                                {fileName && (
                                  <button
                                    className="btn small"
                                    onClick={() => handleClearSheet(sheet.sheet_id)}
                                  >
                                    {effectiveBaseFallback === "base" ? "Reset" : "Clear"}
                                  </button>
                                )}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                )}
              </>
            ) : (
              <div className="config-editor">
                <div className="config-save-box">
                  <label className="config-field">
                    <span className="field-label">Manifest / Aircraft Name</span>
                    <input
                      type="text"
                      value={manifestName}
                      placeholder={pkg.manifest.aircraft_name}
                      onChange={(e) => {
                        setManifestName(e.target.value);
                        setConfigDirty(true);
                      }}
                    />
                    <span className="field-hint">
                      Exports JSON as <code>{safeSlug(currentAircraftName)}_manifest.json</code>.
                      The file inside the package remains <code>manifest.json</code>.
                    </span>
                  </label>

                  <button
                    className="btn primary small full-width"
                    disabled={savingZip}
                    onClick={handleDownloadUpdatedPackage}
                  >
                    {pkg.sourceFormat === "3xamer" ? "Download Updated .3xamer" : "Download Updated ZIP"}
                  </button>
                  <div className="config-save-row">
                    <button className="btn small" onClick={handleDownloadManifestJson}>
                      Export JSON
                    </button>
                    <label className="btn small">
                      Import JSON
                      <input
                        type="file"
                        accept=".json,application/json"
                        hidden
                        onChange={(e) => {
                          const f = e.target.files?.[0];
                          if (f) handleImportManifestJson(f);
                          e.target.value = "";
                        }}
                      />
                    </label>
                  </div>
                  {configDirty && (
                    <div className="dirty-note">Unsaved config changes</div>
                  )}
                </div>

                <div className="config-sticky-head">
                  {highlightTarget && (
                    <div className="highlight-banner">
                      <span title={highlightTarget.label}>
                        Highlighting: {highlightTarget.label}
                      </span>
                      <button className="btn small" onClick={() => setHighlightTarget(null)}>
                        Clear
                      </button>
                    </div>
                  )}

                  <div className="segmented config-tabs full-width" role="tablist">
                    <button
                      type="button"
                      role="tab"
                      aria-selected={configTab === "groups"}
                      className={configTab === "groups" ? "active" : ""}
                      onClick={() => setConfigTab("groups")}
                    >
                      Groups ({liveryGroups.length})
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={configTab === "assign"}
                      className={configTab === "assign" ? "active" : ""}
                      onClick={() => setConfigTab("assign")}
                    >
                      Assign ({pkg.manifest.uv_sheets.length})
                    </button>
                  </div>
                </div>

                {configTab === "groups" ? (
                  <>
                    <div className="add-group-row">
                      <input
                        type="text"
                        placeholder="e.g. Fuselage 1, Wings…"
                        value={newGroupName}
                        onChange={(e) => setNewGroupName(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") handleAddGroup();
                        }}
                      />
                      <button className="btn small add-group-btn" onClick={handleAddGroup}>
                        + Add
                      </button>
                    </div>

                    <div className="group-list">
                      {liveryGroups.map((group) => {
                        const isHighlighted =
                          highlightTarget?.type === "group" && highlightTarget.id === group.id;
                        const isExpanded = Boolean(expandedConfigGroups[group.id]);
                        return (
                          <div
                            key={group.id}
                            className={`group-card ${isHighlighted ? "is-highlighted" : ""}`}
                          >
                            <div className="group-card-row">
                              <input
                                type="text"
                                className="group-name-input"
                                value={group.label}
                                onChange={(e) => handleRenameGroup(group.id, e.target.value)}
                              />
                              <button
                                className={`btn small icon-btn ${
                                  isHighlighted ? "highlight-active" : ""
                                }`}
                                disabled={group.sheet_ids.length === 0}
                                onClick={() =>
                                  setHighlightTarget(
                                    isHighlighted
                                      ? null
                                      : { type: "group", id: group.id, label: group.label }
                                  )
                                }
                                title={
                                  isHighlighted
                                    ? "Clear highlight"
                                    : "Locate all materials in this group"
                                }
                              >
                                {isHighlighted ? "On" : "Locate"}
                              </button>
                              <button
                                className="btn small"
                                onClick={() => handleDeleteGroup(group.id)}
                                title="Delete group"
                              >
                                ×
                              </button>
                            </div>
                            <div className="group-card-meta">
                              <span className="group-mat-count">
                                {group.sheet_ids.length} mat
                                {group.sheet_ids.length === 1 ? "" : "s"}
                              </span>
                              {group.sheet_ids.length > 0 ? (
                                <button
                                  type="button"
                                  className="slot-mats-toggle"
                                  aria-expanded={isExpanded}
                                  onClick={() =>
                                    setExpandedConfigGroups((prev) => ({
                                      ...prev,
                                      [group.id]: !prev[group.id],
                                    }))
                                  }
                                >
                                  {isExpanded ? "Hide ▾" : "Show ▸"}
                                </button>
                              ) : (
                                <span className="group-empty-inline">Assign in Assign tab</span>
                              )}
                            </div>
                            {isExpanded && group.sheet_ids.length > 0 && (
                              <div className="slot-mats">
                                {group.sheet_ids
                                  .map((id) => `#${id} ${sheetNameById.get(id) ?? ""}`)
                                  .join(", ")}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </>
                ) : (
                  <>
                    <div className="assign-toolbar">
                      <input
                        type="text"
                        placeholder="Search materials or #id…"
                        value={assignQuery}
                        onChange={(e) => setAssignQuery(e.target.value)}
                      />
                      <div className="assign-filter-row">
                        <button
                          type="button"
                          className={`btn small ${assignFilter === "all" ? "primary" : ""}`}
                          onClick={() => setAssignFilter("all")}
                        >
                          All ({pkg.manifest.uv_sheets.length})
                        </button>
                        <button
                          type="button"
                          className={`btn small ${
                            assignFilter === "unassigned" ? "primary" : ""
                          }`}
                          onClick={() => setAssignFilter("unassigned")}
                        >
                          Unassigned ({unassignedSheets.length})
                        </button>
                        <select
                          className="group-select assign-group-filter"
                          value={
                            assignFilter === "all" || assignFilter === "unassigned"
                              ? ""
                              : assignFilter
                          }
                          onChange={(e) => setAssignFilter(e.target.value || "all")}
                          title="Filter by group"
                        >
                          <option value="">Group…</option>
                          {liveryGroups.map((g) => (
                            <option key={g.id} value={g.id}>
                              {g.label}
                            </option>
                          ))}
                        </select>
                      </div>
                      {filteredSheets.length > 0 && (
                        <label className="assign-select-all">
                          <input
                            type="checkbox"
                            checked={filteredSheets.every((s) =>
                              selectedSheetIds.has(s.sheet_id)
                            )}
                            onChange={handleToggleSelectAllVisible}
                          />
                          <span>
                            Select visible ({filteredSheets.length})
                          </span>
                        </label>
                      )}
                    </div>

                    {selectedSheetIds.size > 0 && (
                      <div className="bulk-assign-bar">
                        <span>{selectedSheetIds.size} selected</span>
                        <div className="bulk-assign-controls">
                          <select
                            className="group-select"
                            value={bulkTargetGroupId}
                            onChange={(e) => setBulkTargetGroupId(e.target.value)}
                          >
                            <option value="">— Unassigned —</option>
                            {liveryGroups.map((g) => (
                              <option key={g.id} value={g.id}>
                                {g.label}
                              </option>
                            ))}
                          </select>
                          <button
                            type="button"
                            className="btn small primary"
                            onClick={() => handleBulkAssignSheets(bulkTargetGroupId)}
                          >
                            Move
                          </button>
                        </div>
                      </div>
                    )}

                    <div className="assign-list">
                      {filteredSheets.length === 0 ? (
                        <p className="hint">No materials match this filter.</p>
                      ) : (
                        filteredSheets.map((sheet) => {
                          const assigned = sheetToGroup.get(sheet.sheet_id);
                          const isHighlighted =
                            highlightTarget?.type === "sheet" &&
                            highlightTarget.id === sheet.sheet_id;
                          const isChecked = selectedSheetIds.has(sheet.sheet_id);
                          return (
                            <div
                              key={sheet.sheet_id}
                              className={`assign-row compact ${
                                isHighlighted ? "is-highlighted" : ""
                              } ${isChecked ? "is-selected" : ""}`}
                            >
                              <div className="assign-top">
                                <label className="assign-check" title={`Select #${sheet.sheet_id}`}>
                                  <input
                                    type="checkbox"
                                    checked={isChecked}
                                    onChange={() => toggleSheetSelected(sheet.sheet_id)}
                                  />
                                </label>
                                <div className="slot-head">
                                  <span className="slot-id">#{sheet.sheet_id}</span>
                                  <strong title={sheet.name}>{sheet.name}</strong>
                                </div>
                                <button
                                  type="button"
                                  className={`btn small icon-btn ${
                                    isHighlighted ? "highlight-active" : ""
                                  }`}
                                  title={
                                    isHighlighted ? "Clear highlight" : "Locate on aircraft"
                                  }
                                  aria-label={
                                    isHighlighted ? "Clear highlight" : "Locate on aircraft"
                                  }
                                  onClick={() =>
                                    setHighlightTarget(
                                      isHighlighted
                                        ? null
                                        : {
                                            type: "sheet",
                                            id: sheet.sheet_id,
                                            label: `#${sheet.sheet_id} ${sheet.name}`,
                                          }
                                    )
                                  }
                                >
                                  {isHighlighted ? "●" : "◎"}
                                </button>
                              </div>
                              <select
                                className="group-select"
                                value={assigned?.id ?? ""}
                                onChange={(e) =>
                                  handleAssignSheetToGroup(sheet.sheet_id, e.target.value)
                                }
                              >
                                <option value="">— Unassigned —</option>
                                {liveryGroups.map((g) => (
                                  <option key={g.id} value={g.id}>
                                    {g.label}
                                  </option>
                                ))}
                              </select>
                            </div>
                          );
                        })
                      )}
                    </div>
                  </>
                )}
              </div>
            )}

            <p className="sidebar-footnote" role="note">
              For alignment only — seams and artifacts may appear. Check final livery in-game.
            </p>
          </aside>

          <main className="grid-wrap">
            <div className="preview-layout">
              {orderedViews.hero.length > 0 && (
                <div className="preview-hero-grid">
                  {orderedViews.hero.map((view) =>
                    renderPreviewCard(
                      view,
                      view.id === "left" || view.id === "right" ? "hero-wide" : "hero-side"
                    )
                  )}
                </div>
              )}

              {orderedViews.strip.length > 0 && (
                <div className="preview-strip-grid">
                  {orderedViews.strip.map((view) => renderPreviewCard(view, "strip"))}
                </div>
              )}

              {orderedViews.extra.length > 0 && (
                <div className="preview-strip-grid">
                  {orderedViews.extra.map((view) => renderPreviewCard(view, "strip"))}
                </div>
              )}
            </div>
          </main>
        </div>
      )}

      {activeView && pkg && compositorRef.current && (
        <InspectModal
          aircraftName={currentAircraftName}
          view={activeView}
          sources={activeViewSources}
          viewIndex={activeViewIndex}
          viewCount={orderedViews.all.length}
          resolution={getViewResolution(pkg.manifest, activeView)}
          fileBlobs={pkg.fileBlobs}
          compositor={compositorRef.current}
          mode={mode}
          baseFallback={effectiveBaseFallback}
          liveryBlend={LIVERY_BLEND}
          hasBaseTextures={pkg.hasBaseTextures}
          shadingModel={shadingModel}
          highlightSheetIds={highlightSheetIds}
          highlightLabel={appMode === "config" ? highlightTarget?.label ?? null : null}
          liveryVersion={liveryVersion}
          onModeChange={setMode}
          onBaseFallbackChange={setBaseFallback}
          onPrevView={handlePrevView}
          onNextView={handleNextView}
          onClose={() => setActiveView(null)}
          previewBg={previewBg}
          onPreviewBgChange={setPreviewBg}
        />
      )}
    </div>
  );
}