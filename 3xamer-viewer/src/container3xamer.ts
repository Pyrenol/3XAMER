import { AircraftManifest, ChecksumStatus } from "./types";

const CONTAINER_MAGIC = new Uint8Array([0x33, 0x58, 0x41, 0x4d, 0x45, 0x52, 0x00, 0x01]);
const CONTAINER_HEADER_SIZE = 64;
const CONTAINER_FLAG_ENTRY_HASHES = 0x01;
const TOC_FIXED_SIZE = 52; // <HBBQQ32s
const VERIFY_CONCURRENCY = 6;
const MAX_SAFE_BIGINT = BigInt(Number.MAX_SAFE_INTEGER);

const MIME_BY_CODE: Record<number, string> = {
  1: "image/png",
  2: "image/webp",
  3: "image/jpeg",
  4: "application/json",
};

export interface ContainerTocEntry {
  path: string;
  mimeCode: number;
  relOffset: number;
  blobSize: number;
  shaHex: string;
}

export interface Parsed3xamerIndex {
  flags: number;
  dataOffset: number;
  rawManifest: unknown;
  tocByPath: Map<string, ContainerTocEntry>;
}

function align8(value: number): number {
  return (value + 7) & ~7;
}

function readSafeU64(dv: DataView, offset: number, fieldName: string): number {
  const val = dv.getBigUint64(offset, true);
  if (val > MAX_SAFE_BIGINT) {
    throw new Error(`Invalid .3xamer container: "${fieldName}" exceeds safe integer range.`);
  }
  return Number(val);
}

function bytesToHex(bytes: Uint8Array): string {
  let out = "";
  for (let i = 0; i < bytes.length; i++) {
    out += bytes[i].toString(16).padStart(2, "0");
  }
  return out;
}

function hexToBytes(hex: string): Uint8Array | null {
  if (!/^[0-9a-f]{64}$/i.test(hex)) return null;
  const out = new Uint8Array(32);
  for (let i = 0; i < 32; i++) {
    out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
  }
  return out;
}

function guessMimeCode(path: string): number {
  const lower = path.toLowerCase();
  if (lower.endsWith(".png")) return 1;
  if (lower.endsWith(".webp")) return 2;
  if (lower.endsWith(".jpg") || lower.endsWith(".jpeg")) return 3;
  if (lower.endsWith(".json")) return 4;
  return 0;
}

function mimeFromCodeOrPath(code: number, path: string): string {
  if (code in MIME_BY_CODE) return MIME_BY_CODE[code];
  const lower = path.toLowerCase();
  if (lower.endsWith(".png")) return "image/png";
  if (lower.endsWith(".webp")) return "image/webp";
  if (lower.endsWith(".jpg") || lower.endsWith(".jpeg")) return "image/jpeg";
  return "application/octet-stream";
}

async function sha256Hex(buf: ArrayBuffer): Promise<string> {
  const hash = await window.crypto.subtle.digest("SHA-256", buf);
  return bytesToHex(new Uint8Array(hash));
}

export async function has3xamerMagic(file: File): Promise<boolean> {
  if (file.size < CONTAINER_MAGIC.length) return false;
  const head = new Uint8Array(await file.slice(0, CONTAINER_MAGIC.length).arrayBuffer());
  for (let i = 0; i < CONTAINER_MAGIC.length; i++) {
    if (head[i] !== CONTAINER_MAGIC[i]) return false;
  }
  return true;
}

