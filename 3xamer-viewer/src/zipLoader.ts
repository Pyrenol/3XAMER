import JSZip from "jszip";
import { perfMark } from "./perf";
import {
  AircraftManifest,
  ChecksumStatus,
  EXPECTED_VIEW_IDS,
  LiveryGroupDef,
  LoadedPackage,
} from "./types";

const SUPPORTED_SCHEMAS = new Set(["1.0", "1.1", "2.0"]);
const FORBIDDEN_3D_EXTS = [".blend", ".obj", ".fbx", ".glb", ".gltf", ".dae", ".stl"];
const EXTRACT_CONCURRENCY = 6;

function guessMimeType(path: string): string {
  const lower = path.toLowerCase();
  if (lower.endsWith(".png")) return "image/png";
  if (lower.endsWith(".jpg") || lower.endsWith(".jpeg")) return "image/jpeg";
  if (lower.endsWith(".webp")) return "image/webp";
  return "application/octet-stream";
}

async function sha256Hex(buf: ArrayBuffer): Promise<string> {
  const hash = await window.crypto.subtle.digest("SHA-256", buf);
  return Array.from(new Uint8Array(hash))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

function isObject(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

export function sanitizeLiveryGroups(
  rawGroups: unknown,
  validSheetIds: Set<number>
): LiveryGroupDef[] {
  if (!Array.isArray(rawGroups)) return [];
  const usedSheets = new Set<number>();
  const usedIds = new Set<string>();
  const groups: LiveryGroupDef[] = [];

  for (let i = 0; i < rawGroups.length; i++) {
    const g = rawGroups[i];
    if (!isObject(g)) continue;
    const label = typeof g.label === "string" && g.label.trim() ? g.label.trim() : `Group ${i + 1}`;
    const baseId = typeof g.id === "string" && g.id.trim() ? g.id.trim() : `group_${i + 1}`;
    let id = baseId;
    let suffix = 2;
    while (usedIds.has(id)) {
      id = `${baseId}_${suffix++}`;
    }
    usedIds.add(id);
    const sheetIds: number[] = [];

    if (Array.isArray(g.sheet_ids)) {
      for (const sId of g.sheet_ids) {
        if (
          typeof sId === "number" &&
          Number.isInteger(sId) &&
          validSheetIds.has(sId) &&
          !usedSheets.has(sId)
        ) {
          usedSheets.add(sId);
          sheetIds.push(sId);
        }
      }
    }

    groups.push({ id, label, sheet_ids: sheetIds });
  }

  return groups;
}

export async function loadAndValidatePackage(file: File): Promise<LoadedPackage> {
  if (!file.name.toLowerCase().endsWith(".zip")) {
    throw new Error(`Expected a .zip file, got "${file.name}".`);
  }

  let zip: JSZip;
  const tOpen = performance.now();
  try {
    zip = await JSZip.loadAsync(file);
  } catch {
    throw new Error(`"${file.name}" is corrupted or not a valid ZIP archive.`);
  }
  perfMark("zip", "JSZip.loadAsync", performance.now() - tOpen);

  const allPaths = Object.keys(zip.files).filter((p) => !zip.files[p].dir);

  const leaked3d = allPaths.filter((p) =>
    FORBIDDEN_3D_EXTS.some((ext) => p.toLowerCase().endsWith(ext))
  );
  if (leaked3d.length > 0) {
    throw new Error(
      `Security check failed: package contains raw 3D file(s): ${leaked3d.join(", ")}.`
    );
  }

  const manifestEntry = zip.file("manifest.json");
  if (!manifestEntry) {
    const nested = allPaths.find((p) => p.toLowerCase().endsWith("/manifest.json"));
    if (nested) {
      throw new Error(
        `manifest.json was found inside a subfolder ("${nested}"). Re-export directly with 3XAMER Exporter so manifest.json sits at the ZIP root.`
      );
    }
    throw new Error("Incompatible ZIP: missing manifest.json at archive root.");
  }

  let raw: unknown;
  try {
    raw = JSON.parse(await manifestEntry.async("string"));
  } catch {
    throw new Error("manifest.json contains invalid JSON syntax.");
  }

  if (!isObject(raw)) {
    throw new Error("manifest.json root must be a JSON object.");
  }

  if (typeof raw.schema_version !== "string" || !SUPPORTED_SCHEMAS.has(raw.schema_version)) {
    throw new Error(
      `Unsupported manifest schema_version "${String(raw.schema_version)}". Expected "1.0", "1.1", or "2.0".`
    );
  }

  const isV11Plus = raw.schema_version === "1.1" || raw.schema_version === "2.0";
  const isUnlit = raw.shading_model === "unlit";
  const hasCustomizationObj = raw.customization !== undefined;

  if (typeof raw.aircraft_name !== "string" || !raw.aircraft_name.trim()) {
    throw new Error("manifest.json is missing a valid aircraft_name.");
  }

  if (
    !isObject(raw.resolution) ||
    !Number.isInteger(raw.resolution.width) ||
    !Number.isInteger(raw.resolution.height) ||
    (raw.resolution.width as number) <= 0 ||
    (raw.resolution.height as number) <= 0
  ) {
    throw new Error("manifest.json has invalid resolution width/height.");
  }

  if (!Array.isArray(raw.uv_sheets) || raw.uv_sheets.length === 0) {
    throw new Error("manifest.json must define at least one UV sheet in uv_sheets.");
  }

  const seenIds = new Set<number>();
  for (const s of raw.uv_sheets) {
    if (
      !isObject(s) ||
      !Number.isInteger(s.sheet_id) ||
      (s.sheet_id as number) < 1 ||
      (s.sheet_id as number) > 255 ||
      typeof s.name !== "string"
    ) {
      throw new Error("manifest.json contains an invalid entry in uv_sheets (sheet_id must be 1..255).");
    }
    const id = s.sheet_id as number;
    if (seenIds.has(id)) {
      throw new Error(`Duplicate sheet_id ${id} in manifest.json.`);
    }
    seenIds.add(id);
  }

  if (!Array.isArray(raw.views) || raw.views.length === 0) {
    throw new Error("manifest.json must contain a non-empty views array.");
  }

  const presentViewIds = new Set<string>();
  const requiredPaths = new Set<string>();
  let allHaveBase = true;
  let allHaveDepth = true;

  for (const v of raw.views) {
    if (
      !isObject(v) ||
      typeof v.id !== "string" ||
      typeof v.label !== "string" ||
      typeof v.uv_hi !== "string" ||
      typeof v.uv_lo !== "string"
    ) {
      throw new Error("manifest.json contains a malformed entry in views.");
    }
    if (!isUnlit && typeof v.shading !== "string") {
      throw new Error(`manifest.json view "${v.id}" is missing its "shading" image path.`);
    }
    if ((isV11Plus || isUnlit) && typeof v.base !== "string") {
      throw new Error(`manifest.json view "${v.id}" is missing its "base" image path.`);
    }
    if (raw.schema_version === "2.0" && hasCustomizationObj && typeof v.depth !== "string") {
      throw new Error(`manifest.json view "${v.id}" is missing its "depth" image path.`);
    }
    presentViewIds.add(v.id);
    requiredPaths.add(v.uv_hi);
    requiredPaths.add(v.uv_lo);
    if (typeof v.shading === "string") {
      requiredPaths.add(v.shading);
    }
    if (typeof v.base === "string") {
      requiredPaths.add(v.base);
    } else {
      allHaveBase = false;
    }
    if (typeof v.depth === "string") {
      requiredPaths.add(v.depth);
    } else {
      allHaveDepth = false;
    }
    if (typeof v.thumb === "string") {
      requiredPaths.add(v.thumb);
    }
  }

  const missingViews = EXPECTED_VIEW_IDS.filter((id) => !presentViewIds.has(id));
  if (missingViews.length > 0) {
    throw new Error(
      `Incompatible ZIP: missing expected view(s): ${missingViews.join(", ")}.`
    );
  }

  // Validate customization layers & collect all layer image paths
  if (hasCustomizationObj) {
    if (
      !isObject(raw.customization) ||
      !isObject(raw.customization.layers) ||
      !Array.isArray(raw.customization.categories)
    ) {
      throw new Error("manifest.json contains a malformed customization section.");
    }

    for (const [layerKey, layerVal] of Object.entries(raw.customization.layers)) {
      if (!isObject(layerVal) || !isObject(layerVal.views)) {
        throw new Error(`Customization layer "${layerKey}" is malformed in manifest.json.`);
      }
      for (const [viewKey, lv] of Object.entries(layerVal.views)) {
        if (!isObject(lv) || typeof lv.uv_hi !== "string" || typeof lv.uv_lo !== "string") {
          throw new Error(
            `Customization layer "${layerKey}" view "${viewKey}" is missing UV maps.`
          );
        }
        if (!isUnlit && typeof lv.shading !== "string") {
          throw new Error(
            `Customization layer "${layerKey}" view "${viewKey}" is missing its "shading" image path.`
          );
        }
        if (typeof lv.base !== "string") {
          throw new Error(
            `Customization layer "${layerKey}" view "${viewKey}" is missing its "base" image path.`
          );
        }
        if (typeof lv.depth !== "string") {
          throw new Error(
            `Customization layer "${layerKey}" view "${viewKey}" is missing its "depth" image path.`
          );
        }
      }

      for (const lv of Object.values(layerVal.views)) {
        if (!isObject(lv)) continue;
        if (typeof lv.uv_hi === "string") requiredPaths.add(lv.uv_hi);
        if (typeof lv.uv_lo === "string") requiredPaths.add(lv.uv_lo);
        if (typeof lv.shading === "string") requiredPaths.add(lv.shading);
        if (typeof lv.base === "string") {
          requiredPaths.add(lv.base);
        } else {
          allHaveBase = false;
        }
        if (typeof lv.depth === "string") {
          requiredPaths.add(lv.depth);
        } else {
          allHaveDepth = false;
        }
      }
    }
  }

  const missingFiles: string[] = [];
  for (const path of requiredPaths) {
    if (!zip.file(path)) {
      missingFiles.push(path);
    }
  }
  if (missingFiles.length > 0) {
    const sample = missingFiles.slice(0, 6).join(", ");
    const suffix = missingFiles.length > 6 ? ` (+${missingFiles.length - 6} more)` : "";
    throw new Error(`Missing required image file(s) inside ZIP: ${sample}${suffix}.`);
  }

  const manifest = raw as unknown as AircraftManifest;
  manifest.livery_groups = sanitizeLiveryGroups(raw.livery_groups, seenIds);

  const fileBlobs = new Map<string, Blob>();
  const entries = Array.from(requiredPaths, (path) => [path, zip.file(path)!] as const);
  const hasFilesMap = isObject(manifest.files);
  const canVerify = hasFilesMap && Boolean(window.crypto && window.crypto.subtle);
  const expectedHashes = hasFilesMap ? (manifest.files as Record<string, unknown>) : null;
  const mismatched: string[] = [];

  const tExtract = performance.now();
  let nextIdx = 0;
  const workerCount = Math.min(EXTRACT_CONCURRENCY, entries.length);

  await Promise.all(
    Array.from({ length: workerCount }, async () => {
      while (true) {
        const idx = nextIdx++;
        if (idx >= entries.length) break;
        const [path, entry] = entries[idx];
        const expectedHex = expectedHashes?.[path];
        if (canVerify && typeof expectedHex === "string") {
          const buf = await entry.async("arraybuffer");
          const actualHex = await sha256Hex(buf);
          if (actualHex !== expectedHex.toLowerCase()) {
            mismatched.push(path);
          }
          fileBlobs.set(path, new Blob([buf], { type: guessMimeType(path) }));
        } else {
          const blob = await entry.async("blob");
          const mime = guessMimeType(path);
          fileBlobs.set(path, blob.type ? blob : new Blob([blob], { type: mime }));
        }
      }
    })
  );
  perfMark(
    "zip",
    `extract+${canVerify ? "sha256" : "raw"} (${entries.length} files)`,
    performance.now() - tExtract
  );

  let checksumStatus: ChecksumStatus = "not-provided";
  if (hasFilesMap) {
    if (canVerify) {
      if (mismatched.length > 0) {
        throw new Error(
          `Integrity check failed (SHA-256 mismatch) for: ${mismatched.slice(0, 5).join(", ")}.`
        );
      }
      checksumStatus = "verified";
    } else {
      checksumStatus = "skipped-insecure-context";
    }
  }

  return {
    zipName: file.name,
    manifest,
    fileBlobs,
    checksumStatus,
    hasBaseTextures: allHaveBase,
    hasDepthTextures: allHaveDepth,
  };
}

export async function exportUpdatedZip(
  manifest: AircraftManifest,
  fileBlobs: Map<string, Blob>
): Promise<Blob> {
  const zip = new JSZip();
  zip.file("manifest.json", JSON.stringify(manifest, null, 2), {
    compression: "DEFLATE",
  });
  for (const [path, blob] of fileBlobs.entries()) {
    // Store PNGs uncompressed so repacking 4K/8K packages stays fast
    zip.file(path, blob, { compression: "STORE" });
  }
  return zip.generateAsync({ type: "blob" });
}