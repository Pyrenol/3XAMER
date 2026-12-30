export interface UvSheetDef {
  sheet_id: number;
  name: string;
  material_name: string;
  mesh_count: number;
}

export interface LiveryGroupDef {
  id: string;
  label: string;
  sheet_ids: number[];
}

export type AspectMode = "match_area" | "fit_max_dim" | "square";
export type SourceFormat = "3xamer" | "zip";

export interface ViewDef {
  id: string;
  label: string;
  category: "orthographic" | "isometric";
  width?: number;
  height?: number;
  ortho_scale: number;
  uv_hi: string;
  uv_lo: string;
  shading?: string;
  base?: string;
  depth?: string;
  thumb?: string;
}

export interface CustomizationLayerViewDef {
  uv_hi: string;
  uv_lo: string;
  shading?: string;
  base?: string;
  depth?: string;
}

export interface CustomizationLayerDef {
  id: string;
  label: string;
  path: string;
  mesh_count: number;
  views: Record<string, CustomizationLayerViewDef>;
  skipped_views?: Record<string, string>;
}

export interface CustomizationNodeDef {
  id: string;
  label: string;
  shared_layer_ids?: string[];
  layer_ids?: string[];
  default_option_id?: string | null;
  options?: CustomizationNodeDef[];
  empty?: boolean;
}

export interface CustomizationDef {
  root_collection: string;
  depth_encoding: string;
  layers: Record<string, CustomizationLayerDef>;
  categories: CustomizationNodeDef[];
}

export interface RenderSource {
  key: string;
  uv_hi: string;
  uv_lo: string;
  shading?: string;
  base?: string;
  depth?: string;
}

export type ShadingModel = "unlit" | "direct_lambert" | "legacy_ao";

export interface AircraftManifest {
  schema_version: string;
  shading_model?: ShadingModel;
  sheet_grouping?: string;
  aircraft_name: string;
  generated_at: string;
  generator?: string;
  forward_axis: string;
  aspect_mode?: AspectMode;
  resolution: { width: number; height: number };
  uv_mode: "repeat" | "clamp";
  uv_sheets: UvSheetDef[];
  livery_groups?: LiveryGroupDef[];
  customization?: CustomizationDef;
  views: ViewDef[];
  files?: Record<string, string>;
}

export type AppMode = "preview" | "config";
export type RenderMode = "cel" | "smooth" | "flat" | "sheets" | "uv";
export type BaseFallback = "base" | "clay";
export type LiveryBlend = "replace" | "multiply";

export type ChecksumStatus =
  | "verified"
  | "skipped-insecure-context"
  | "not-provided";

export interface LoadedPackage {
  fileName: string;
  sourceFormat: SourceFormat;
  manifest: AircraftManifest;
  fileBlobs: Map<string, Blob>;
  fileHashes?: Map<string, string>;
  checksumStatus: ChecksumStatus;
  hasBaseTextures: boolean;
  hasDepthTextures: boolean;
}

export const EXPECTED_VIEW_IDS = [
  "left",
  "right",
  "top",
  "bottom",
  "front",
  "rear",
  "iso_front_top_left",
  "iso_front_top_right",
  "iso_rear_bottom_left",
  "iso_rear_bottom_right",
] as const;

export function safeSlug(name: string): string {
  return (
    name.replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^_+|_+$/g, "") ||
    "aircraft"
  );
}

export function makePreviewFilename(
  aircraftName: string,
  viewId: string,
  mode: RenderMode,
  width: number,
  height: number
): string {
  return `${safeSlug(aircraftName)}_${viewId}_${mode}_${width}x${height}.png`;
}

export function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function buildDefaultCustomizationSelection(
  customization?: CustomizationDef
): Record<string, string> {
  const selection: Record<string, string> = {};
  if (!customization) return selection;

  const walk = (node: CustomizationNodeDef) => {
    if (node.options && node.options.length > 0) {
      const preferred =
        node.default_option_id &&
        node.options.some((o) => o.id === node.default_option_id)
          ? node.default_option_id
          : node.options[0].id;
      selection[node.id] = preferred;
      for (const child of node.options) {
        walk(child);
      }
    }
  };

  for (const cat of customization.categories) {
    walk(cat);
  }
  return selection;
}

export function resolveActiveLayerIds(
  customization: CustomizationDef | undefined,
  selection: Record<string, string>
): string[] {
  if (!customization) return [];
  const active: string[] = [];
  const seen = new Set<string>();

  const pushLayer = (id: string) => {
    if (!seen.has(id) && id in customization.layers) {
      seen.add(id);
      active.push(id);
    }
  };

  const walk = (node: CustomizationNodeDef) => {
    if (node.shared_layer_ids) {
      for (const lid of node.shared_layer_ids) pushLayer(lid);
    }
    if (node.options && node.options.length > 0) {
      const chosenId = selection[node.id] ?? node.default_option_id ?? node.options[0].id;
      const chosen =
        node.options.find((o) => o.id === chosenId) ?? node.options[0];
      walk(chosen);
      return;
    }
    if (node.layer_ids) {
      for (const lid of node.layer_ids) pushLayer(lid);
    }
  };

  for (const cat of customization.categories) {
    walk(cat);
  }
  return active;
}

export function getViewResolution(
  manifest: AircraftManifest,
  view: ViewDef
): { width: number; height: number } {
  return {
    width: view.width ?? manifest.resolution.width,
    height: view.height ?? manifest.resolution.height,
  };
}

export function getRenderSourcesForView(
  manifest: AircraftManifest,
  view: ViewDef,
  activeLayerIds: string[]
): RenderSource[] {
  const sources: RenderSource[] = [
    {
      key: "base",
      uv_hi: view.uv_hi,
      uv_lo: view.uv_lo,
      shading: view.shading,
      base: view.base,
      depth: view.depth,
    },
  ];
  const cust = manifest.customization;
  if (!cust || activeLayerIds.length === 0) return sources;

  for (const layerId of activeLayerIds) {
    const layer = cust.layers[layerId];
    const lv = layer?.views[view.id];
    if (!lv) continue;
    sources.push({
      key: layerId,
      uv_hi: lv.uv_hi,
      uv_lo: lv.uv_lo,
      shading: lv.shading,
      base: lv.base,
      depth: lv.depth,
    });
  }
  return sources;
}

export const MODE_OPTIONS: { id: RenderMode; label: string }[] = [
  { id: "cel", label: "Cel" },
  { id: "smooth", label: "Smooth" },
  { id: "flat", label: "Flat" },
  { id: "sheets", label: "Sheets" },
  { id: "uv", label: "UV" },
];