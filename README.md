<div align="center">
  <img src="./docs/3XAMER_BannerLogo.png" alt="3XAMER Viewer — WebGL2 ST-map aircraft livery viewer for SALTAIRE" width="420" />
  <br />
  <p><strong>Client-side WebGL2 ST-map aircraft livery viewer for SALTAIRE.</strong></p>

  <p>
    <a href="https://github.com/Pyrenol/3XAMER/releases/latest">
      <img src="https://img.shields.io/badge/DOWNLOAD-LATEST%20RELEASE-edf3fc?style=for-the-badge&logo=github&logoColor=061021&labelColor=0b1629" alt="Download Latest Release" />
    </a>
  </p>

  <p>
    <a href="https://github.com/Pyrenol/3XAMER/releases">
      <img src="https://img.shields.io/github/v/release/Pyrenol/3XAMER?style=flat-square&color=1e3557&labelColor=0b1629&label=release" alt="GitHub Release" />
    </a>
    <a href="./LICENSE">
      <img src="https://img.shields.io/badge/license-MIT-6ec6ff?style=flat-square&labelColor=0b1629" alt="License: MIT" />
    </a>
    <img src="https://img.shields.io/badge/WebGL2-Client--Side-1e3557?style=flat-square&labelColor=0b1629" alt="WebGL2 Client-Side" />
    <img src="https://img.shields.io/badge/React-19-1e3557?style=flat-square&logo=react&logoColor=6ec6ff&labelColor=0b1629" alt="React 19" />
    <img src="https://img.shields.io/badge/Vite-6-1e3557?style=flat-square&logo=vite&logoColor=6ec6ff&labelColor=0b1629" alt="Vite 6" />
    <img src="https://img.shields.io/badge/Blender-3.6%2B-1e3557?style=flat-square&logo=blender&logoColor=6ec6ff&labelColor=0b1629" alt="Blender 3.6+" />
  </p>
</div>

---

A client-side **WebGL2 ST-map aircraft livery viewer** built for **SALTAIRE**. Load an exported `.3xamer` package (or legacy `.zip`), preview custom livery textures across all 10 orthographic and isometric views, toggle depth-composited customization variants, organize materials into livery groups, and export full-resolution PNGs—all locally in the browser with no raw 3D models required.

## Screenshots

<p align="center">
  <img src="./docs/examer-main-sc.png" alt="3XAMER Viewer Main Preview" width="100%" />
  <sub><em>Catalina livery featured in screenshots by <strong>Lyzekiel</strong>.</em></sub>
</p>

| Full-Res Inspect Mode | Config Editor / Start Screen |
| :---: | :---: |
| ![Inspect Mode](./docs/examer-preview-sc.png) | ![Config Editor](./docs/examer-config-sc.png) |

## Demo

<p align="center">
  <a href="https://youtu.be/rbc1WocPybI">
    <img src="https://img.youtube.com/vi/rbc1WocPybI/hqdefault.jpg" alt="Watch the 3XAMER Viewer demo on YouTube" width="100%" />
  </a>
  <br />
  <sub><em>Click the image above to watch the demo video on YouTube.</em></sub>
</p>

## Features

