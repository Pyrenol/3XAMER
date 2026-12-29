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
  </p>
</div>

---

A client-side **WebGL2 ST-map aircraft livery viewer** built for **SALTAIRE**. Load an exported 3XAMER `.zip` package, preview custom livery textures across all 10 orthographic and isometric views, organize materials into livery groups, and export full-resolution PNGs—all locally in the browser with no raw 3D models required.

## Screenshots

<p align="center">
  <img src="./docs/examer-main-sc.png" alt="3XAMER Viewer Main Preview" width="100%" />
  <sub><em>Catalina livery featured in screenshots by <strong>Lyzekiel</strong>.</em></sub>
</p>

| Full-Res Inspect Mode | Config Editor / Start Screen |
| :---: | :---: |
| ![Inspect Mode](./docs/examer-preview-sc.png) | ![Config Editor](./docs/examer-config-sc.png) |

## Features

- **100% Client-Side & Offline-Ready:** Runs entirely in the browser using WebGL2 and bundles fonts (`Inter`, `Roboto`) and assets into a single HTML file via `vite-plugin-singlefile`.
- **Package Validation:** Drop a `.zip` anywhere on the start screen (or browse for one). Supports `manifest.json` schema `v1.0` and `v1.1`, validates all 10 expected views, rejects raw 3D formats (`.blend`, `.obj`, `.fbx`, `.glb`, `.gltf`, `.dae`, `.stl`), and verifies SHA-256 checksums when provided in a secure context.
- **Live Livery Preview:** Upload or drag-and-drop image textures onto livery groups or individual unassigned UV sheets. Switch between **Cel**, **Smooth**, **Flat**, **Sheets**, and **UV** render modes, toggle **Base** / **Clay** fallback, and switch between **Dark** / **Light** transparency backdrops (saved to `localStorage`).
- **Auto-Framed Hero Views & Full-Res Inspect:** `left` and `right` orthographic previews render at full clamped GPU resolution and auto-crop to the aircraft silhouette. Click any card to open the full-resolution inspector with pan/zoom, crisp-pixel toggle, auto-fit framing, and PNG export.
- **Keyboard Navigation:** Use **Arrow keys** (`←` `→` `↑` `↓`) to move across preview cards, **Enter** to inspect, **`←` / `→`** to cycle views inside the modal, and **Esc** to close.
- **Built-in Config Editor:** Rename the manifest (`aircraft_name`), create/rename/delete livery groups, **Locate** materials directly on the aircraft, import/export manifest JSON, and repack an updated `_grouped.zip` (keeping `manifest.json` at the archive root).

## Getting Started

Grab the standalone build from the [**Releases**](https://github.com/Pyrenol/3XAMER/releases/latest) page, or run locally from source:

```bash
cd 3xamer-viewer
npm install
npm run dev
```

### Production Build

```bash
npm run build
npm run preview
```

Outputs a self-contained single-file build to `dist/`.

### Blender Exporter (`xporter_3xamer`)

- **Install from Release:** Download `xporter_3xamer-blender-plugin-<tag>.zip` from [**Releases**](https://github.com/Pyrenol/3XAMER/releases/latest), then in Blender go to **Edit → Preferences → Add-ons → Install from Disk** and select the `.zip`.
- **Build from Source:** Zip the `xporter_3xamer/` folder with `xporter_3xamer/` as the top-level directory inside the archive (excluding `__pycache__/` and `*.pyc`), then install it in Blender the same way.

## Expected Package Format

Exported `.zip` archives must include `manifest.json` at the root (schema `1.0` or `1.1`) along with the texture passes for all 10 views:

- **Orthographic:** `left`, `right`, `top`, `bottom`, `front`, `rear`
- **Isometric:** `iso_front_top_left`, `iso_front_top_right`, `iso_rear_bottom_left`, `iso_rear_bottom_right`

## Attribution & Third-Party Licenses

See [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md) for the full notice list.

### Libraries & Tooling
- **React** & **React DOM** (`^19.3.1`) — MIT License — [react.dev](https://react.dev)
- **JSZip** (`^3.10.2`) — MIT / GPL-3.0 dual license — [stuk.github.io/jszip](https://stuk.github.io/jszip/)
- **Vite** (`^6.4.6`) & **@vitejs/plugin-react** (`^4.7.0`) — MIT License — [vite.dev](https://vite.dev)
- **vite-plugin-singlefile** (`^2.3.4`) — MIT License — [github.com/richardtallent/vite-plugin-singlefile](https://github.com/richardtallent/vite-plugin-singlefile)
- **TypeScript** (`^7.1.2`) — Apache-2.0 License — [typescriptlang.org](https://www.typescriptlang.org)

### Fonts
- **Inter** (via `@fontsource/inter` `^6.0.1`) — SIL Open Font License 1.1 — Rasmus Andersson / [rsms.me/inter](https://rsms.me/inter/)
- **Roboto** (via `@fontsource/roboto` `^6.0.1`) — Apache-2.0 License — Google / [fonts.google.com/specimen/Roboto](https://fonts.google.com/specimen/Roboto)

### Icons & Branding
- **UI Icons** (`download-simple.svg`, `file-zip.svg`, `upload-simple.svg`) — [Phosphor Icons](https://phosphoricons.com) — MIT License — Copyright (c) Phosphor Icons[cite: 14]
- **3XAMER / SALTAIRE Logo & Branding** (`3XAMER_BannerLogo.png`, `3XAMER_Icon.ico`, `3XAMER_Icon.png`) — © SALTAIRE / 3XAMER

### Screenshot Assets
- **Catalina Livery (A319)** — Created by **Lyzekiel** (used in README preview screenshots)

## Status / Support

This is an internal tool shared **as-is**. This project is not actively maintained, nor are we monitoring issues or taking feature requests—feel free to fork it and adapt it to your own needs.

## License

This project is licensed under the **MIT License** — see the [LICENSE](./LICENSE) file for details.