# Offline Fonts & Air-Gap Icons (`INV-WF-12`)

ProjectBrain works **100% offline out-of-the-box** in air-gapped ODC / `dedicated_project` deployments with zero external CDN requests (`fonts.googleapis.com`, `fonts.gstatic.com`, and `cdnjs.cloudflare.com` are not required).

## How Out-of-the-Box Air-Gap Styling Works

1. **System Font Stacks (`../airgap-icons.css`)**
   - Defines local-first typography tokens on `:root`:
     - `--font-display`: `'Plus Jakarta Sans', 'IBM Plex Sans', system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif`
     - `--font-sans`: `'IBM Plex Sans', 'Plus Jakarta Sans', system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif`
     - `--font-mono`: `'JetBrains Mono', ui-monospace, 'Cascadia Code', SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', monospace`
   - If the workstation already has **IBM Plex Sans**, **Plus Jakarta Sans**, or **JetBrains Mono** installed locally, the browser uses them automatically. Otherwise it falls back cleanly to crisp native OS system fonts (`Segoe UI`, `San Francisco`, `Roboto`, `Cascadia Code`, `Consolas`, `Menlo`) with zero network calls.

2. **Offline Inline SVG Icon Engine (`../airgap-icons.css`)**
   - Replaces remote FontAwesome stylesheets and `.woff2` icon fonts with self-contained inline `data:image/svg+xml` CSS masks on `::before` using `background-color: currentColor`.
   - Covers every `.fa-solid` / `.fa-regular` / `.fa-brands` icon class used across the topbar, sidebar, Copilot, Doc Hub, CodeGraph, Admin Console, and Workflow Studio, plus a clean geometric fallback glyph (`--pb-icon-default`) so missing-glyph tofu boxes (`□`) never appear.
   - Fully compliant with strict `dedicated_project` CSP (`font-src 'self' data:; img-src 'self' data: blob:; script-src 'self';`).

3. **Zero-Inline-Script Theme Boot (`../../modules/theme_boot.js`)**
   - Externalizes pre-paint `meta[name="color-scheme"]` initialization so `script-src` does not need `'unsafe-inline'`.

---

## Optional: Self-Hosting Local `.woff2` Brand Fonts

If your ODC team wants identical pixel-for-pixel **IBM Plex Sans**, **Plus Jakarta Sans**, and **JetBrains Mono** rendering across Linux/Windows/macOS air-gapped workstations without installing OS fonts:

1. Download the `.woff2` font files on an approved staging machine (e.g., from your internal artifact mirror or Fontsource packages) and copy them into this directory:
   ```text
   src/projectbrain/server/static/vendor/fonts/
   ├── ibm-plex-sans-400.woff2
   ├── ibm-plex-sans-500.woff2
   ├── ibm-plex-sans-600.woff2
   ├── plus-jakarta-sans-600.woff2
   ├── plus-jakarta-sans-700.woff2
   ├── jetbrains-mono-400.woff2
   ├── jetbrains-mono-500.woff2
   └── jetbrains-mono-600.woff2
   ```

2. Add local `@font-face` declarations pointing to `./fonts/*.woff2` (relative to `vendor/airgap-icons.css`, served under `/static/vendor/fonts/` which satisfies `font-src 'self' data:`):
   ```css
   @font-face {
       font-family: 'IBM Plex Sans';
       src: url('./fonts/ibm-plex-sans-400.woff2') format('woff2');
       font-weight: 400;
       font-style: normal;
       font-display: swap;
   }

   @font-face {
       font-family: 'Plus Jakarta Sans';
       src: url('./fonts/plus-jakarta-sans-600.woff2') format('woff2');
       font-weight: 600;
       font-style: normal;
       font-display: swap;
   }

   @font-face {
       font-family: 'JetBrains Mono';
       src: url('./fonts/jetbrains-mono-400.woff2') format('woff2');
       font-weight: 400;
       font-style: normal;
       font-display: swap;
   }
   ```
   *(Repeat for weights `500`, `600`, `700` as needed.)*

3. Verify zero external requests in browser DevTools → **Network** tab (filter by `-domain:localhost` / inspect CSP violations in **Console**).
