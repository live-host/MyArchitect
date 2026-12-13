#!/usr/bin/env python3
"""Parse a 2D floor plan and upgrade it to a layered CAD (DXF) file.

Pipeline
--------
1. Open the PDF with PyMuPDF.
2. Detect and fix an upside-down (180 degree) plan by inspecting the dominant
   text direction, then bake the correction into a fresh document.
3. Extract vector paths with ``Page.get_drawings()`` and group them by stroke
   and fill colour into semantic layers (WALLS, GLAZING, FURNITURE, ...).
4. Emit an ``ezdxf`` drawing in millimetres with one layer per colour class,
   plus a TEXT layer from the page word boxes.

Example
-------
    python scripts/01_parse_and_upgrade_cad.py plan.pdf \
        --output build/plan.dxf --rotate auto --report build/parse_report.json
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from pathlib import Path

LOG = logging.getLogger("arch3d.parse")

try:
    import fitz  # PyMuPDF
except ImportError as exc:  # pragma: no cover
    raise SystemExit("PyMuPDF is required: python -m pip install pymupdf") from exc

try:
    import ezdxf  # noqa: F401
except ImportError as exc:  # pragma: no cover
    raise SystemExit("ezdxf is required: python -m pip install ezdxf") from exc


# --------------------------------------------------------------------------- #
# Rotation handling
# --------------------------------------------------------------------------- #
def _text_direction_cos(page) -> float:
    """Weight-averaged x-direction (cos theta) of the page text.

    ``-1`` means the text runs right-to-left, i.e. the page is upside down.
    """
    total = 0.0
    weight = 0.0
    try:
        data = page.get_text("dict")
    except Exception:  # corrupt page / unsupported text extraction
        return 0.0
    for block in data.get("blocks", []):
        if block.get("type") != 0:  # 0 == text block
            continue
        for line in block.get("lines", []):
            dx, _dy = line.get("dir", (1.0, 0.0))
            n = sum(len(span.get("text", "")) for span in line.get("spans", []))
            if n == 0:
                continue
            total += dx * n
            weight += n
    return total / weight if weight else 0.0


def detect_rotation(doc) -> int:
    """Return 0 or 180 depending on the dominant text direction."""
    scores: list[tuple[float, int]] = []
    for page in doc:
        scores.append((_text_direction_cos(page), len(page.get_text("words"))))
    weight = sum(w for _, w in scores)
    if weight == 0:
        return 0  # no text: assume the page is already upright
    cos_mean = sum(c * w for c, w in scores) / weight
    LOG.info("dominant text direction cos(theta) = %.3f", cos_mean)
    return 180 if cos_mean < -0.25 else 0


def bake_rotation(doc, degrees: int):
    """Return a new document with ``degrees`` rotation baked into every page."""
    degrees %= 360
    if degrees == 0:
        return doc
    out = fitz.open()
    try:
        for page in doc:
            src = page.rect
            if degrees % 180 == 0:
                width, height = src.width, src.height
            else:
                width, height = src.height, src.width
            target = fitz.Rect(0, 0, width, height)
            new_page = out.new_page(width=width, height=height)
            new_page.show_pdf_page(target, doc, page.number, rotate=degrees)
    except Exception:
        out.close()
        raise
    return out


# --------------------------------------------------------------------------- #
# Colour -> layer classification
# --------------------------------------------------------------------------- #
def _norm_color(value):
    if value is None:
        return None
    if isinstance(value, (list, tuple)) and len(value) == 3:
        return tuple(max(0.0, min(1.0, float(c))) for c in value)
    return None


def _hex(rgb) -> str:
    return "".join(f"{int(round(c * 255)):02X}" for c in rgb)


def classify_color(rgb) -> str:
    """Map an RGB triple (0..1) to a semantic DXF layer name."""
    r, g, b = (c * 255.0 for c in rgb)
    mx, mn = max(r, g, b), min(r, g, b)
    if mx < 60:  # near-black -> structure
        return "WALLS"
    if b > r * 1.25 and b > g * 1.15:  # blue/cyan -> glazing
        return "GLAZING"
    if g > r * 1.20 and g > b * 1.20:  # green -> landscape / planting
        return "LANDSCAPE"
    if r > 180 and g < 120 and b < 120:  # red -> annotations / dimensions
        return "ANNOTATION"
    if mx - mn < 18 and mx > 150:  # light neutral -> furniture / fixtures
        return "FURNITURE"
    return f"STROKE_{_hex(rgb)}"


def ensure_layer(doc, name: str, rgb) -> str:
    """Create the layer if needed and tag it with the source true colour."""
    if name in doc.layers:
        return name
    layer = doc.layers.add(name)
    try:
        r, g, b = (int(round(c * 255)) for c in rgb)
        layer.dxf.true_color = (r << 16) | (g << 8) | b
    except Exception:
        layer.dxf.color = 7
    return name


# --------------------------------------------------------------------------- #
# Geometry extraction
# --------------------------------------------------------------------------- #
def _cubic_bezier(p0, p1, p2, p3, steps: int = 24):
    pts = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = mt**3 * p0.x + 3 * mt * mt * t * p1.x + 3 * mt * t * t * p2.x + t**3 * p3.x
        y = mt**3 * p0.y + 3 * mt * mt * t * p1.y + 3 * mt * t * t * p2.y + t**3 * p3.y
        pts.append((x, y))
    return pts


def _rect_points(rect):
    return [rect.tl, rect.tr, rect.br, rect.bl]


def _quad_points(quad):
    # ul -> ur -> lr -> ll forms a clean ring
    return [quad.ul, quad.ur, quad.lr, quad.ll]


def iter_items(entry):
    """Yield ``(points, closed)`` for one ``get_drawings`` entry."""
    for item in entry.get("items", []):
        kind = item[0]
        if kind == "l":
            yield [(item[1].x, item[1].y), (item[2].x, item[2].y)], False
        elif kind == "c":
            pts = _cubic_bezier(item[1], item[2], item[3], item[4])
            yield pts, False
        elif kind == "re":
            yield [(p.x, p.y) for p in _rect_points(item[1])], True
        elif kind == "qu":
            yield [(p.x, p.y) for p in _quad_points(item[1])], True


def transform(points, page_height: float, scale: float):
    """PDF points (Y-down) -> DXF millimetres (Y-up)."""
    return [(x * scale, (page_height - y) * scale) for x, y in points]


def add_polyline(msp, points, closed: bool, layer: str):
    if len(points) < 2:
        return
    if len(points) == 2 and not closed:
        msp.add_line(points[0], points[1], dxfattribs={"layer": layer})
    else:
        msp.add_lwpolyline(points, close=closed, dxfattribs={"layer": layer})


def add_text(msp, page, page_height: float, scale: float, layer: str = "TEXT"):
    for word in page.get_text("words"):
        x0, y0, x1, y1, text = word[:5]
        if not text.strip():
            continue
        height = (y1 - y0) * scale
        if height <= 0:
            continue
        entity = msp.add_text(
            text, height=height, dxfattribs={"layer": layer}
        )
        entity.set_placement((x0 * scale, (page_height - y1) * scale))


# --------------------------------------------------------------------------- #
# Entrypoint
# --------------------------------------------------------------------------- #
def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Parse a floor-plan PDF and export an upgraded layered DXF."
    )
    parser.add_argument("input", type=Path, help="input PDF (or image-backed PDF)")
    parser.add_argument(
        "-o", "--output", type=Path, default=Path("build/plan.dxf"),
        help="output DXF path (default: build/plan.dxf)",
    )
    parser.add_argument(
        "--rotate", default="auto", choices=["auto", "0", "90", "180", "270"],
        help="rotation fix to apply before extraction (default: auto)",
    )
    parser.add_argument(
        "--scale-factor", type=float, default=1.0,
        help="extra multiplier on top of pt->mm (default: 1.0)",
    )
    parser.add_argument(
        "--min-items", type=int, default=1,
        help="drop colour layers with fewer paths than this (default: 1)",
    )
    parser.add_argument(
        "--no-text", action="store_true", help="skip the TEXT layer",
    )
    parser.add_argument(
        "--report", type=Path, default=None,
        help="write a JSON summary to this path",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser.parse_args(argv)


MM_PER_POINT = 25.4 / 72.0


def main(argv=None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    LOG.setLevel(logging.DEBUG if args.verbose else logging.INFO)
    if not args.input.exists():
        LOG.error("input not found: %s", args.input)
        return 2

    source = fitz.open(args.input)
    if args.rotate == "auto":
        degrees = detect_rotation(source)
    else:
        degrees = int(args.rotate)
    LOG.info("applying %d degree rotation correction", degrees)

    doc = bake_rotation(source, degrees)
    scale = MM_PER_POINT * args.scale_factor

    dxf = ezdxf.new("R2010", setup=True)
    dxf.units = ezdxf.units.MM
    dxf.header["$INSUNITS"] = 4  # millimetres
    msp = dxf.modelspace()

    records: list[tuple[list[tuple[float, float]], bool, str]] = []
    layer_rgb: dict[str, tuple[float, float, float]] = {}
    counts: Counter[str] = Counter()
    text_pages: list[tuple[object, float]] = []
    pages = 0
    for page in doc:
        pages += 1
        page_height = page.rect.height
        for entry in page.get_drawings():
            rgb = _norm_color(entry.get("fill")) or _norm_color(entry.get("color"))
            if rgb is None:
                rgb = (0.0, 0.0, 0.0)
            layer = classify_color(rgb)
            layer_rgb.setdefault(layer, rgb)
            for points, closed in iter_items(entry):
                transformed = transform(points, page_height, scale)
                if len(transformed) < 2:
                    continue
                records.append((transformed, closed, layer))
                counts[layer] += 1
        if not args.no_text:
            text_pages.append((page, page_height))

    kept = {name for name, n in counts.items() if n >= args.min_items}
    for layer in kept:
        ensure_layer(dxf, layer, layer_rgb[layer])
    for points, closed, layer in records:
        if layer in kept:
            add_polyline(msp, points, closed, layer)
    counts = Counter({k: v for k, v in counts.items() if k in kept})

    if text_pages:
        ensure_layer(dxf, "TEXT", (0.0, 0.0, 0.0))
        for page, page_height in text_pages:
            add_text(msp, page, page_height, scale)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    dxf.saveas(args.output)

    report = {
        "input": str(args.input),
        "output": str(args.output),
        "pages": pages,
        "rotation_applied_deg": degrees,
        "units": "mm",
        "mm_per_point": round(scale, 6),
        "entity_counts_by_layer": dict(counts.most_common()),
        "total_entities": sum(counts.values()),
    }
    LOG.info("wrote %s (%d entities)", args.output, report["total_entities"])
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2))
        LOG.info("wrote report %s", args.report)
    if report["total_entities"] == 0:
        LOG.warning(
            "no vector geometry found - the PDF is probably raster/scanned; "
            "vectorise it or build a spec for stage 2"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