- **100% Client-Side & Offline-Ready:** Runs entirely in the browser using WebGL2 (powered by `twgl.js` and `lru-cache`) and bundles `Inter` plus viewer assets into a single HTML file via `vite-plugin-singlefile`.
- **`.3xamer` & Legacy `.zip` Support:** Drop a `.3xamer` or `.zip` anywhere on the start screen (or browse for one). `.3xamer` packages are detected by magic signature (`3XAMER\0\x01`) or extension and sliced directly from disk without unpacking the whole file up front. Supports manifest schemas `v1.0`, `v1.1`, `v2.0`, and `v3.0`, validates all 10 expected views, rejects raw 3D formats (`.blend`, `.obj`, `.fbx`, `.glb`, `.gltf`, `.dae`, `.stl`), and verifies SHA-256 checksums concurrently when provided in a secure context.
- **Live Livery Preview:** Upload or drag-and-drop image textures onto livery groups (with collapsible material lists) or individual unassigned UV sheets. Switch between **Cel**, **Smooth**, **Flat**, **Sheets**, and **UV** render modes (`Cel` and `Smooth` disable automatically for `unlit` packages), toggle **Base** / **Clay** fallback, and switch between **Dark** / **Light** transparency backdrops (saved to `localStorage`). Displays `thumb.webp` placeholders and loading overlays while WebGL2 renders.
- **Depth-Composited Customization Layers:** When a package includes customization data, an interactive outliner tree lets you toggle nested variant categories (with `+ shared` indicators and empty variant notices). Layers composite in two WebGL2 passes (opaque core with 24-bit depth write, then anti-aliased/transparent edges) so parts occlude cleanly without double-blending.
- **Supersampled Overview & Full-Res Inspect:** Overview thumbnails (`<= 1024px`) render with 2× supersampled offscreen downscaling and separate GPU LRU texture caches (256 MB thumbnails, 1 GB full-res). Wide `left` and `right` hero cards render up to `1600px` and auto-crop to the aircraft silhouette. Click any card to open the inspector with progressive preview-to-full clamped GPU resolution, pan/zoom, crisp-pixel toggle, auto-fit **Reset**, view cycling, and PNG export (`{aircraft}_{view}_{mode}_{w}x{h}.png`).
- **Keyboard Navigation:** Use **Arrow keys** (`←` `→` `↑` `↓`) to move across preview cards, **Enter** to inspect, **`←` / `→`** to cycle views inside the modal, and **Esc** to close.
- **Built-in Config Editor:** Rename `aircraft_name`, create/rename/delete livery groups, switch between **Groups** and **Assign** tabs (with search, All / Unassigned / per-group filters, **Locate** highlighting on the aircraft, and multi-select bulk assignment), import/export manifest JSON (`{aircraft}_manifest.json`), and save an updated `_grouped.3xamer` package (or `_grouped.zip` for legacy `.zip` inputs), preserving deduplication and existing SHA-256 hashes.

> For alignment only — seams and artifacts may appear. Check final livery in-game.

## Getting Started