export async function read3xamerIndex(
  file: File,
  forbidden3dExts: readonly string[]
): Promise<Parsed3xamerIndex> {
  if (file.size < CONTAINER_HEADER_SIZE) {
    throw new Error(`"${file.name}" is too small to be a valid .3xamer container.`);
  }

  const headerBuf = await file.slice(0, CONTAINER_HEADER_SIZE).arrayBuffer();
  const headerBytes = new Uint8Array(headerBuf);
  for (let i = 0; i < CONTAINER_MAGIC.length; i++) {
    if (headerBytes[i] !== CONTAINER_MAGIC[i]) {
      throw new Error(`"${file.name}" has an invalid .3xamer header signature.`);
    }
  }

  const dv = new DataView(headerBuf);
  const flags = dv.getUint32(8, true);
  const entryCount = dv.getUint32(12, true);
  const manifestOffset = readSafeU64(dv, 16, "manifest_offset");
  const manifestLength = readSafeU64(dv, 24, "manifest_length");
  const tocOffset = readSafeU64(dv, 32, "toc_offset");
  const tocLength = readSafeU64(dv, 40, "toc_length");
  const dataOffset = readSafeU64(dv, 48, "data_offset");
  const totalSize = readSafeU64(dv, 56, "total_size");

  if (totalSize !== file.size) {
    throw new Error(
      `Corrupted .3xamer container: expected ${totalSize} bytes, got ${file.size} bytes.`
    );
  }
  if (
    manifestOffset < CONTAINER_HEADER_SIZE ||
    manifestOffset + manifestLength > tocOffset ||
    tocOffset + tocLength > dataOffset ||
    dataOffset > totalSize
  ) {
    throw new Error("Corrupted .3xamer container: invalid section offsets.");
  }

  const decoder = new TextDecoder("utf-8");

  const manifestBuf = await file
    .slice(manifestOffset, manifestOffset + manifestLength)
    .arrayBuffer();
  let rawManifest: unknown;
  try {
    rawManifest = JSON.parse(decoder.decode(manifestBuf));
  } catch {
    throw new Error("manifest.json inside .3xamer contains invalid JSON syntax.");
  }

  const tocBuf = await file.slice(tocOffset, tocOffset + tocLength).arrayBuffer();
  const tocDv = new DataView(tocBuf);
  const tocByPath = new Map<string, ContainerTocEntry>();
  let cursor = 0;

  for (let i = 0; i < entryCount; i++) {
    if (cursor + TOC_FIXED_SIZE > tocLength) {
      throw new Error("Corrupted .3xamer container: truncated table of contents.");
    }
    const pathLen = tocDv.getUint16(cursor, true);
    const mimeCode = tocDv.getUint8(cursor + 2);
    const relOffset = readSafeU64(tocDv, cursor + 4, "rel_offset");
    const blobSize = readSafeU64(tocDv, cursor + 12, "blob_size");
    const shaHex = bytesToHex(new Uint8Array(tocBuf, cursor + 20, 32));
    cursor += TOC_FIXED_SIZE;

    if (cursor + pathLen > tocLength) {
      throw new Error("Corrupted .3xamer container: truncated entry path.");
    }
    const normPath = decoder
      .decode(new Uint8Array(tocBuf, cursor, pathLen))
      .replace(/\\/g, "/");
    cursor += pathLen;

    if (tocByPath.has(normPath)) {
      throw new Error(`Duplicate archive path in .3xamer container: "${normPath}".`);
    }
    if (forbidden3dExts.some((ext) => normPath.toLowerCase().endsWith(ext))) {
      throw new Error(`Security check failed: package contains raw 3D file "${normPath}".`);
    }
    if (dataOffset + relOffset + blobSize > totalSize) {
      throw new Error(`Corrupted .3xamer container: entry "${normPath}" exceeds file bounds.`);
    }

    tocByPath.set(normPath, { path: normPath, mimeCode, relOffset, blobSize, shaHex });
  }

  if (cursor !== tocLength) {
    throw new Error("Corrupted .3xamer container: TOC length mismatch.");
  }

  return { flags, dataOffset, rawManifest, tocByPath };
}

