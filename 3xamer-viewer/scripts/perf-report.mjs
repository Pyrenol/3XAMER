import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

function parseArgs(argv) {
  let zip = process.env.PERF_ZIP || null;
  let out = "perf-report.md";
  let cpu = false;

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--cpu") {
      cpu = true;
    } else if (arg === "--zip" && argv[i + 1]) {
      zip = argv[++i];
    } else if (arg.startsWith("--zip=")) {
      zip = arg.slice("--zip=".length);
    } else if (arg === "--out" && argv[i + 1]) {
      out = argv[++i];
    } else if (arg.startsWith("--out=")) {
      out = arg.slice("--out=".length);
    } else if (!arg.startsWith("-") && !zip) {
      zip = arg;
    }
  }

  return { zip, out, cpu };
}

function summarizeCpuProfile(profile, limit = 15) {
  if (!profile || !Array.isArray(profile.nodes)) return [];

  const nodesById = new Map();
  for (const n of profile.nodes) nodesById.set(n.id, n);

  const selfUsByKey = new Map();
  const samples = Array.isArray(profile.samples) ? profile.samples : [];
  const timeDeltas = Array.isArray(profile.timeDeltas) ? profile.timeDeltas : [];

  for (let i = 0; i < samples.length; i++) {
    const id = samples[i];
    const dt = timeDeltas[i] ?? 0;
    const node = nodesById.get(id);
    if (!node) continue;

    const cf = node.callFrame || {};
    const url = cf.url || "(native)";
    if (url.startsWith("node:") || url === "") continue;

    const shortUrl = url.startsWith("file://")
      ? path.basename(url)
      : url.slice(0, 60);
    const fn = cf.functionName || "(anonymous)";
    const line = (cf.lineNumber ?? -1) + 1;
    const key = `${fn} @ ${shortUrl}:${line}`;

    selfUsByKey.set(key, (selfUsByKey.get(key) || 0) + dt);
  }

  return [...selfUsByKey.entries()]
    .map(([key, us]) => ({ key, ms: +(us / 1000).toFixed(1) }))
    .sort((a, b) => b.ms - a.ms)
    .slice(0, limit);
}

function aggregateAppEntries(entries) {
  const byPhase = new Map();
  for (const e of entries || []) {
    const phase = e.phase || "unknown";
    const cur = byPhase.get(phase) || { phase, count: 0, totalMs: 0, maxMs: 0 };
    const ms = Number(e.ms) || 0;
    cur.count += 1;
    cur.totalMs += ms;
    if (ms > cur.maxMs) cur.maxMs = ms;
    byPhase.set(phase, cur);
  }

  const phaseRows = [...byPhase.values()].sort((a, b) => b.totalMs - a.totalMs);
  const slowest = [...(entries || [])]
    .sort((a, b) => (Number(b.ms) || 0) - (Number(a.ms) || 0))
    .slice(0, 15);

  return { phaseRows, slowest };
}

function metricMap(metrics) {
  const out = {};
  for (const m of metrics || []) out[m.name] = m.value;
  return out;
}

const { zip: rawZip, out: outPath, cpu } = parseArgs(process.argv.slice(2));
const distHtml = path.resolve("dist/index.html");
const sampleZip = rawZip ? path.resolve(rawZip) : null;

if (!fs.existsSync(distHtml)) {
  console.error("Missing dist/index.html. Run `npm run build` first.");
  process.exit(1);
}

const zipExists = Boolean(sampleZip && fs.existsSync(sampleZip));
const zipSizeMb = zipExists
  ? (fs.statSync(sampleZip).size / 1024 / 1024).toFixed(1)
  : null;

const browser = await chromium.launch({
  headless: true,
  args: ["--enable-webgl", "--ignore-gpu-blocklist"],
});

const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
const page = await context.newPage();
const cdp = await context.newCDPSession(page);

await cdp.send("Performance.enable");
if (cpu) {
  await cdp.send("Profiler.enable");
  await cdp.send("Profiler.start");
}

const consoleErrors = [];
const pageErrors = [];
page.on("console", (m) => {
  if (m.type() === "error") consoleErrors.push(m.text());
});
page.on("pageerror", (e) => pageErrors.push(String(e)));

await page.addInitScript(() => {
  window.__perfEntries = [];
  window.__perfMeta = null;
  window.__perfLongTasks = [];

  if ("PerformanceObserver" in window) {
    try {
      const obs = new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          window.__perfLongTasks.push({
            start: Math.round(entry.startTime),
            dur: Math.round(entry.duration),
          });
        }
      });
      obs.observe({ type: "longtask", buffered: true });
    } catch {
      // ignore if unsupported
    }
  }
});

const t0 = performance.now();
await page.goto("file://" + distHtml, { waitUntil: "domcontentloaded" });
await page.waitForSelector(".dropzone, .workspace", { timeout: 15000 });
const shellReadyMs = performance.now() - t0;

let zipLoadMs = null;
let allViewsRenderedMs = null;
let modalOpenMs = null;

if (zipExists) {
  const zipStart = performance.now();
  const input = page.locator('input[type="file"][accept=".zip"]').first();
  await input.setInputFiles(sampleZip);

  await page.waitForSelector(".workspace", { timeout: 60000 });
  zipLoadMs = performance.now() - zipStart;

  const renderStart = performance.now();
  await page.waitForFunction(
    () => {
      const placeholders = document.querySelectorAll(".preview-img .placeholder");
      return (
        placeholders.length === 0 &&
        document.querySelectorAll(".preview-img canvas").length > 0
      );
    },
    { timeout: 120000 }
  );
  allViewsRenderedMs = performance.now() - renderStart;

  const modalStart = performance.now();
  await page.locator(".preview-open").first().click();
  await page.waitForSelector(".modal-backdrop", { timeout: 30000 });
  await page.waitForFunction(
    () => !document.querySelector(".modal-toolbar .pill.warn"),
    { timeout: 60000 }
  );
  modalOpenMs = performance.now() - modalStart;
  await page.keyboard.press("Escape");
}