Grab the standalone build from the [**Releases**](https://github.com/Pyrenol/3XAMER/releases/latest) page, or run locally from source:

```bash
cd 3xamer-viewer
npm install
npm run dev
```

### Scripts

```bash
npm run build     # Typecheck (tsc --noEmit) and bundle single-file output to dist/
npm run preview   # Preview the production build locally
npm run perf      # Build and run scripts/perf-report.mjs (uses Playwright)
```

### Blender Exporter (`xporter_3xamer` v3.0.0 — Blender 3.6+)

- **Install from Release:** Download `xporter_3xamer-blender-plugin-<tag>.zip` from [**Releases**](https://github.com/Pyrenol/3XAMER/releases/latest), then in Blender go to **Edit → Preferences → Add-ons → Install from Disk** and select the `.zip`.
- **Build from Source:** Zip the `xporter_3xamer/` folder with `xporter_3xamer/` as the top-level directory inside the archive (excluding `__pycache__/` and `*.pyc`), then install it in Blender the same way.
- **Panel Location:** **View3D → Sidebar (`N`) → 3XAMER**.

Key exporter options:

- **Bake & Framing:** Group UV sheets by **Mesh Object** (default, max 255 sheets) or **Material**; choose **2K**, **4K**, or **8K** presets; pick framing mode (**Fit Longest Side** default, **Keep Pixel Budget**, or **Square 1:1**); set nose axis (`-Y` default, `+Y`, `+X`, `-X`) and margin %; optionally auto-populate `livery_groups` from `{mesh}__{group}` object naming.
- **Render Options:** Uses Cycles (CPU by default, optional GPU toggle) with configurable edge AA samples, optional directional cel shading pass (transparency-aware), and UV wrapping.
- **Packaging & Size:** Writes `.3xamer` atomically (`.zip` extensions in the output path are automatically converted to `.3xamer`). Data maps (`uv_hi`, `uv_lo`, `depth`) default to **WebP Lossless** (`q=100`) with an adaptive lossless **PNG** option (`png_writer.py`, bypassing Blender color management and dithering). Base renders default to lossy **WebP** (`q=88`) or 8-bit PNG. Optional 640px `thumb.webp` previews (`q=82`) and empty/occluded customization layer skipping are enabled by default.
- **Customization:** Enable **Has Customization** and select a root collection (or leave empty to auto-detect `Customization`). Nested variant collections, `Shared` sub-collections, and per-object viewport visibility inside variants are supported.
- **Non-Blocking Export & CLI:** Runs via a modal timer state machine with a live progress bar, **Cancel Export** / `Esc` abort, render window suppression, and full scene/material/visibility restoration. Headless/scripted use is supported via `export_aircraft_package(...)`.

## Expected Package Format

### `.3xamer` v1 Binary Container

`.3xamer` is an 8-byte-aligned, uncompressed container written atomically with SHA-256 deduplication (identical blobs are stored once):

1. **Header (64 bytes, little-endian `<8sIIQQQQQQ`):**
   - Magic signature: `3XAMER\x00\x01` (8 bytes)
   - `flags` (`0x01` = per-entry SHA-256 hashes included) and `entry_count` (`uint32`)
   - `manifest_offset`, `manifest_length`, `toc_offset`, `toc_length`, `data_offset`, `total_size` (`uint64`)
2. **Manifest:** Compact UTF-8 `manifest.json` payload.
3. **Table of Contents (TOC):** Repeated entries consisting of a 52-byte header (`<HBBQQ32s`: UTF-8 path length, MIME code `1=png` / `2=webp` / `3=jpeg` / `4=json`, reserved byte, relative data offset, blob size, 32-byte SHA-256 digest) followed by the forward-slash normalized UTF-8 path.
4. **Data Store:** Concatenated, 8-byte-aligned raw asset blobs referenced by the TOC.

Legacy `.zip` archives are also accepted by the viewer as long as `manifest.json` sits at the archive root.

### Manifest & Views

Supported `manifest.json` schema versions are `1.0`, `1.1`, `2.0`, and `3.0` (`xporter_3xamer` v3.0.0 emits `3.0`). Packages must contain texture passes for all 10 views:

- **Orthographic:** `left`, `right`, `top`, `bottom`, `front`, `rear`
- **Isometric:** `iso_front_top_left`, `iso_front_top_right`, `iso_rear_bottom_left`, `iso_rear_bottom_right`

Per-view files under `views/<view>/` (and `layers/<layer_id>/views/<view>/` for customization layers):

- `uv_hi.(webp|png)` & `uv_lo.(webp|png)` — split 16-bit hi/lo RGBA8 UV coordinates packed at 13-bit precision (`uv_hi.b` stores `sheet_id` `1..255`).
- `base.(webp|png)` — unlit base color pass (required for schema `1.1+`, `unlit` packages, and customization layers).
- `shading.webp` — grayscale + alpha direct Lambert pass encoded as lossy WebP (required unless `shading_model` is `"unlit"`).
- `depth.(webp|png)` — normalized View-Z depth (`rgb24_norm`: 16-bit big-endian stored in `R, G` with `B = 0`; required for schema `2.0+` when `customization` is present).
- `thumb.webp` — optional 640px preview thumbnail for base views.

## Attribution & Third-Party Licenses

See [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md) for the full notice list.

### Libraries & Tooling
- **React** & **React DOM** (`^19.3.1`) — MIT License — [react.dev](https://react.dev)
- **JSZip** (`^3.10.2`) — MIT / GPL-3.0 dual license — [stuk.github.io/jszip](https://stuk.github.io/jszip/)
- **lru-cache** (`^11.6.8`) — see `THIRD_PARTY_NOTICES.md`
- **twgl.js** (`^7.0.7`) — see `THIRD_PARTY_NOTICES.md`
- **Vite** (`^6.4.6`) & **@vitejs/plugin-react** (`^4.7.0`) — MIT License — [vite.dev](https://vite.dev)
- **vite-plugin-singlefile** (`^2.3.4`) — MIT License — [github.com/richardtallent/vite-plugin-singlefile](https://github.com/richardtallent/vite-plugin-singlefile)
- **TypeScript** (`^7.1.2`) — Apache-2.0 License — [typescriptlang.org](https://www.typescriptlang.org)
- **Playwright** (`^1.66.1`, devDependency) — see `THIRD_PARTY_NOTICES.md`

### Fonts
- **Inter** (via `@fontsource/inter` `^6.0.1`) — SIL Open Font License 1.1 — Rasmus Andersson / [rsms.me/inter](https://rsms.me/inter/)

### Icons & Branding
- **UI Icons** (`download-simple.svg`, `file-zip.svg`, `upload-simple.svg`) — [Phosphor Icons](https://phosphoricons.com) — MIT License — Copyright (c) Phosphor Icons
- **3XAMER / SALTAIRE Logo & Branding** (`3XAMER_BannerLogo.png`, `3XAMER_Icon.ico`, `3XAMER_Icon.png`) — © SALTAIRE / 3XAMER

### Screenshot Assets
- **Catalina Livery (A319)** — Created by **Lyzekiel** (used in README preview screenshots)

## Status / Support

This is an internal tool shared **as-is**. This project is not actively maintained, nor are we monitoring issues or taking feature requests—feel free to fork it and adapt it to your own needs.

## License

This project is licensed under the **MIT License** — see the [LICENSE](./LICENSE) file for details.