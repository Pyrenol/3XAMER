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

export interface ViewDef {
  id: string;
  label: string;
  category: "orthographic" | "isometric";
  ortho_scale: number;
  uv_hi: string;
  uv_lo: string;
  shading?: string;
  base?: string;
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
  resolution: { width: number; height: number };
  uv_mode: "repeat" | "clamp";
  uv_sheets: UvSheetDef[];
  livery_groups?: LiveryGroupDef[];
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
  zipName: string;
  manifest: AircraftManifest;
  fileBlobs: Map<string, Blob>;
  checksumStatus: ChecksumStatus;
  hasBaseTextures: boolean;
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

export const MODE_OPTIONS: { id: RenderMode; label: string }[] = [
  { id: "cel", label: "Cel" },
  { id: "smooth", label: "Smooth" },
  { id: "flat", label: "Flat" },
  { id: "sheets", label: "Sheets" },
  { id: "uv", label: "UV" },
];