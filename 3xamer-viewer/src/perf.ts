interface PerfEntry {
  phase: string;
  label: string;
  ms: number;
}

declare global {
  interface Window {
    __perfEntries?: PerfEntry[];
    __perfMeta?: Record<string, unknown> | null;
  }
}

export function perfMark(phase: string, label: string, ms: number): void {
  const entries = window.__perfEntries;
  if (Array.isArray(entries)) {
    entries.push({ phase, label, ms });
  }
}

export function perfSetMeta(meta: Record<string, unknown>): void {
  if ("__perfMeta" in window) {
    window.__perfMeta = meta;
  }
}