const { metrics } = await cdp.send("Performance.getMetrics");
const m = metricMap(metrics);

let cpuTop = [];
if (cpu) {
  const { profile } = await cdp.send("Profiler.stop");
  cpuTop = summarizeCpuProfile(profile, 15);
}

const runtimeData = await page.evaluate(() => {
  const n = performance.getEntriesByType("navigation")[0];
  const mem = performance.memory;
  const tasks = window.__perfLongTasks || [];
  return {
    domContentLoadedMs: n ? Math.round(n.domContentLoadedEventEnd) : null,
    loadEventMs: n ? Math.round(n.loadEventEnd) : null,
    longTaskCount: tasks.length,
    longTaskTotalMs: tasks.reduce((a, b) => a + b.dur, 0),
    topLongTasks: [...tasks].sort((a, b) => b.dur - a.dur).slice(0, 10),
    jsHeapUsedMb: mem ? +(mem.usedJSHeapSize / 1024 / 1024).toFixed(1) : null,
    meta: window.__perfMeta || null,
    entries: window.__perfEntries || [],
  };
});

const { phaseRows, slowest } = aggregateAppEntries(runtimeData.entries);
const distBytes = fs.statSync(distHtml).size;
const pkg = JSON.parse(fs.readFileSync("package.json", "utf8"));

const lines = [
  "# Perf Report (3XAMER Viewer)",
  "",
  `- Dist size (\`dist/index.html\`): **${(distBytes / 1024 / 1024).toFixed(2)} MB**`,
  `- Sample ZIP: ${
    zipExists
      ? `\`${path.basename(sampleZip)}\` (${zipSizeMb} MB)`
      : sampleZip
        ? `missing (\`${sampleZip}\`)`
        : "none (dropzone only)"
  }`,
  `- Shell ready: **${shellReadyMs.toFixed(0)} ms**`,
  `- ZIP load -> workspace: **${zipLoadMs !== null ? `${zipLoadMs.toFixed(0)} ms` : "n/a"}**`,
  `- All preview canvases rendered: **${allViewsRenderedMs !== null ? `${allViewsRenderedMs.toFixed(0)} ms` : "n/a"}**`,
  `- Modal first full render: **${modalOpenMs !== null ? `${modalOpenMs.toFixed(0)} ms` : "n/a"}**`,
  `- Long tasks: **${runtimeData.longTaskCount}** (total **${runtimeData.longTaskTotalMs} ms**)`,
  `- JS heap used: **${runtimeData.jsHeapUsedMb !== null ? `${runtimeData.jsHeapUsedMb} MB` : "n/a"}**`,
  `- Console/page errors: **${consoleErrors.length + pageErrors.length}**`,
  "",
  "## CDP Metrics",
  `- TaskDuration: **${((m.TaskDuration || 0) * 1000).toFixed(0)} ms**`,
  `- ScriptDuration: **${((m.ScriptDuration || 0) * 1000).toFixed(0)} ms**`,
  `- LayoutDuration: **${((m.LayoutDuration || 0) * 1000).toFixed(0)} ms**`,
  `- RecalcStyleDuration: **${((m.RecalcStyleDuration || 0) * 1000).toFixed(0)} ms**`,
  `- Nodes: **${m.Nodes ?? "n/a"}**`,
  `- CDP JSHeapUsedSize: **${m.JSHeapUsedSize ? (m.JSHeapUsedSize / 1024 / 1024).toFixed(1) + " MB" : "n/a"}**`,
  "",
  "## Manifest Meta (from app hook)",
  runtimeData.meta
    ? "```json\n" + JSON.stringify(runtimeData.meta, null, 2) + "\n```"
    : "- None recorded (add `window.__perfMeta` hook to capture)",
  "",
  "## App Phases (aggregated)",
  ...(phaseRows.length
    ? [
        "| Phase | Count | Total ms | Max ms |",
        "| --- | ---: | ---: | ---: |",
        ...phaseRows.map(
          (r) => `| ${r.phase} | ${r.count} | ${r.totalMs.toFixed(1)} | ${r.maxMs.toFixed(1)} |`
        ),
      ]
    : ["- None recorded (add `window.__perfEntries` hook to capture)"]),
  "",
  "## Slowest App Operations",
  ...(slowest.length
    ? slowest.map((e) => `- [${e.phase}] ${e.label}: **${Number(e.ms).toFixed(1)} ms**`)
    : ["- None recorded"]),
  "",
  "## Top Long Tasks",
  ...(runtimeData.topLongTasks.length
    ? runtimeData.topLongTasks.map((t) => `- ${t.dur} ms at ${t.start} ms`)
    : ["- None recorded"]),
  "",
  "## Top CPU Self-Time (CDP Profiler)",
  ...(cpu
    ? cpuTop.length
      ? cpuTop.map((c) => `- ${c.ms} ms — \`${c.key}\``)
      : ["- No JS samples captured"]
    : ["- Disabled (pass `--cpu` to enable)"]),
  "",
  "## Dependencies Snapshot",
  `- deps: ${Object.keys(pkg.dependencies || {}).join(", ")}`,
  ...(consoleErrors.length || pageErrors.length
    ? ["", "## Errors", ...consoleErrors, ...pageErrors]
    : []),
];

fs.writeFileSync(outPath, lines.join("\n") + "\n");
console.log(fs.readFileSync(outPath, "utf8"));

await browser.close();