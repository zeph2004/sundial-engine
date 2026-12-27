# Swappable Brand Assets Contract (`public/brand/`)

All product brand marks across the web UI, browser favicon, and ReportLab A4 PDF exports are loaded strictly from this directory by fixed filename. **Overwriting these files swaps the logo everywhere with zero code changes.**

## Required Files

| Filename | Surface / Context | Palette Rules |
| :--- | :--- | :--- |
| `mark-light.svg` | Light surfaces (`#FFFFFF`, `#F4F4F5`) | `#0A0A0A` ink structure + `#FFD400` sunlit wedge (with `#0A0A0A` keyline if adjacent to white) |
| `mark-dark.svg` | Dark chrome (`#0A0A0A` Studio top bar) | `#FFFFFF` dial/gnomon + `#FFD400` sunlit wedge |
| `mark-print.svg` | Monochrome laser print & ReportLab PDF | `#000000` ink + `#CCCCCC` / diagonal hatch (100% legible in grayscale) |
| `favicon.svg` | Browser tab icon (`16x16`, `32x32`) | High-contrast square `#0A0A0A` backdrop + bold `#FFFFFF` / `#FFD400` mark |
| `mark-print.png` *(optional)* | Complex final PDF artwork override | Transparent 300+ DPI monochrome PNG (`>= 256x256 px`); if present, ReportLab prefers `mark-print.png` over `mark-print.svg` |

## Export Guidelines (Figma / Illustrator)

1. **Artboard & `viewBox`:** Use a square `1:1` artboard with an integer `viewBox` (e.g., `viewBox="0 0 64 64"` or `viewBox="0 0 128 128"`). Keep generous outer padding so the mark sits comfortably inside `<BrandMark />` (`object-fit: contain`).
2. **Convert text to outlines:** Never rely on external `<text>` fonts inside SVGs.
3. **No embedded bitmaps or heavy filters:** Avoid `<image>`, `<filter>`, drop shadows, or Gaussian blurs inside SVG files.
4. **ReportLab PDF compatibility:**
   - The backend PDF exporter reads `BRAND_ASSETS_DIR` (defaults to `frontend/public/brand`).
   - Simple vector SVGs using standard primitives (`<circle>`, `<rect>`, `<line>`, `<polygon>`, `<polyline>`, `<path>`) render directly as crisp vectors inside the PDF.
   - If your final bespoke logo uses complex Bezier artwork or custom SVG filters, also export a high-res monochrome `mark-print.png` into this directory—the PDF generator picks it up automatically with zero code edits.
