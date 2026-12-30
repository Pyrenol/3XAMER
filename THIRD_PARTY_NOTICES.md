# Third-Party Notices

This repository contains and references third-party software, fonts, icons, and assets. Their respective licenses and notices are summarized below.

## npm Dependencies (`3xamer-viewer`)

### Runtime Dependencies
- **React & React DOM** (`^19.3.1`) — MIT License — https://react.dev
- **JSZip** (`^3.10.2`) — Dual-licensed under MIT License or GPL-3.0 — https://stuk.github.io/jszip/
- **lru-cache** (`^11.6.8`) — BlueOak-1.0.0 License — https://github.com/isaacs/node-lru-cache
- **twgl.js** (`^7.0.7`) — MIT License — https://twgljs.org/

### Development Dependencies
- **Vite** (`^6.4.6`) — MIT License — https://vite.dev
- **@vitejs/plugin-react** (`^4.7.0`) — MIT License — https://github.com/vitejs/vite-plugin-react
- **vite-plugin-singlefile** (`^2.3.4`) — MIT License — https://github.com/richardtallent/vite-plugin-singlefile
- **TypeScript** (`^7.1.2`) — Apache License 2.0 — https://www.typescriptlang.org
- **Playwright** (`^1.66.1`) — Apache License 2.0 — https://playwright.dev/
- **@types/react** (`^19.3.4`) & **@types/react-dom** (`^19.3.0`) — MIT License — https://definitelytyped.org

## Fonts

- **Inter** (`@fontsource/inter` `^6.0.1`) — SIL Open Font License 1.1 — Copyright (c) The Inter Project Authors — https://rsms.me/inter/

*(Note: `@fontsource/roboto` is no longer bundled as a dependency; `"Roboto"` remains only as a CSS fallback font name in `3xamer-viewer/src/index.css`.)*

## Icons & Branding

- **UI Icons** (`3xamer-viewer/assets/download-simple.svg`, `file-zip.svg`, `upload-simple.svg`) — [Phosphor Icons](https://phosphoricons.com) — MIT License — Copyright (c) Phosphor Icons — https://github.com/phosphor-icons/core
- **3XAMER / SALTAIRE Branding** (`3XAMER_BannerLogo.png`, `3XAMER_Icon.ico`, `3XAMER_Icon.png`) — Copyright (c) SALTAIRE / 3XAMER.

## Screenshot & Sample Assets

- **Catalina Livery (A319)** featured in README screenshots — Created by **Lyzekiel**. Used with attribution for documentation/preview purposes.

## Python / Blender Exporter (`xporter_3xamer`)

- `xporter_3xamer` does not vendor third-party Python packages in the add-on archive. It imports only Python standard library modules (`datetime`, `hashlib`, `importlib`, `json`, `math`, `os`, `re`, `shutil`, `struct`, `tempfile`, `time`, `traceback`, `zlib`) along with runtime APIs provided by the user's Blender installation (`bpy`, `mathutils`, and Blender's bundled `numpy`).