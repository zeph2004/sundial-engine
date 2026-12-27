from __future__ import annotations

import io
import logging
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape

from reportlab.graphics import renderPDF
from reportlab.graphics.shapes import (
    Circle,
    Drawing,
    Ellipse,
    Line,
    Path as RLPath,
    Polygon,
    PolyLine,
    Rect,
)
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import registerFontFamily
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as pdf_canvas
from reportlab.platypus import (
    Flowable,
    Image as RLImage,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from src.api.routes_solve import build_public_sessions_list
from src.api.state import DEFAULT_BRANDING

logger = logging.getLogger(__name__)

VALID_LENSES = ("cohort", "lecturer", "venue")

# ---------------------------------------------------------------------------
# Sundial v2.1 Clean Minimal Noticeboard Print Palette (B&W-Safe Hierarchy)
# ---------------------------------------------------------------------------
COL_INK = colors.HexColor("#0F172A")          # Primary text & outer frame
COL_BLACK = colors.HexColor("#000000")        # Pure black for monochrome mode
COL_VENUE = colors.HexColor("#1E293B")        # Secondary cell line (room / venue)
COL_DAY_TEXT = colors.HexColor("#334155")     # Day struts & period header labels
COL_LECTURER = colors.HexColor("#475569")     # Tertiary cell line (lecturer)
COL_MUTED = colors.HexColor("#64748B")        # Break labels, quiet tags, footer
COL_GRID_INNER = colors.HexColor("#CBD5E1")   # Quiet 0.35pt internal gridlines
COL_SURFACE_SUBTLE = colors.HexColor("#F8FAFC")  # Header badge, day struts, legend strip
COL_BREAK_BG = colors.HexColor("#F4F5F7")     # Quiet light-gray break columns
COL_PAPER = colors.HexColor("#FFFFFF")        # Primary print ground & Lecture cells
COL_LAB_BG = colors.HexColor("#EEF2F6")       # ~6% cool tint for Lab / Practical
COL_LAB_BAR = colors.HexColor("#1D4ED8")      # Thin 1.5pt Lab left accent bar
COL_TUT_BG = colors.HexColor("#F0F7F6")       # Soft neutral-teal tint for Tutorial
COL_TUT_BAR = colors.HexColor("#0F766E")      # Thin 1.5pt Tutorial left accent bar
COL_YELLOW_ACCENT = colors.HexColor("#FFD400")  # Restrained header accent underline only
COL_PIN_BG = colors.HexColor("#FFF8DB")       # Subtle pinned tag wash (#0F172A outline)

# Minimum allowed print font size floor (BRAND_GUIDELINES.md §6)
MIN_PDF_FONT_SIZE = 8.0

# ---------------------------------------------------------------------------
# Font Resolution (Bundled IBM Plex Sans if present, otherwise Helvetica)
# ---------------------------------------------------------------------------
FONT_SANS = "Helvetica"
FONT_SANS_BOLD = "Helvetica-Bold"
FONT_MONO = "Helvetica"
FONT_MONO_BOLD = "Helvetica-Bold"

_FONTS_INITIALIZED = False


def _ensure_fonts_registered() -> Tuple[str, str, str, str]:
    """
    Registers bundled IBM Plex Sans / Mono TTF files if present locally under
    BRAND_FONTS_DIR or <repo_root>/assets/fonts; otherwise uses ReportLab's
    built-in Helvetica / Helvetica-Bold consistently across the sheet.
    """
    global FONT_SANS, FONT_SANS_BOLD, FONT_MONO, FONT_MONO_BOLD, _FONTS_INITIALIZED
    if _FONTS_INITIALIZED:
        return FONT_SANS, FONT_SANS_BOLD, FONT_MONO, FONT_MONO_BOLD

    _FONTS_INITIALIZED = True
    env_fonts_dir = os.environ.get("BRAND_FONTS_DIR", "").strip()
    candidates = (
        [Path(env_fonts_dir)]
        if env_fonts_dir
        else [Path(__file__).resolve().parents[2] / "assets" / "fonts"]
    )
    font_map = {
        "IBMPlexSans": "IBMPlexSans-Regular.ttf",
        "IBMPlexSans-Bold": "IBMPlexSans-Bold.ttf",
        "IBMPlexMono": "IBMPlexMono-Regular.ttf",
        "IBMPlexMono-Bold": "IBMPlexMono-Bold.ttf",
    }
    for folder in candidates:
        if not folder.exists() or not folder.is_dir():
            continue
        registered: Dict[str, str] = {}
        for font_name, filename in font_map.items():
            fpath = folder / filename
            if fpath.is_file():
                try:
                    pdfmetrics.registerFont(TTFont(font_name, str(fpath)))
                    registered[font_name] = font_name
                except Exception as exc:
                    logger.warning("Failed to register font %s: %s", fpath, exc)
        if "IBMPlexSans" in registered and "IBMPlexSans-Bold" in registered:
            FONT_SANS = "IBMPlexSans"
            FONT_SANS_BOLD = "IBMPlexSans-Bold"
            FONT_MONO = "IBMPlexSans"
            FONT_MONO_BOLD = "IBMPlexSans-Bold"
            try:
                registerFontFamily(
                    "IBMPlexSans",
                    normal="IBMPlexSans",
                    bold="IBMPlexSans-Bold",
                    italic="IBMPlexSans",
                    boldItalic="IBMPlexSans-Bold",
                )
            except Exception:
                pass
        if "IBMPlexMono" in registered and "IBMPlexMono-Bold" in registered:
            FONT_MONO = "IBMPlexMono"
            FONT_MONO_BOLD = "IBMPlexMono-Bold"
        break

    return FONT_SANS, FONT_SANS_BOLD, FONT_MONO, FONT_MONO_BOLD


# ---------------------------------------------------------------------------
# Shared Cell & Legend Visual Style Spec (Single Source of Truth)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class CellVisualSpec:
    kind: str
    short_tag: str
    bg_color: Any
    left_bar_color: Optional[Any]
    left_bar_width: float = 1.5


def classify_session_type(session_type: str) -> str:
    lower = str(session_type or "").lower()
    if any(k in lower for k in ("lab", "practical", "computer")):
        return "lab"
    if any(k in lower for k in ("tutorial", "workshop", "seminar")):
        return "tutorial"
    return "lecture"


def get_cell_visual_style(session_kind: str, *, monochrome: bool = False) -> CellVisualSpec:
    """
    Single visual-style helper shared by BOTH timetable grid cells AND the
    legend strip swatches so screen/print keys can never drift out of sync.
    """
    if session_kind == "lab":
        return CellVisualSpec(
            kind="lab",
            short_tag="LAB",
            bg_color=COL_LAB_BG,
            left_bar_color=COL_LECTURER if monochrome else COL_LAB_BAR,
            left_bar_width=1.5,
        )
    if session_kind == "tutorial":
        return CellVisualSpec(
            kind="tutorial",
            short_tag="TUT",
            bg_color=COL_SURFACE_SUBTLE if monochrome else COL_TUT_BG,
            left_bar_color=COL_MUTED if monochrome else COL_TUT_BAR,
            left_bar_width=1.5,
        )
    return CellVisualSpec(
        kind="lecture",
        short_tag="LEC",
        bg_color=COL_PAPER,
        left_bar_color=None,
        left_bar_width=0.0,
    )


# ---------------------------------------------------------------------------
# Swappable Brand Mark Loader (BRAND_ASSETS_DIR -> mark-print.png | mark-print.svg)
# ---------------------------------------------------------------------------
_DEFAULT_BRAND_ASSETS_DIR = Path(__file__).resolve().parents[2] / "frontend" / "public" / "brand"

_SAFE_SVG_CONTAINER_TAGS = {"svg", "g", "title", "desc", "defs"}
_SAFE_SVG_SHAPE_TAGS = {"circle", "ellipse", "rect", "line", "polygon", "polyline", "path"}
_UNSUPPORTED_PATH_COMMANDS = set("CcSsQqTtAa")


def resolve_brand_assets_dir(assets_dir: Optional[Path] = None) -> Path:
    """Resolves the active brand assets directory (explicit arg > BRAND_ASSETS_DIR > default)."""
    if assets_dir is not None:
        return Path(assets_dir)
    env_dir = os.environ.get("BRAND_ASSETS_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return _DEFAULT_BRAND_ASSETS_DIR


def _make_placeholder_mark_drawing(size_pt: float) -> Drawing:
    """Graceful blank square placeholder box used if brand assets are missing or unsupported."""
    d = Drawing(size_pt, size_pt)
    d.add(
        Rect(
            0.5,
            0.5,
            max(1.0, size_pt - 1.0),
            max(1.0, size_pt - 1.0),
            fillColor=COL_PAPER,
            strokeColor=COL_GRID_INNER,
            strokeWidth=0.5,
        )
    )
    return d


def _strip_svg_ns(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _parse_svg_color(raw: Optional[str], default: Optional[Any] = None) -> Optional[Any]:
    if raw is None:
        return default
    val = raw.strip()
    if not val or val.lower() == "none":
        return None
    if val.lower().startswith("url("):
        return None
    try:
        return colors.toColor(val)
    except Exception:
        return default


def _parse_svg_float(raw: Optional[str], default: float = 0.0) -> float:
    if raw is None:
        return default
    cleaned = re.sub(r"(px|pt|mm|cm|in|%)$", "", raw.strip(), flags=re.IGNORECASE)
    try:
        return float(cleaned)
    except ValueError:
        return default


def _parse_svg_points(raw: str) -> List[Tuple[float, float]]:
    nums = [float(m) for m in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", raw or "")]
    pts: List[Tuple[float, float]] = []
    for idx in range(0, len(nums) - 1, 2):
        pts.append((nums[idx], nums[idx + 1]))
    return pts


def _parse_simple_svg_path(
    d_attr: str,
    vb_x: float,
    vb_y: float,
    vb_h: float,
    scale: float,
    fill_color: Optional[Any],
    stroke_color: Optional[Any],
    stroke_width: float,
) -> Optional[RLPath]:
    """Parses straight-segment SVG paths (M/m, L/l, H/h, V/v, Z/z); returns None if curves appear."""
    tokens = re.findall(
        r"[A-Za-z]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?",
        d_attr or "",
    )
    if not tokens:
        return None

    for tok in tokens:
        if len(tok) == 1 and tok in _UNSUPPORTED_PATH_COMMANDS:
            return None

    rl_path = RLPath(
        fillColor=fill_color,
        strokeColor=stroke_color,
        strokeWidth=stroke_width,
    )

    def tx(x: float) -> float:
        return (x - vb_x) * scale

    def ty(y: float) -> float:
        return (vb_h - (y - vb_y)) * scale

    idx = 0
    cmd = ""
    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok.isalpha():
            cmd = tok
            idx += 1
            if cmd in ("Z", "z"):
                rl_path.closePath()
                cx, cy = sx, sy
            continue

        if not cmd:
            return None

        if cmd in ("M", "m"):
            x = float(tokens[idx])
            y = float(tokens[idx + 1])
            idx += 2
            if cmd == "m":
                cx += x
                cy += y
            else:
                cx, cy = x, y
            sx, sy = cx, cy
            rl_path.moveTo(tx(cx), ty(cy))
            cmd = "l" if cmd == "m" else "L"
        elif cmd in ("L", "l"):
            x = float(tokens[idx])
            y = float(tokens[idx + 1])
            idx += 2
            if cmd == "l":
                cx += x
                cy += y
            else:
                cx, cy = x, y
            rl_path.lineTo(tx(cx), ty(cy))
        elif cmd in ("H", "h"):
            x = float(tokens[idx])
            idx += 1
            cx = cx + x if cmd == "h" else x
            rl_path.lineTo(tx(cx), ty(cy))
        elif cmd in ("V", "v"):
            y = float(tokens[idx])
            idx += 1
            cy = cy + y if cmd == "v" else y
            rl_path.lineTo(tx(cx), ty(cy))
        else:
            return None

    return rl_path


def _parse_svg_to_drawing(svg_path: Path, size_pt: float) -> Optional[Drawing]:
    """
    Converts a simple vector SVG file into a ReportLab Drawing using svglib if
    available, or a zero-dependency stdlib ElementTree subset parser.
    Returns None if the SVG contains unsupported features or fails to parse.
    """
    try:
        from svglib.svglib import svg2rlg  # type: ignore

        drawing = svg2rlg(str(svg_path))
        if drawing is not None and drawing.width > 0 and drawing.height > 0:
            scale = min(size_pt / drawing.width, size_pt / drawing.height)
            drawing.scale(scale, scale)
            drawing.width = drawing.width * scale
            drawing.height = drawing.height * scale
            return drawing
    except ImportError:
        pass
    except Exception as exc:
        logger.warning("svglib failed to render %s (%s); falling back to stdlib parser.", svg_path, exc)

    try:
        tree = ET.parse(str(svg_path))
        root = tree.getroot()
    except Exception as exc:
        logger.warning("Failed to parse SVG XML %s: %s", svg_path, exc)
        return None

    if _strip_svg_ns(root.tag) != "svg":
        logger.warning("Invalid SVG root element <%s> in %s", root.tag, svg_path)
        return None

    vb_raw = root.attrib.get("viewBox")
    if vb_raw:
        vb_parts = [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)", vb_raw)]
        if len(vb_parts) != 4 or vb_parts[2] <= 0 or vb_parts[3] <= 0:
            logger.warning("Invalid SVG viewBox '%s' in %s", vb_raw, svg_path)
            return None
        vb_x, vb_y, vb_w, vb_h = vb_parts
    else:
        vb_x, vb_y = 0.0, 0.0
        vb_w = _parse_svg_float(root.attrib.get("width"), 64.0)
        vb_h = _parse_svg_float(root.attrib.get("height"), 64.0)
        if vb_w <= 0 or vb_h <= 0:
            return None

    for elem in root.iter():
        tag_name = _strip_svg_ns(elem.tag)
        if tag_name not in _SAFE_SVG_CONTAINER_TAGS and tag_name not in _SAFE_SVG_SHAPE_TAGS:
            logger.warning(
                "Unsupported SVG element <%s> in %s without svglib/mark-print.png; "
                "using placeholder box.",
                tag_name,
                svg_path,
            )
            return None

    scale = min(size_pt / vb_w, size_pt / vb_h)
    draw_w = vb_w * scale
    draw_h = vb_h * scale
    drawing = Drawing(draw_w, draw_h)

    def tx(x: float) -> float:
        return (x - vb_x) * scale

    def ty(y: float) -> float:
        return (vb_h - (y - vb_y)) * scale

    def _walk(node: ET.Element, inherited: Dict[str, Optional[str]]) -> bool:
        tag = _strip_svg_ns(node.tag)
        if tag in ("title", "desc", "defs"):
            return True

        style = dict(inherited)
        for attr in ("fill", "stroke", "stroke-width", "stroke-linecap", "stroke-dasharray"):
            if attr in node.attrib:
                style[attr] = node.attrib[attr]

        if tag in ("svg", "g"):
            for child in list(node):
                if not _walk(child, style):
                    return False
            return True

        fill_col = _parse_svg_color(style.get("fill"), default=COL_BLACK)
        stroke_col = _parse_svg_color(style.get("stroke"), default=None)
        raw_sw = _parse_svg_float(style.get("stroke-width"), 1.0)
        stroke_w = max(0.25, raw_sw * scale) if stroke_col is not None else 0.0

        dash_raw = style.get("stroke-dasharray")
        dash_arr = None
        if dash_raw and dash_raw.strip().lower() != "none":
            vals = [max(0.5, float(v) * scale) for v in re.findall(r"\d+\.?\d*", dash_raw)]
            if vals:
                dash_arr = vals

        if tag == "circle":
            cx = _parse_svg_float(node.attrib.get("cx"))
            cy = _parse_svg_float(node.attrib.get("cy"))
            r = _parse_svg_float(node.attrib.get("r"))
            drawing.add(
                Circle(
                    tx(cx),
                    ty(cy),
                    r * scale,
                    fillColor=fill_col,
                    strokeColor=stroke_col,
                    strokeWidth=stroke_w,
                    strokeDashArray=dash_arr,
                )
            )
        elif tag == "ellipse":
            cx = _parse_svg_float(node.attrib.get("cx"))
            cy = _parse_svg_float(node.attrib.get("cy"))
            rx = _parse_svg_float(node.attrib.get("rx"))
            ry = _parse_svg_float(node.attrib.get("ry"))
            drawing.add(
                Ellipse(
                    tx(cx),
                    ty(cy),
                    rx * scale,
                    ry * scale,
                    fillColor=fill_col,
                    strokeColor=stroke_col,
                    strokeWidth=stroke_w,
                )
            )
        elif tag == "rect":
            x = _parse_svg_float(node.attrib.get("x"))
            y = _parse_svg_float(node.attrib.get("y"))
            w = _parse_svg_float(node.attrib.get("width"))
            h = _parse_svg_float(node.attrib.get("height"))
            rx = _parse_svg_float(node.attrib.get("rx"))
            ry = _parse_svg_float(node.attrib.get("ry"), rx)
            drawing.add(
                Rect(
                    tx(x),
                    ty(y + h),
                    w * scale,
                    h * scale,
                    rx=rx * scale,
                    ry=ry * scale,
                    fillColor=fill_col,
                    strokeColor=stroke_col,
                    strokeWidth=stroke_w,
                    strokeDashArray=dash_arr,
                )
            )
        elif tag == "line":
            x1 = _parse_svg_float(node.attrib.get("x1"))
            y1 = _parse_svg_float(node.attrib.get("y1"))
            x2 = _parse_svg_float(node.attrib.get("x2"))
            y2 = _parse_svg_float(node.attrib.get("y2"))
            drawing.add(
                Line(
                    tx(x1),
                    ty(y1),
                    tx(x2),
                    ty(y2),
                    strokeColor=stroke_col or COL_BLACK,
                    strokeWidth=stroke_w or max(0.4, scale),
                    strokeDashArray=dash_arr,
                )
            )
        elif tag == "polygon":
            pts = _parse_svg_points(node.attrib.get("points", ""))
            if pts:
                flat: List[float] = []
                for px, py in pts:
                    flat.extend([tx(px), ty(py)])
                drawing.add(
                    Polygon(
                        flat,
                        fillColor=fill_col,
                        strokeColor=stroke_col,
                        strokeWidth=stroke_w,
                    )
                )
        elif tag == "polyline":
            pts = _parse_svg_points(node.attrib.get("points", ""))
            if pts:
                flat = []
                for px, py in pts:
                    flat.extend([tx(px), ty(py)])
                drawing.add(
                    PolyLine(
                        flat,
                        strokeColor=stroke_col or COL_BLACK,
                        strokeWidth=stroke_w or max(0.4, scale),
                    )
                )
        elif tag == "path":
            rl_path = _parse_simple_svg_path(
                node.attrib.get("d", ""),
                vb_x=vb_x,
                vb_y=vb_y,
                vb_h=vb_h,
                scale=scale,
                fill_color=fill_col,
                stroke_color=stroke_col,
                stroke_width=stroke_w,
            )
            if rl_path is None:
                logger.warning(
                    "Unsupported SVG <path> commands in %s without svglib/mark-print.png; "
                    "using placeholder box.",
                    svg_path,
                )
                return False
            drawing.add(rl_path)

        return True

    if not _walk(root, {"fill": "none", "stroke": None, "stroke-width": "1"}):
        return None

    if not drawing.contents:
        return None
    return drawing


def load_brand_mark_flowable(
    size_pt: float = 28.0,
    assets_dir: Optional[Path] = None,
) -> Flowable:
    """
    Loads the swappable print brand mark from BRAND_ASSETS_DIR in priority order:
      1. mark-print.png (raster drop-in for complex final artwork)
      2. mark-print.svg (vector subset parsed dynamically — zero hardcoded paths)
      3. Graceful blank square placeholder Drawing (logged warning, never raises)
    """
    folder = resolve_brand_assets_dir(assets_dir)

    png_path = folder / "mark-print.png"
    if png_path.is_file():
        try:
            reader = ImageReader(str(png_path))
            iw, ih = reader.getSize()
            if iw > 0 and ih > 0:
                scale = min(size_pt / iw, size_pt / ih)
                return RLImage(str(png_path), width=iw * scale, height=ih * scale)
        except Exception as exc:
            logger.warning("Failed to load %s: %s", png_path, exc)

    svg_path = folder / "mark-print.svg"
    if svg_path.is_file():
        drawing = _parse_svg_to_drawing(svg_path, size_pt=size_pt)
        if drawing is not None:
            return drawing
        return _make_placeholder_mark_drawing(size_pt)

    logger.warning(
        "No mark-print.png or mark-print.svg found in BRAND_ASSETS_DIR (%s); "
        "rendering placeholder box.",
        folder,
    )
    return _make_placeholder_mark_drawing(size_pt)


def _draw_brand_mark_on_canvas(
    canv: pdf_canvas.Canvas,
    mark: Flowable,
    x: float,
    y: float,
) -> None:
    """Renders either a Drawing or RLImage brand mark directly onto a PDF canvas."""
    if isinstance(mark, Drawing):
        renderPDF.draw(mark, canv, x, y)
    elif isinstance(mark, RLImage):
        try:
            canv.drawImage(
                mark.filename,
                x,
                y,
                width=mark.drawWidth,
                height=mark.drawHeight,
                mask="auto",
                preserveAspectRatio=True,
            )
        except Exception as exc:
            logger.warning("Could not draw footer raster brand mark: %s", exc)


# ---------------------------------------------------------------------------
# Clean Text Fitting & Lecturer Shortening Helpers (Zero Overflow)
# ---------------------------------------------------------------------------
def _truncate_text(text: str, font_name: str, font_size: float, max_width: float) -> str:
    """Truncates text with an ellipsis so it fits strictly inside `max_width`."""
    cleaned = " ".join(str(text or "").split())
    if not cleaned or max_width <= 4.0:
        return ""
    if pdfmetrics.stringWidth(cleaned, font_name, font_size) <= max_width:
        return cleaned

    ell = "…"
    ell_w = pdfmetrics.stringWidth(ell, font_name, font_size)
    if ell_w >= max_width:
        return ""

    lo, hi = 0, len(cleaned)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        candidate = cleaned[:mid].rstrip(" ,.;:-/") + ell
        if pdfmetrics.stringWidth(candidate, font_name, font_size) <= max_width:
            lo = mid
        else:
            hi = mid - 1
    if lo <= 0:
        return cleaned[:1] + ell if pdfmetrics.stringWidth(cleaned[:1] + ell, font_name, font_size) <= max_width else ""
    return cleaned[:lo].rstrip(" ,.;:-/") + ell


def _shorten_single_name(name: str) -> str:
    """Converts 'First Middle Surname' -> 'F. Surname' (preserving honorifics cleanly)."""
    tokens = [t for t in str(name or "").strip().split() if t]
    if len(tokens) <= 1:
        return " ".join(tokens)
    honorifics = {"dr", "dr.", "prof", "prof.", "eng", "eng.", "mr", "mr.", "ms", "ms.", "mrs", "mrs."}
    start_idx = 1 if tokens[0].lower() in honorifics and len(tokens) >= 3 else 0
    first = tokens[start_idx]
    surname = tokens[-1]
    initial = first[0].upper() + "."
    return f"{initial} {surname}"


def format_lecturer_line(
    lecturers: List[str],
    font_name: str,
    font_size: float,
    max_width: float,
) -> str:
    """
    Formats lecturer name(s) cleanly to fit `max_width` on a single line:
      1. Full comma-separated names if they fit.
      2. First-initial + surname format (e.g., 'A. Smith, B. Jones') if needed.
      3. Primary shortened name + '+N' if multiple co-lecturers exceed width.
      4. Graceful ellipsis truncation as final guard.
    """
    names = [" ".join(str(x).split()) for x in (lecturers or []) if str(x).strip()]
    if not names:
        return "TBA"

    full = ", ".join(names)
    if pdfmetrics.stringWidth(full, font_name, font_size) <= max_width:
        return full

    shortened = [_shorten_single_name(n) for n in names]
    short_joined = ", ".join(shortened)
    if pdfmetrics.stringWidth(short_joined, font_name, font_size) <= max_width:
        return short_joined

    if len(shortened) > 1:
        compact = f"{shortened[0]} +{len(shortened) - 1}"
        if pdfmetrics.stringWidth(compact, font_name, font_size) <= max_width:
            return compact
        return _truncate_text(compact, font_name, font_size, max_width)

    return _truncate_text(shortened[0], font_name, font_size, max_width)


def _format_entity_list(items: List[str], font_name: str, font_size: float, max_width: float) -> str:
    cleaned = [" ".join(str(x).split()) for x in (items or []) if str(x).strip()]
    if not cleaned:
        return "—"
    joined = ", ".join(cleaned)
    if pdfmetrics.stringWidth(joined, font_name, font_size) <= max_width:
        return joined
    if len(cleaned) > 1:
        compact = f"{cleaned[0]} +{len(cleaned) - 1}"
        if pdfmetrics.stringWidth(compact, font_name, font_size) <= max_width:
            return compact
        return _truncate_text(compact, font_name, font_size, max_width)
    return _truncate_text(cleaned[0], font_name, font_size, max_width)


# ---------------------------------------------------------------------------
# Clean Print Flowables (Calm Hierarchy, Zero Hatching, Zero Dashed Jitter)
# ---------------------------------------------------------------------------
class HeaderAccentRule(Flowable):
    """Quiet 0.75pt divider rule with a restrained 1.5pt brand accent underline on the left."""

    def __init__(self, width: float, accent_width: float = 52 * mm, monochrome: bool = False) -> None:
        super().__init__()
        self.width = width
        self.accent_width = min(width, accent_width)
        self.height = 3.0
        self.monochrome = monochrome

    def draw(self) -> None:
        c = self.canv
        c.saveState()
        c.setStrokeColor(COL_GRID_INNER)
        c.setLineWidth(0.75)
        c.line(0, 1.5, self.width, 1.5)
        c.setStrokeColor(COL_BLACK if self.monochrome else COL_YELLOW_ACCENT)
        c.setLineWidth(1.5)
        c.line(0, 1.5, self.accent_width, 1.5)
        c.restoreState()


class VerticalBreakLabel(Flowable):
    """Quiet vertically rotated label ('TEA' / 'LUNCH') centered inside a soft break column."""

    def __init__(self, text: str, font_size: float = MIN_PDF_FONT_SIZE) -> None:
        super().__init__()
        self.text = text
        self.font_size = max(MIN_PDF_FONT_SIZE, float(font_size))
        self.width = self.font_size + 5.0
        self.height = max(28.0, len(text) * (self.font_size * 0.85) + 10.0)

    def draw(self) -> None:
        _, font_bold, _, _ = _ensure_fonts_registered()
        self.canv.saveState()
        self.canv.setFont(font_bold, self.font_size)
        self.canv.setFillColor(COL_MUTED)
        spaced = " ".join(self.text.upper())
        self.canv.translate(self.width / 2.0 + self.font_size * 0.32, self.height / 2.0)
        self.canv.rotate(90)
        self.canv.drawCentredString(0, 0, spaced)
        self.canv.restoreState()


class SessionCellFlowable(Flowable):
    """
    Renders a calm, airy 3-line timetable session cell with zero visual clutter:
      - Line 1: Module Code (8.5pt bold #0F172A) + quiet LEC/LAB/TUT tag (+ subtle outlined PIN badge)
      - Line 2: Venue / Room (8.0pt regular #1E293B)  [or Cohort(s) for venue lens]
      - Line 3: Lecturer (8.0pt regular #475569, smartly shortened) [or Cohort(s) for lecturer lens]
    All text strictly respects MIN_PDF_FONT_SIZE (>= 8.0pt) and never overflows cell bounds.
    """

    def __init__(
        self,
        *,
        module_code: str,
        line2_text: str,
        line3_items: List[str],
        line3_is_lecturers: bool,
        session_kind: str,
        is_pinned: bool = False,
        monochrome: bool = False,
        target_height: float = 52.0,
    ) -> None:
        super().__init__()
        self.module_code = " ".join(str(module_code or "").split())
        self.line2_text = " ".join(str(line2_text or "").split())
        self.line3_items = list(line3_items or [])
        self.line3_is_lecturers = line3_is_lecturers
        self.spec = get_cell_visual_style(session_kind, monochrome=monochrome)
        self.is_pinned = is_pinned
        self.monochrome = monochrome
        self.target_height = max(36.0, float(target_height))

    def wrap(self, availWidth: float, availHeight: float) -> Tuple[float, float]:
        self.width = max(14.0, availWidth)
        self.height = self.target_height
        return self.width, self.height

    def draw(self) -> None:
        font_sans, font_bold, _, _ = _ensure_fonts_registered()
        c = self.canv
        w = self.width
        h = self.height
        c.saveState()

        # Clip strictly to cell bounds so nothing can ever bleed into adjacent columns
        clip = c.beginPath()
        clip.rect(0, 0, w, h)
        c.clipPath(clip, stroke=0, fill=0)

        # Clean flat surface tint (no hatching, no dashed borders)
        c.setFillColor(self.spec.bg_color)
        c.rect(0, 0, w, h, stroke=0, fill=1)

        # Thin 1.5pt left accent bar for Lab / Tutorial only
        has_bar = self.spec.left_bar_color is not None and self.spec.left_bar_width > 0
        if has_bar:
            c.setFillColor(self.spec.left_bar_color)
            c.rect(0, 0, self.spec.left_bar_width, h, stroke=0, fill=1)

        pad_left = 4.5 + (self.spec.left_bar_width + 1.5 if has_bar else 0.0)
        pad_right = 4.5
        inner_w = max(8.0, w - pad_left - pad_right)

        code_size = 8.5 if inner_w >= 62.0 else MIN_PDF_FONT_SIZE
        body_size = MIN_PDF_FONT_SIZE
        leading = 10.2

        # Vertically center the 3-line block with comfortable breathing room
        block_h = 2 * leading + code_size
        base_top_y = (h + block_h) / 2.0 - code_size + 1.0
        y1 = min(h - 4.0 - code_size, max(leading * 2 + 3.5, base_top_y))
        y2 = y1 - leading
        y3 = y2 - leading

        ink_col = COL_BLACK if self.monochrome else COL_INK
        venue_col = COL_BLACK if self.monochrome else COL_VENUE
        lect_col = COL_MUTED if self.monochrome else COL_LECTURER

        # Optional subtle outlined PIN micro-badge on top-right (zero solid black fill)
        right_reserved = 0.0
        if self.is_pinned and inner_w >= 34.0:
            pin_label = "PIN"
            pin_text_w = pdfmetrics.stringWidth(pin_label, font_bold, MIN_PDF_FONT_SIZE)
            badge_w = pin_text_w + 6.0
            badge_h = 10.2
            badge_x = w - pad_right - badge_w
            badge_y = y1 - 1.8
            c.setFillColor(COL_PAPER if self.monochrome else COL_PIN_BG)
            c.setStrokeColor(ink_col)
            c.setLineWidth(0.4)
            c.roundRect(badge_x, badge_y, badge_w, badge_h, 1.8, stroke=1, fill=1)
            c.setFillColor(ink_col)
            c.setFont(font_bold, MIN_PDF_FONT_SIZE)
            c.drawString(badge_x + 3.0, y1, pin_label)
            right_reserved += badge_w + 4.0

        # Quiet type tag (LEC / LAB / TUT) right-aligned beside PIN badge if room allows
        type_tag = self.spec.short_tag
        tag_w = pdfmetrics.stringWidth(type_tag, font_sans, MIN_PDF_FONT_SIZE)
        code_avail_with_tag = inner_w - right_reserved - tag_w - 5.0
        show_right_tag = code_avail_with_tag >= 28.0

        if show_right_tag:
            tag_x = w - pad_right - right_reserved - tag_w
            c.setFillColor(COL_MUTED)
            c.setFont(font_sans, MIN_PDF_FONT_SIZE)
            c.drawString(tag_x, y1, type_tag)
            code_max_w = code_avail_with_tag
        else:
            code_max_w = max(8.0, inner_w - right_reserved)

        # Line 1: Module code (bold)
        code_str = _truncate_text(self.module_code, font_bold, code_size, code_max_w)
        c.setFillColor(ink_col)
        c.setFont(font_bold, code_size)
        c.drawString(pad_left, y1, code_str)

        # Line 2: Venue / Room (or Cohorts on venue lens)
        line2_str = _truncate_text(self.line2_text, font_sans, body_size, inner_w)
        c.setFillColor(venue_col)
        c.setFont(font_sans, body_size)
        c.drawString(pad_left, y2, line2_str)

        # Line 3: Lecturer name(s) (smartly shortened, muted)
        if self.line3_is_lecturers:
            line3_str = format_lecturer_line(self.line3_items, font_sans, body_size, inner_w)
        else:
            line3_str = _format_entity_list(self.line3_items, font_sans, body_size, inner_w)
        c.setFillColor(lect_col)
        c.setFont(font_sans, body_size)
        c.drawString(pad_left, y3, line3_str)

        c.restoreState()


class DayCellFlowable(Flowable):
    """Quiet day summary strut ('Mon' + tabular '6p') centered vertically inside the row."""

    def __init__(self, day_short: str, period_count: int, target_height: float, monochrome: bool = False) -> None:
        super().__init__()
        self.day_short = day_short
        self.period_count = period_count
        self.target_height = max(36.0, float(target_height))
        self.monochrome = monochrome

    def wrap(self, availWidth: float, availHeight: float) -> Tuple[float, float]:
        self.width = max(14.0, availWidth)
        self.height = self.target_height
        return self.width, self.height

    def draw(self) -> None:
        font_sans, font_bold, _, _ = _ensure_fonts_registered()
        c = self.canv
        cx = self.width / 2.0
        mid_y = self.height / 2.0
        c.saveState()
        c.setFillColor(COL_BLACK if self.monochrome else COL_DAY_TEXT)
        c.setFont(font_bold, 8.5)
        c.drawCentredString(cx, mid_y + 2.0, self.day_short)
        c.setFillColor(COL_MUTED)
        c.setFont(font_sans, MIN_PDF_FONT_SIZE)
        c.drawCentredString(cx, mid_y - 9.0, f"{self.period_count}p")
        c.restoreState()


class LegendStripFlowable(Flowable):
    """
    Calm horizontal keys strip directly beneath the grid:
      - Left: visual swatches built from the exact same `get_cell_visual_style()` helper
      - Right: single-line reading guide ('Cell format: Code · Type / Room / Lecturer')
    """

    def __init__(self, width: float, lens: str = "cohort", monochrome: bool = False) -> None:
        super().__init__()
        self.width = width
        self.height = 22.0
        self.lens = lens
        self.monochrome = monochrome

    def draw(self) -> None:
        font_sans, font_bold, _, _ = _ensure_fonts_registered()
        c = self.canv
        w = self.width
        h = self.height
        c.saveState()

        # Subtle strip surface with quiet 0.4pt top and bottom dividers
        c.setFillColor(COL_SURFACE_SUBTLE)
        c.rect(0, 0, w, h, stroke=0, fill=1)
        c.setStrokeColor(COL_GRID_INNER)
        c.setLineWidth(0.4)
        c.line(0, h, w, h)
        c.line(0, 0, w, 0)

        ink_col = COL_BLACK if self.monochrome else COL_INK
        box = 9.0
        y_box = (h - box) / 2.0
        y_text = (h - MIN_PDF_FONT_SIZE) / 2.0 + 1.2
        cursor = 6.0

        # Style swatches generated strictly from shared get_cell_visual_style()
        key_items = [
            ("lecture", "Lecture (LEC)"),
            ("lab", "Lab / Practical (LAB)"),
            ("tutorial", "Tutorial (TUT)"),
        ]
        for kind, label in key_items:
            spec = get_cell_visual_style(kind, monochrome=self.monochrome)
            c.setFillColor(spec.bg_color)
            c.setStrokeColor(COL_GRID_INNER)
            c.setLineWidth(0.5)
            c.rect(cursor, y_box, box, box, stroke=1, fill=1)
            if spec.left_bar_color is not None and spec.left_bar_width > 0:
                c.setFillColor(spec.left_bar_color)
                c.rect(cursor, y_box, 1.8, box, stroke=0, fill=1)
            cursor += box + 4.5
            c.setFillColor(ink_col)
            c.setFont(font_sans, MIN_PDF_FONT_SIZE)
            c.drawString(cursor, y_text, label)
            cursor += pdfmetrics.stringWidth(label, font_sans, MIN_PDF_FONT_SIZE) + 12.0

        # Pinned (PIN) swatch matching SessionCellFlowable outlined badge
        c.setFillColor(COL_PAPER if self.monochrome else COL_PIN_BG)
        c.setStrokeColor(ink_col)
        c.setLineWidth(0.45)
        c.roundRect(cursor, y_box, box, box, 1.6, stroke=1, fill=1)
        cursor += box + 4.5
        pin_lbl = "Pinned (PIN)"
        c.setFillColor(ink_col)
        c.setFont(font_sans, MIN_PDF_FONT_SIZE)
        c.drawString(cursor, y_text, pin_lbl)
        cursor += pdfmetrics.stringWidth(pin_lbl, font_sans, MIN_PDF_FONT_SIZE) + 12.0

        # Break (Tea / Lunch) swatch
        c.setFillColor(COL_BREAK_BG)
        c.setStrokeColor(COL_GRID_INNER)
        c.setLineWidth(0.5)
        c.rect(cursor, y_box, box, box, stroke=1, fill=1)
        cursor += box + 4.5
        brk_lbl = "Break (Tea / Lunch)"
        c.setFillColor(ink_col)
        c.setFont(font_sans, MIN_PDF_FONT_SIZE)
        c.drawString(cursor, y_text, brk_lbl)

        # Right side: concise single-line Reading Key
        if self.lens == "lecturer":
            guide = "Cell format: Code · Type / Room / Cohort"
        elif self.lens == "venue":
            guide = "Cell format: Code · Type / Cohort / Lecturer"
        else:
            guide = "Cell format: Code · Type / Room / Lecturer"

        c.setFillColor(COL_MUTED)
        c.setFont(font_sans, MIN_PDF_FONT_SIZE)
        c.drawRightString(w - 6.0, y_text, guide)

        c.restoreState()


SHORT_DAY = {
    "MONDAY": "Mon",
    "TUESDAY": "Tue",
    "WEDNESDAY": "Wed",
    "THURSDAY": "Thu",
    "FRIDAY": "Fri",
    "SATURDAY": "Sat",
    "SUNDAY": "Sun",
}


class NumberedLandscapeCanvas(pdf_canvas.Canvas):
    """
    Quiet single-line footer:
      - Left: swappable brand mark + '<Institution Name> · <Semester/Term>'
      - Right: 'Rev <rev_id> · Generated <YYYY-MM-DD> · Page X of Y'
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._generated_date = kwargs.pop("generated_date", "")
        self._institution_name = kwargs.pop("institution_name", "")
        self._semester_title = kwargs.pop("semester_title", "")
        self._revision_id = kwargs.pop("revision_id", "")
        self._brand_mark = kwargs.pop("brand_mark", None)
        super().__init__(*args, **kwargs)
        self._saved_page_states: List[Dict[str, Any]] = []

    def showPage(self) -> None:
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_footer(num_pages)
            super().showPage()
        super().save()

    def _draw_footer(self, page_count: int) -> None:
        font_sans, _, _, _ = _ensure_fonts_registered()
        page_w, _ = landscape(A4)
        margin_x = 10 * mm
        footer_y = 6.5 * mm

        self.saveState()
        text_x = margin_x
        if self._brand_mark is not None:
            _draw_brand_mark_on_canvas(self, self._brand_mark, margin_x, footer_y - 0.7 * mm)
            mark_w = getattr(self._brand_mark, "width", None) or getattr(self._brand_mark, "drawWidth", 9.0)
            text_x = margin_x + float(mark_w) + 2.0 * mm

        self.setFont(font_sans, MIN_PDF_FONT_SIZE)
        self.setFillColor(COL_MUTED)
        left_parts = [p for p in [self._institution_name, self._semester_title] if p]
        left_text = " · ".join(left_parts) if left_parts else "Academic Timetable"
        self.drawString(text_x, footer_y, left_text)

        right_parts: List[str] = []
        if self._revision_id:
            right_parts.append(f"Rev {self._revision_id}")
        if self._generated_date:
            right_parts.append(f"Generated {self._generated_date}")
        right_parts.append(f"Page {self._pageNumber} of {page_count}")
        right_text = " · ".join(right_parts)
        self.drawRightString(page_w - margin_x, footer_y, right_text)
        self.restoreState()


def sanitize_filename(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(raw or "timetable").strip())
    return cleaned.strip("._") or "timetable"


def _format_iso_date(iso_str: Optional[str]) -> str:
    if iso_str:
        try:
            dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
            return dt.strftime("%Y-%m-%d")
        except Exception:
            pass
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _extract_period_lookup(state: Dict[str, Any]) -> Dict[int, Tuple[str, str]]:
    lookup: Dict[int, Tuple[str, str]] = {}
    for p in state.get("teaching_periods", []):
        try:
            pnum = int(p.get("period", p.get("period_number", 0)))
            if pnum > 0:
                lookup[pnum] = (
                    str(p.get("start", p.get("start_time", ""))),
                    str(p.get("end", p.get("end_time", ""))),
                )
        except Exception:
            continue

    schema_periods = state.get("schema", {}).get("calendar_grid", {}).get("periods")
    if isinstance(schema_periods, list):
        for p in schema_periods:
            try:
                pnum = int(p.get("period_number", p.get("period", 0)))
                if pnum > 0:
                    lookup[pnum] = (
                        str(p.get("start_time", p.get("start", ""))),
                        str(p.get("end_time", p.get("end", ""))),
                    )
            except Exception:
                continue
    return lookup


def _resolve_entities(
    state: Dict[str, Any],
    scheduled_sessions: List[Dict[str, Any]],
    lens: str,
) -> List[Tuple[str, str, List[Dict[str, Any]]]]:
    """Returns sorted [(entity_id, display_title, entity_sessions), ...] for the lens."""
    if lens == "cohort":
        by_id: Dict[str, List[Dict[str, Any]]] = {}
        for s in scheduled_sessions:
            for c in s.get("cohorts", []):
                by_id.setdefault(c, []).append(s)
        results: List[Tuple[str, str, List[Dict[str, Any]]]] = []
        for cid in sorted(by_id.keys(), key=lambda x: x.lower()):
            sess = by_id[cid]
            has_ft = any(not s.get("is_evening_stream") for s in sess)
            has_eve = any(s.get("is_evening_stream") for s in sess)
            stream_lbl = (
                "Full-Time & Evening"
                if (has_ft and has_eve)
                else ("Evening" if has_eve else "Full-Time")
            )
            results.append((cid, f"Cohort: {cid} ({stream_lbl})", sess))
        return results

    if lens == "lecturer":
        by_id = {}
        for s in scheduled_sessions:
            for lec in s.get("lecturers", []):
                by_id.setdefault(lec, []).append(s)
        return [
            (lid, f"Lecturer: {lid}", by_id[lid])
            for lid in sorted(by_id.keys(), key=lambda x: x.lower())
        ]

    # lens == "venue"
    venue_names: Dict[str, str] = {
        str(v.get("venueId")): f"{v.get('name', v.get('venueId'))} ({v.get('category', 'Venue')})"
        for v in state.get("venues", [])
    }
    by_id = {}
    for s in scheduled_sessions:
        vid = str(s.get("venue_id"))
        by_id.setdefault(vid, []).append(s)

    results = []
    for vid in by_id.keys():
        label = venue_names.get(vid, f"Venue {vid}")
        results.append((vid, f"Venue: {label}", by_id[vid]))
    results.sort(key=lambda item: item[1].lower())
    return results


def _determine_visible_periods(
    entity_sessions: List[Dict[str, Any]],
    schema: Dict[str, Any],
) -> List[int]:
    grid = schema.get("calendar_grid", {})
    streams = schema.get("streams", {})
    ft_cfg = streams.get("full_time", {})
    eve_cfg = streams.get("evening", {})
    twi_cfg = eve_cfg.get("twilight_buffer", {})

    total_p = int(grid.get("periods_per_day", 18))
    ft_min = int(ft_cfg.get("min_period", 1))
    ft_max = int(ft_cfg.get("max_period", 12))
    eve_min = int(eve_cfg.get("min_period", 13))
    eve_max = int(eve_cfg.get("max_period", total_p))
    twi_min = (
        int(twi_cfg.get("buffer_min_period", 11))
        if twi_cfg.get("enabled", True)
        else eve_min
    )

    has_ft = any(not s.get("is_evening_stream") for s in entity_sessions)
    has_eve = any(s.get("is_evening_stream") for s in entity_sessions)

    if has_ft and not has_eve:
        lo, hi = ft_min, ft_max
    elif has_eve and not has_ft:
        lo, hi = min(eve_min, twi_min), eve_max
    else:
        lo, hi = 1, total_p

    for s in entity_sessions:
        sp = int(s.get("start_period", 1))
        ep = sp + int(s.get("duration_periods", 1)) - 1
        lo = min(lo, sp)
        hi = max(hi, ep)

    return list(range(max(1, lo), min(total_p, hi) + 1))


def _load_custom_logo_flowable(logo_path: Optional[Path]) -> Optional[Any]:
    if not logo_path or not logo_path.exists() or not logo_path.is_file():
        return None
    if logo_path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
        return None
    try:
        reader = ImageReader(str(logo_path))
        iw, ih = reader.getSize()
        if iw <= 0 or ih <= 0:
            return None
        max_h = 10.5 * mm
        max_w = 24 * mm
        scale = min(max_h / ih, max_w / iw)
        return RLImage(str(logo_path), width=iw * scale, height=ih * scale)
    except Exception:
        return None


def merge_adjacent_sessions(
    day_sessions: List[Dict[str, Any]],
    break_slots: set[int],
) -> List[Dict[str, Any]]:
    """
    Visually merges immediately adjacent identical sessions on the same day
    (same module_code, session_type, venue_id, lecturers, cohorts, pin status)
    when there is no break boundary between them.
    """
    ordered = sorted(day_sessions, key=lambda s: int(s.get("start_period", 1)))
    merged: List[Dict[str, Any]] = []
    for s in ordered:
        sp = int(s.get("start_period", 1))
        dur = int(s.get("duration_periods", 1))
        if merged:
            prev = merged[-1]
            prev_sp = int(prev.get("start_period", 1))
            prev_dur = int(prev.get("duration_periods", 1))
            prev_end = prev_sp + prev_dur - 1
            same_identity = (
                str(prev.get("module_code", "")) == str(s.get("module_code", ""))
                and str(prev.get("session_type", "")) == str(s.get("session_type", ""))
                and str(prev.get("venue_id", "")) == str(s.get("venue_id", ""))
                and sorted(prev.get("lecturers", [])) == sorted(s.get("lecturers", []))
                and sorted(prev.get("cohorts", [])) == sorted(s.get("cohorts", []))
                and bool(prev.get("is_pinned", False)) == bool(s.get("is_pinned", False))
            )
            if prev_sp + prev_dur == sp and prev_end not in break_slots and same_identity:
                prev["duration_periods"] = prev_dur + dur
                continue
        merged.append(dict(s))
    return merged


def _build_entity_story(
    entity_title: str,
    entity_sessions: List[Dict[str, Any]],
    lens: str,
    state: Dict[str, Any],
    logo_path: Optional[Path],
    usable_width: float,
    *,
    monochrome: bool = False,
    brand_assets_dir: Optional[Path] = None,
) -> List[Any]:
    font_sans, font_sans_bold, _, _ = _ensure_fonts_registered()

    branding = state.get("branding") or DEFAULT_BRANDING
    inst_name = str(branding.get("institution_name") or "Institution Timetable")
    sem_title = str(branding.get("semester_title") or "")
    schema = state.get("schema", {})
    grid = schema.get("calendar_grid", {})
    active_days = list(
        grid.get(
            "active_days",
            ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY"],
        )
    )
    break_slots = set(grid.get("breaks_after_periods", [4, 6]))
    period_lookup = _extract_period_lookup(state)

    has_sat = any(s.get("day") == "SATURDAY" for s in entity_sessions)
    visible_days = [d for d in active_days if d != "SATURDAY" or has_sat]
    if not visible_days:
        visible_days = active_days[:5]

    visible_periods = _determine_visible_periods(entity_sessions, schema)
    compact_grid = len(visible_periods) > 12
    ink_col = COL_BLACK if monochrome else COL_INK

    # Cohesive Helvetica (or bundled IBM Plex Sans) hierarchy — strictly >= 8.0pt
    inst_style = ParagraphStyle(
        "InstTitle",
        fontName=font_sans_bold,
        fontSize=12.5,
        leading=14.5,
        textColor=ink_col,
    )
    sem_style = ParagraphStyle(
        "SemTitle",
        fontName=font_sans,
        fontSize=8.5,
        leading=10.5,
        textColor=COL_LECTURER,
    )
    entity_style = ParagraphStyle(
        "EntityTitle",
        fontName=font_sans_bold,
        fontSize=10.0,
        leading=12.0,
        alignment=2,  # right
        textColor=ink_col,
    )
    th_style = ParagraphStyle(
        "TH",
        fontName=font_sans_bold,
        fontSize=MIN_PDF_FONT_SIZE,
        leading=9.6,
        alignment=1,
        textColor=COL_DAY_TEXT,
    )
    th_time_style = ParagraphStyle(
        "THTime",
        fontName=font_sans,
        fontSize=MIN_PDF_FONT_SIZE,
        leading=9.0,
        alignment=1,
        textColor=COL_MUTED,
    )

    # 1. Calm Header Block (pure white surface, quiet entity badge, restrained yellow accent rule)
    header_logo = _load_custom_logo_flowable(logo_path)
    if header_logo is None:
        header_logo = load_brand_mark_flowable(size_pt=9.8 * mm, assets_dir=brand_assets_dir)

    left_block = [
        Paragraph(escape(inst_name), inst_style),
        Paragraph(escape(sem_title), sem_style),
    ]
    entity_badge = Table(
        [[Paragraph(escape(entity_title), entity_style)]],
        colWidths=[usable_width * 0.42],
    )
    entity_badge.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), COL_SURFACE_SUBTLE),
                ("BOX", (0, 0), (-1, -1), 0.5, COL_GRID_INNER),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 4.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )

    logo_col_w = (
        13.0 * mm
        if not isinstance(header_logo, RLImage)
        else min(25 * mm, header_logo.drawWidth + 3.5 * mm)
    )
    header_table = Table(
        [[header_logo, left_block, entity_badge]],
        colWidths=[
            logo_col_w,
            usable_width * 0.58 - logo_col_w,
            usable_width * 0.42,
        ],
    )
    header_table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ALIGN", (2, 0), (2, 0), "RIGHT"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    header_rule = HeaderAccentRule(
        width=usable_width,
        accent_width=min(usable_width * 0.28, 62 * mm),
        monochrome=monochrome,
    )

    # 2. Build Column Specs (dedicated narrow Tea / Lunch break columns preserved)
    col_specs: List[Tuple[str, int, str]] = []
    for idx, p in enumerate(visible_periods):
        col_specs.append(("period", p, ""))
        if p in break_slots and idx < len(visible_periods) - 1:
            brk_label = "TEA" if p == 4 else ("LUNCH" if p == 6 else "BREAK")
            col_specs.append(("break", p, brk_label))

    day_col_w = 15 * mm
    break_col_w = 18.0
    num_breaks = sum(1 for kind, _, _ in col_specs if kind == "break")
    period_col_w = (
        usable_width - day_col_w - num_breaks * break_col_w
    ) / max(1, len(visible_periods))
    col_widths = [day_col_w] + [
        break_col_w if kind == "break" else period_col_w for kind, _, _ in col_specs
    ]

    header_row: List[Any] = [Paragraph("Day", th_style)]
    for kind, p, _label in col_specs:
        if kind == "break":
            header_row.append("")
        else:
            times = period_lookup.get(p)
            if times and times[0]:
                time_line = f"{times[0]}" if compact_grid else f"{times[0]}<br/>{times[1]}"
            else:
                time_line = ""
            header_row.append(
                [
                    Paragraph(f"P{p}", th_style),
                    Paragraph(time_line, th_time_style) if time_line else Spacer(1, 1),
                ]
            )

    table_data: List[List[Any]] = [header_row]
    style_cmds: List[Tuple[Any, ...]] = [
        ("BOX", (0, 0), (-1, -1), 0.75, ink_col),
        ("INNERGRID", (0, 0), (-1, -1), 0.35, COL_GRID_INNER),
        ("BACKGROUND", (0, 0), (-1, 0), COL_SURFACE_SUBTLE),
        ("LINEBELOW", (0, 0), (-1, 0), 0.65, ink_col),
        ("LINEAFTER", (0, 0), (0, -1), 0.5, COL_GRID_INNER),
        ("VALIGN", (0, 0), (-1, 0), "MIDDLE"),
        ("VALIGN", (0, 1), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, 0), 3),
        ("RIGHTPADDING", (0, 0), (-1, 0), 3),
        ("TOPPADDING", (0, 0), (-1, 0), 4),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 4),
        # Zero outer table padding on data cells because SessionCellFlowable draws
        # full-bleed flat tints + left accent bars + generous internal padding
        ("LEFTPADDING", (0, 1), (-1, -1), 0),
        ("RIGHTPADDING", (0, 1), (-1, -1), 0),
        ("TOPPADDING", (0, 1), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 1), (-1, -1), 0),
    ]

    period_to_col: Dict[int, int] = {}
    break_col_indices: Dict[int, str] = {}
    for idx, (kind, p, label) in enumerate(col_specs):
        col_idx = idx + 1
        if kind == "period":
            period_to_col[p] = col_idx
        else:
            break_col_indices[col_idx] = label

    # Balanced single-sheet row height budget for 5-day (~72pt) or 6-day (~62pt) grids
    num_days = len(visible_days)
    row_h = min(72.0, max(54.0, 396.0 / max(1, num_days)))

    for r_offset, day in enumerate(visible_days):
        row_idx = r_offset + 1
        day_sess = merge_adjacent_sessions(
            [s for s in entity_sessions if s.get("day") == day],
            break_slots,
        )
        day_periods = sum(int(s.get("duration_periods", 1)) for s in day_sess)

        row_cells: List[Any] = [
            DayCellFlowable(
                day_short=SHORT_DAY.get(day, day[:3]),
                period_count=day_periods,
                target_height=row_h,
                monochrome=monochrome,
            )
        ] + [""] * len(col_specs)
        style_cmds.append(("BACKGROUND", (0, row_idx), (0, row_idx), COL_SURFACE_SUBTLE))

        if r_offset == 0:
            for b_col, b_label in break_col_indices.items():
                row_cells[b_col] = VerticalBreakLabel(b_label, font_size=MIN_PDF_FONT_SIZE)

        occupied_cols: set[int] = set(break_col_indices.keys())
        for s in day_sess:
            sp = int(s.get("start_period", 1))
            dur = int(s.get("duration_periods", 1))
            ep = sp + dur - 1
            if sp not in period_to_col:
                continue
            start_col = period_to_col[sp]
            end_col = period_to_col.get(ep, start_col)
            if end_col < start_col:
                end_col = start_col

            mod_code = str(s.get("module_code", ""))
            session_kind = classify_session_type(str(s.get("session_type", "Lecture")))
            is_pinned = bool(s.get("is_pinned", False))
            venue_str = str(s.get("venue_name", "") or "TBA")
            lecturers_list = list(s.get("lecturers", []) or [])
            cohorts_list = list(s.get("cohorts", []) or [])

            if lens == "venue":
                line2 = ", ".join(cohorts_list) or "—"
                line3_items = lecturers_list
                line3_is_lec = True
            elif lens == "lecturer":
                line2 = venue_str
                line3_items = cohorts_list
                line3_is_lec = False
            else:  # cohort lens (Code · Type / Room / Lecturer)
                line2 = venue_str
                line3_items = lecturers_list
                line3_is_lec = True

            if start_col not in occupied_cols:
                cell_flowable = SessionCellFlowable(
                    module_code=mod_code,
                    line2_text=line2,
                    line3_items=line3_items,
                    line3_is_lecturers=line3_is_lec,
                    session_kind=session_kind,
                    is_pinned=is_pinned,
                    monochrome=monochrome,
                    target_height=row_h,
                )
                row_cells[start_col] = cell_flowable
                span_end = start_col
                for c in range(start_col + 1, end_col + 1):
                    if c not in occupied_cols:
                        span_end = c
                    else:
                        break
                for c in range(start_col, span_end + 1):
                    occupied_cols.add(c)
                if span_end > start_col:
                    style_cmds.append(("SPAN", (start_col, row_idx), (span_end, row_idx)))

                spec = get_cell_visual_style(session_kind, monochrome=monochrome)
                style_cmds.append(
                    ("BACKGROUND", (start_col, row_idx), (span_end, row_idx), spec.bg_color)
                )
            else:
                # Rare overlapping fallback inside same slot: split height cleanly
                cell_flowable = SessionCellFlowable(
                    module_code=mod_code,
                    line2_text=line2,
                    line3_items=line3_items,
                    line3_is_lecturers=line3_is_lec,
                    session_kind=session_kind,
                    is_pinned=is_pinned,
                    monochrome=monochrome,
                    target_height=max(36.0, row_h / 2.0),
                )
                existing = row_cells[start_col]
                if isinstance(existing, list):
                    existing.append(cell_flowable)
                elif existing != "":
                    if isinstance(existing, SessionCellFlowable):
                        existing.target_height = max(36.0, row_h / 2.0)
                    row_cells[start_col] = [existing, cell_flowable]
                else:
                    row_cells[start_col] = cell_flowable

        table_data.append(row_cells)

    # Quiet light-gray Tea / Lunch break columns with hairline boundaries (no heavy bars)
    for b_col in break_col_indices:
        style_cmds.append(("BACKGROUND", (b_col, 0), (b_col, num_days), COL_BREAK_BG))
        style_cmds.append(("LINEBEFORE", (b_col, 0), (b_col, num_days), 0.45, COL_GRID_INNER))
        style_cmds.append(("LINEAFTER", (b_col, 0), (b_col, num_days), 0.45, COL_GRID_INNER))
        style_cmds.append(("ALIGN", (b_col, 1), (b_col, num_days), "CENTER"))
        style_cmds.append(("VALIGN", (b_col, 1), (b_col, num_days), "MIDDLE"))
        if num_days > 1:
            style_cmds.append(("SPAN", (b_col, 1), (b_col, num_days)))

    grid_table = Table(table_data, colWidths=col_widths, repeatRows=1)
    grid_table.setStyle(TableStyle(style_cmds))

    legend = LegendStripFlowable(width=usable_width, lens=lens, monochrome=monochrome)
    return [header_table, header_rule, Spacer(1, 3.5 * mm), grid_table, Spacer(1, 3.0 * mm), legend]


def _render_pdf_bytes(
    story: List[Any],
    generated_date: str,
    *,
    institution_name: str = "",
    semester_title: str = "",
    revision_id: str = "",
    brand_assets_dir: Optional[Path] = None,
) -> bytes:
    buf = io.BytesIO()
    page_w, page_h = landscape(A4)
    footer_mark = load_brand_mark_flowable(size_pt=3.4 * mm, assets_dir=brand_assets_dir)
    doc = SimpleDocTemplate(
        buf,
        pagesize=(page_w, page_h),
        leftMargin=10 * mm,
        rightMargin=10 * mm,
        topMargin=9 * mm,
        bottomMargin=12 * mm,
        title="Sundial Academic Timetable",
        author="Sundial Engine",
    )
    doc.build(
        story,
        canvasmaker=lambda *a, **kw: NumberedLandscapeCanvas(
            *a,
            generated_date=generated_date,
            institution_name=institution_name,
            semester_title=semester_title,
            revision_id=revision_id,
            brand_mark=footer_mark,
            **kw,
        ),
    )
    return buf.getvalue()


def render_single_timetable_pdf(
    state: Dict[str, Any],
    lens: str,
    entity_id: str,
    logo_path: Optional[Path] = None,
    *,
    monochrome: bool = False,
    brand_assets_dir: Optional[Path] = None,
) -> bytes:
    """Renders a single-entity A4 Landscape noticeboard PDF for one cohort, lecturer, or venue."""
    lens_norm = lens.strip().lower()
    if lens_norm not in VALID_LENSES:
        raise ValueError(f"Invalid lens '{lens}'. Expected one of {VALID_LENSES}.")

    assignments = state.get("assignments") or {}
    if not assignments:
        raise KeyError("No active timetable has been generated yet.")

    scheduled = build_public_sessions_list(
        sessions=state.get("sessions", []),
        assignments=assignments,
        pinned_ids=set((state.get("pinned_assignments") or {}).keys()),
    )
    entities = _resolve_entities(state, scheduled, lens_norm)

    target_norm = str(entity_id).strip()
    matched = None
    for eid, title, sess in entities:
        if eid == target_norm or eid.lower() == target_norm.lower():
            matched = (eid, title, sess)
            break

    if matched is None:
        raise KeyError(
            f"{lens_norm.capitalize()} '{entity_id}' was not found in the active timetable."
        )

    page_w, _ = landscape(A4)
    usable_w = page_w - 20 * mm
    story = _build_entity_story(
        entity_title=matched[1],
        entity_sessions=matched[2],
        lens=lens_norm,
        state=state,
        logo_path=logo_path,
        usable_width=usable_w,
        monochrome=monochrome,
        brand_assets_dir=brand_assets_dir,
    )
    active_tt = state.get("active_timetable") or {}
    branding = state.get("branding") or DEFAULT_BRANDING
    inst_name = str(branding.get("institution_name") or "")
    sem_title = str(branding.get("semester_title") or "")
    rev_id = str(active_tt.get("revision_id") or "")
    gen_date = _format_iso_date(active_tt.get("generated_at") or state.get("updated_at"))
    return _render_pdf_bytes(
        story,
        generated_date=gen_date,
        institution_name=inst_name,
        semester_title=sem_title,
        revision_id=rev_id,
        brand_assets_dir=brand_assets_dir,
    )


def render_master_timetable_pdf(
    state: Dict[str, Any],
    lens: str = "cohort",
    logo_path: Optional[Path] = None,
    *,
    monochrome: bool = False,
    brand_assets_dir: Optional[Path] = None,
) -> bytes:
    """Renders a multi-page A4 Landscape noticeboard PDF (one entity per page, sorted alphabetically)."""
    lens_norm = lens.strip().lower()
    if lens_norm not in VALID_LENSES:
        raise ValueError(f"Invalid lens '{lens}'. Expected one of {VALID_LENSES}.")

    assignments = state.get("assignments") or {}
    if not assignments:
        raise KeyError("No active timetable has been generated yet.")

    scheduled = build_public_sessions_list(
        sessions=state.get("sessions", []),
        assignments=assignments,
        pinned_ids=set((state.get("pinned_assignments") or {}).keys()),
    )
    entities = [
        item for item in _resolve_entities(state, scheduled, lens_norm) if len(item[2]) > 0
    ]
    if not entities:
        raise KeyError(f"No {lens_norm} timetables with scheduled sessions were found.")

    page_w, _ = landscape(A4)
    usable_w = page_w - 20 * mm
    story: List[Any] = []
    for idx, (_eid, title, sess) in enumerate(entities):
        if idx > 0:
            story.append(PageBreak())
        story.extend(
            _build_entity_story(
                entity_title=title,
                entity_sessions=sess,
                lens=lens_norm,
                state=state,
                logo_path=logo_path,
                usable_width=usable_w,
                monochrome=monochrome,
                brand_assets_dir=brand_assets_dir,
            )
        )

    active_tt = state.get("active_timetable") or {}
    branding = state.get("branding") or DEFAULT_BRANDING
    inst_name = str(branding.get("institution_name") or "")
    sem_title = str(branding.get("semester_title") or "")
    rev_id = str(active_tt.get("revision_id") or "")
    gen_date = _format_iso_date(active_tt.get("generated_at") or state.get("updated_at"))
    return _render_pdf_bytes(
        story,
        generated_date=gen_date,
        institution_name=inst_name,
        semester_title=sem_title,
        revision_id=rev_id,
        brand_assets_dir=brand_assets_dir,
    )
