---
name: arch3d-master-skill
description: End-to-end 2D floor-plan to 3D architecture pipeline. Use when the user asks to parse a PDF/raster floor plan, repair a 180-degree rotation, split drawing colour layers, upgrade a plan to layered CAD/DXF, generate parametric walls/cove ceilings/modular cabinets/glass partitions in Blender or IFC, set up a walkthrough camera, or run a headless render on Kaggle T4 x2 GPUs.
---

# arch3d-master-skill

Master skill for the **2D → CAD → 3D → GPU render** pipeline used by the
MyArchitect repository. It turns a flat floor plan into an editable, layered CAD
file, then into a parametric 3D architectural scene, then renders it with a
Blender MCP server and/or a Kaggle GPU kernel.

## When to use this skill

Load this skill when the task involves any of:

- Reading a floor plan from PDF or image and extracting its vector geometry.
- Fixing a plan that is upside down (the classic **180° rotation bug**).
- Separating walls / glazing / furniture / annotations by **colour layer**.
- Upgrading a PDF to a clean, layered **DXF** with millimetre units.
- Building **parametric walls, cove ceilings, modular cabinets, glass
  partitions**, and a **walkthrough camera** in headless Blender.
- Exporting the same scene to **IFC** with IfcOpenShell.
- Shipping a render job to **Kaggle (Nvidia T4 x2)** and pulling the result.

## Pipeline at a glance

```
plan.pdf ──► [01 parse + upgrade] ──► plan.dxf + parse_report.json
                    │
                    ▼
              [02 build scene] ──► scene.blend + model.ifc + camera path
                    │
                    ▼
              [03 kaggle runner] ──► renders/*.png|mp4
```

Each stage is a standalone CLI, so any stage can be re-run or replaced.

| Stage | Script | Key output |
|---|---|---|
| 1. Parse & CAD upgrade | `scripts/01_parse_and_upgrade_cad.py` | `plan.dxf`, `parse_report.json` |
| 2. Build 3D scene | `scripts/02_build_blender_scene.py` | `scene.blend`, `model.ifc` |
| 3. GPU render | `scripts/03_kaggle_gpu_runner.py` | `renders/` |

## Prerequisites

```sh
# Python side (stage 1 + stage 3 driver)
python -m pip install pymupdf ezdxf kaggle

# Blender side (stage 2) — run the script with Blender's bundled Python
#   blender -b -P scripts/02_build_blender_scene.py -- --spec spec.json
# Optional IFC export inside Blender:
#   blender -b -P ... -- --ifc model.ifc   (requires ifcopenshell in Blender's Python)

# MCP (optional interactive editing) — configured in opencode.json
uvx blender-mcp
```

## Stage 1 — Parse and upgrade the CAD

```sh
python scripts/01_parse_and_upgrade_cad.py plan.pdf \
    --output build/plan.dxf \
    --rotate auto \
    --scale-factor 1.0 \
    --report build/parse_report.json
```

What it does:

1. Opens the PDF with **PyMuPDF** (`fitz`) and, in `--rotate auto` mode, detects
   upside-down pages from the dominant text direction and bakes a **180° fix**
   with `Page.show_pdf_page(..., rotate=180)`.
2. Extracts every vector path with `Page.get_drawings()`, groups paths by stroke
   and fill **colour**, and classifies them into semantic layers
   (`WALLS`, `GLAZING`, `FURNITURE`, `ANNOTATION`, or `STROKE_<hex>`).
3. Re-emits the geometry as an **ezdxf** drawing in **millimetres** with one DXF
   layer per colour class, plus a `TEXT` layer from `Page.get_text("words")`.

Always inspect `parse_report.json` — layer counts tell you whether the plan was
vector (thousands of items) or raster (near-zero items, needs vectorisation).

## Stage 2 — Build the Blender scene

```sh
blender -b -P scripts/02_build_blender_scene.py -- \
    --spec build/spec.json \
    --out-blend build/scene.blend \
    --ifc build/model.ifc \
    --resolution 1920x1080 \
    --frame-end 240
```

The script reads a JSON spec (see the default embedded example) and builds:

- **Parametric walls** from segments `{start, end, height, thickness}`.
- **Cove ceilings** — a recessed perimeter ring with a sculpted cove profile.
- **Modular cabinets** — repeated base units + countertop + door reveals.
- **Glass partitions** — thin panels with a transmissive glass material.
- **Walkthrough camera** — a keyframed camera path with a Track-To target.

Conventions are fixed: **millimetres in the spec**, **metres in Blender**,
**Z up**, origin at the plan's lower-left corner. If a `--dxf` is supplied the
script also pulls `WALL*` layers from the DXF produced by stage 1.

### Blender MCP

`opencode.json` registers the `blender` MCP server (`uvx blender-mcp`). With the
Blender add-on running, the agent can create/adjust objects interactively
instead of re-running the whole script.

## Stage 3 — Kaggle GPU render

```sh
# one-shot: push, poll, pull
python scripts/03_kaggle_gpu_runner.py run \
    --kernel-id live-host/myarchitect-render \
    --script scripts/02_build_blender_scene.py \
    --accelerator NvidiaTeslaT4 \
    --out renders/

# manage an existing kernel
python scripts/03_kaggle_gpu_runner.py status --kernel-id live-host/myarchitect-render
python scripts/03_kaggle_gpu_runner.py pull   --kernel-id live-host/myarchitect-render --out renders/
```

The runner wraps the target script into a Kaggle **script kernel**, writes
`kernel-metadata.json` with `enable_gpu: true`, pushes with
`kaggle kernels push`, polls until terminal, then downloads outputs with
`kaggle kernels output`. Requires `~/.kaggle/kaggle.json` (or
`KAGGLE_USERNAME` / `KAGGLE_KEY`).

## Quality gates

Before declaring a plan "done", confirm:

- [ ] `parse_report.json` shows a plausible wall count (not 0).
- [ ] DXF opens in a viewer with walls on the `WALLS` layer and mm units.
- [ ] No geometry is mirrored — check a known room against the source image.
- [ ] Walls are watertight (no gaps at corners) and heights match the spec.
- [ ] Ceiling cove reads as a recess, not a floating slab.
- [ ] Glass material has transmission > 0 and casts no hard shadow.
- [ ] Camera path stays inside the envelope and never clips walls.
- [ ] Render uses GPU (`scene.cycles.device == 'GPU'`) on Kaggle.

## Conventions & gotchas

- **Rotation:** PyMuPDF drawing coordinates are in page space. Always bake the
  rotation into a fresh document *before* extracting geometry.
- **Y axis:** PDF is Y-down, DXF/Blender are Y-up. Stage 1 flips
  `y → page_height - y`.
- **Units:** 1 PDF point = 25.4 / 72 mm ≈ 0.3528 mm. `--scale-factor`
  multiplies this when the drawing is not 1:1.
- **Raster plans:** `get_drawings()` is empty for scanned/raster PDFs. Run OCR +
  line vectorisation first, or supply a hand-built spec to stage 2.
- **Kaggle:** T4 x2 availability is account/quotient dependent; if
  `--accelerator` is rejected, drop it and set the accelerator in the Kaggle UI.

## References

- `references/repo_integrations.md` — adapters for CubiCasa5k,
  FloorplanToBlender3d, Infinigen, and ATISS.
- `opencode.json` — `blender-mcp` server registration.
- `install_skill.sh` — symlinks this repo into
  `~/.config/opencode/skills/my-architect`.