export async function extract3xamerBlobs(
  file: File,
  index: Parsed3xamerIndex,
  requiredPaths: Set<string>
): Promise<{
  fileBlobs: Map<string, Blob>;
  fileHashes: Map<string, string>;
  checksumStatus: ChecksumStatus;
}> {
  const missingFiles: string[] = [];
  for (const path of requiredPaths) {
    if (!index.tocByPath.has(path)) {
      missingFiles.push(path);
    }
  }
  if (missingFiles.length > 0) {
    const sample = missingFiles.slice(0, 6).join(", ");
    const suffix = missingFiles.length > 6 ? ` (+${missingFiles.length - 6} more)` : "";
    throw new Error(`Missing required image file(s) inside .3xamer: ${sample}${suffix}.`);
  }

  const fileBlobs = new Map<string, Blob>();
  const fileHashes = new Map<string, string>();
  const uniqueBlobs = new Map<string, { blob: Blob; shaHex: string; samplePath: string }>();

  for (const path of requiredPaths) {
    const entry = index.tocByPath.get(path)!;
    const dedupKey = `${entry.relOffset}:${entry.blobSize}`;
    const start = index.dataOffset + entry.relOffset;
    const mime = mimeFromCodeOrPath(entry.mimeCode, path);
    const slice = file.slice(start, start + entry.blobSize, mime);
    fileBlobs.set(path, slice);
    fileHashes.set(path, entry.shaHex);

    if (!uniqueBlobs.has(dedupKey)) {
      uniqueBlobs.set(dedupKey, { blob: slice, shaHex: entry.shaHex, samplePath: path });
    }
  }

  const hasEntryHashes = (index.flags & CONTAINER_FLAG_ENTRY_HASHES) !== 0;
  const canVerify = hasEntryHashes && Boolean(window.crypto && window.crypto.subtle);
  let checksumStatus: ChecksumStatus = "not-provided";

  if (hasEntryHashes) {
    if (canVerify) {
      const items = Array.from(uniqueBlobs.values());
      const mismatched: string[] = [];
      let nextIdx = 0;
      const workers = Math.min(VERIFY_CONCURRENCY, items.length);

      await Promise.all(
        Array.from({ length: workers }, async () => {
          while (true) {
            const idx = nextIdx++;
            if (idx >= items.length) break;
            const item = items[idx];
            const actualHex = await sha256Hex(await item.blob.arrayBuffer());
            if (actualHex !== item.shaHex) {
              mismatched.push(item.samplePath);
            }
          }
        })
      );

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

  return { fileBlobs, fileHashes, checksumStatus };
}

export async function exportUpdated3xamer(
  manifest: AircraftManifest,
  fileBlobs: Map<string, Blob>,
  existingHashes?: Map<string, string>
): Promise<Blob> {
  const encoder = new TextEncoder();
  const manifestBytes = encoder.encode(JSON.stringify(manifest));
  const manifestCopy = new ArrayBuffer(manifestBytes.byteLength);
  new Uint8Array(manifestCopy).set(manifestBytes);
  const manifestPad = align8(manifestBytes.byteLength) - manifestBytes.byteLength;

  const canHash = Boolean(window.crypto && window.crypto.subtle);
  let allHaveHashes = true;

  const resolvedEntries: {
    normPath: string;
    pathBytes: Uint8Array;
    blob: Blob;
    shaHex: string | null;
    shaBytes: Uint8Array;
  }[] = [];

  for (const [rawPath, blob] of fileBlobs.entries()) {
    const normPath = rawPath.replace(/\\/g, "/");
    const pathBytes = encoder.encode(normPath);
    if (pathBytes.byteLength > 0xffff) {
      throw new Error(`Archive path exceeds 65535 UTF-8 bytes: ${normPath}`);
    }

    let shaHex: string | null = existingHashes?.get(normPath) ?? null;
    let shaBytes = shaHex ? hexToBytes(shaHex) : null;
    if (!shaBytes) {
      if (canHash) {
        shaHex = await sha256Hex(await blob.arrayBuffer());
        shaBytes = hexToBytes(shaHex);
      } else {
        allHaveHashes = false;
        shaHex = null;
        shaBytes = new Uint8Array(32);
      }
    }

    resolvedEntries.push({ normPath, pathBytes, blob, shaHex, shaBytes: shaBytes! });
  }

  const dedupOffsets = new Map<string, number>();
  const tocParts: BlobPart[] = [];
  const dataParts: BlobPart[] = [];
  let tocLength = 0;
  let curDataLen = 0;

  for (const entry of resolvedEntries) {
    let relOffset: number;
    const dedupKey = allHaveHashes && entry.shaHex ? `${entry.shaHex}:${entry.blob.size}` : null;

    if (dedupKey && dedupOffsets.has(dedupKey)) {
      relOffset = dedupOffsets.get(dedupKey)!;
    } else {
      relOffset = curDataLen;
      if (dedupKey) dedupOffsets.set(dedupKey, relOffset);
      const padLen = align8(entry.blob.size) - entry.blob.size;
      dataParts.push(entry.blob);
      if (padLen > 0) dataParts.push(new ArrayBuffer(padLen));
      curDataLen += entry.blob.size + padLen;
    }

    const entryBuf = new ArrayBuffer(TOC_FIXED_SIZE + entry.pathBytes.byteLength);
    const entryDv = new DataView(entryBuf);
    entryDv.setUint16(0, entry.pathBytes.byteLength, true);
    entryDv.setUint8(2, guessMimeCode(entry.normPath));
    entryDv.setUint8(3, 0);
    entryDv.setBigUint64(4, BigInt(relOffset), true);
    entryDv.setBigUint64(12, BigInt(entry.blob.size), true);
    const entryBytes = new Uint8Array(entryBuf);
    entryBytes.set(entry.shaBytes, 20);
    entryBytes.set(entry.pathBytes, TOC_FIXED_SIZE);

    tocParts.push(entryBuf);
    tocLength += entryBuf.byteLength;
  }

  const manifestOffset = CONTAINER_HEADER_SIZE;
  const tocOffset = manifestOffset + manifestCopy.byteLength + manifestPad;
  const tocPad = align8(tocLength) - tocLength;
  const dataOffset = tocOffset + tocLength + tocPad;
  const totalSize = dataOffset + curDataLen;

  const headerBuf = new ArrayBuffer(CONTAINER_HEADER_SIZE);
  const hDv = new DataView(headerBuf);
  new Uint8Array(headerBuf).set(CONTAINER_MAGIC, 0);
  hDv.setUint32(8, allHaveHashes ? CONTAINER_FLAG_ENTRY_HASHES : 0, true);
  hDv.setUint32(12, resolvedEntries.length, true);
  hDv.setBigUint64(16, BigInt(manifestOffset), true);
  hDv.setBigUint64(24, BigInt(manifestCopy.byteLength), true);
  hDv.setBigUint64(32, BigInt(tocOffset), true);
  hDv.setBigUint64(40, BigInt(tocLength), true);
  hDv.setBigUint64(48, BigInt(dataOffset), true);
  hDv.setBigUint64(56, BigInt(totalSize), true);

  const parts: BlobPart[] = [headerBuf, manifestCopy];
  if (manifestPad > 0) parts.push(new ArrayBuffer(manifestPad));
  parts.push(...tocParts);
  if (tocPad > 0) parts.push(new ArrayBuffer(tocPad));
  parts.push(...dataParts);

  return new Blob(parts, { type: "application/octet-stream" });
}