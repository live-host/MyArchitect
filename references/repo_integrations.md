# Repository Integrations

This document describes how `arch3d-master-skill` plugs into four open-source
projects. Each section gives the upstream URL, install command, the data
contract, and a drop-in adapter hook. Adapters live in the pipeline as thin
functions so upstream code stays untouched.

> All integration points are **optional**. The core pipeline (scripts 01–03)
> runs standalone; these hooks add training data, alternate exporters, or
> procedural content.

---

## 1. CubiCasa5k — floor-plan raster semantic parsing

- **Upstream:** <https://github.com/CubiCasa/CubiCasa5k>
- **Role:** turn a raster floor plan into per-class masks / polygons
  (walls, doors, windows, fixtures, room labels).
- **Why:** stage 1 needs vector geometry; CubiCasa gives you walls as polygons
  when the source PDF is scanned.

### Install

```sh
git clone https://github.com/CubiCasa/CubiCasa5k.git external/CubiCasa5k
cd external/CubiCasa5k
pip install -r requirements.txt
# download the pretrained model weights (see upstream README) into
# external/CubiCasa5k/pretrained/
```

### Data contract

```
input : plan.png (or PDF page rendered at 300 dpi)
output: {
  "walls":   [polygon, ...],   # image pixel coordinates
  "doors":   [polygon, ...],
  "windows": [polygon, ...],
  "rooms":   [{"label": str, "polygon": [...]}, ...]
}
```

### Adapter hook

```python
# arch3d/integrations/cubicasa.py
from pathlib import Path
import json, subprocess, sys

CUBICASA_DIR = Path("external/CubiCasa5k")

def parse_raster(plan_png: Path, out_json: Path) -> dict:
    """Run CubiCasa5k inference and normalise to the contract above."""
    subprocess.run(
        [sys.executable, str(CUBICASA_DIR / "run.py"),
         "--image", str(plan_png), "--out", str(out_json)],
        check=True,
    )
    return json.loads(out_json.read_text())
```

Then feed `walls` into stage 1 by converting pixel polygons to a DXF
`WALLS` layer (multiply by `25.4 / dpi` to get millimetres) before calling
`02_build_blender_scene.py --dxf`.

> License: CubiCasa5k is released for non-commercial research use. Check the
> upstream LICENSE before shipping in a product.

---

## 2. FloorplanToBlender3d — reference 2D→3D exporter

- **Upstream:** <https://github.com/GregB-G/FloorplanToBlender3d>
- **Role:** alternative exporter that raises wall segments into Blender from a
  raster plan. Useful as a cross-check for stage 2 geometry.
- **Why:** fast way to validate that our wall extraction matches a mature
  project before investing in the parametric builder.

### Install

```sh
git clone https://github.com/GregB-G/FloorplanToBlender3d.git external/FloorplanToBlender3d
cd external/FloorplanToBlender3d
pip install -r requirements.txt   # needs Blender 2.8+ on PATH or BLENDER_PATH
```

### Data contract

```
input : floorplan image + config.json (wall height, scale)
output: .blend + optional .obj
```

### Adapter hook

```python
# arch3d/integrations/fp2b3d.py
from pathlib import Path
import subprocess, sys

FP2B3D_DIR = Path("external/FloorplanToBlender3d")

def export_blend(plan_png: Path, out_blend: Path,
                 wall_height_mm: int = 2700, scale: float = 0.01) -> Path:
    subprocess.run(
        [sys.executable, str(FP2B3D_DIR / "FloorplanToBlender3d.py"),
         "--image", str(plan_png), "--output", str(out_blend),
         "--height", str(wall_height_mm), "--scale", str(scale)],
        check=True,
    )
    return out_blend
```

Use it to diff wall counts/heights against `build/scene.blend`; discrepancies
usually point at a colour-classification mistake in stage 1.

---

## 3. Infinigen — procedural assets and materials

- **Upstream:** <https://github.com/princeton-vl/infinigen>
- **Role:** generate furniture, vegetation, and PBR materials to dress the
  parametric envelope (cabinets are modelled by us; loose assets are not).
- **Why:** the walkthrough looks empty without furniture; Infinigen supplies
  licence-clean procedural props.

### Install

```sh
git clone https://github.com/princeton-vl/infinigen.git external/infinigen
cd external/infinigen
conda env create -f environment.yml
conda activate infinigen
```

### Data contract

```
input : constraint JSON (asset type, dimensions, seed)
output: .blend / .obj assets + textures, exported to assets/
```

### Adapter hook

```python
# arch3d/integrations/infinigen.py
from pathlib import Path
import json, os, subprocess, sys

INFINIGEN_DIR = Path("external/infinigen")

def generate_asset(kind: str, size_mm: tuple[int, int, int],
                   out_dir: Path, seed: int = 0) -> Path:
    """Generate one prop whose bbox matches the requested millimetre size."""
    out_dir.mkdir(parents=True, exist_ok=True)
    params = out_dir / "params.json"
    params.write_text(json.dumps({
        "asset": kind,
        "dimensions_m": [v / 1000.0 for v in size_mm],
        "seed": seed,
    }))
    env = {**os.environ, "BLENDER": os.environ.get("BLENDER", "blender")}
    subprocess.run(
        [sys.executable, "-m", "infinigen_examples.generate_individual_assets",
         "--config", str(params), "--output", str(out_dir)],
        cwd=INFINIGEN_DIR, env=env, check=True,
    )
    return out_dir
```

After generation, link assets into stage 2 with a small `bpy.data.libraries.load`
step or append their collection before saving `scene.blend`.

---

## 4. ATISS — autoregressive furniture layout

- **Upstream:** <https://github.com/nv-tlabs/ATISS>
- **Role:** generate plausible furniture layouts for each room polygon.
- **Why:** automates scene dressing so the walkthrough is furnished without
  manual placement.

### Install

```sh
git clone https://github.com/nv-tlabs/ATISS.git external/ATISS
cd external/ATISS
pip install -r requirements.txt
# download the pretrained weights (see upstream README) into external/ATISS/ckpts/
```

### Data contract

```
input : room polygon + room type + optional scene bounds
output: [{"class": "sofa", "position": [x,y,z], "rotation": radians,
          "size": [w,d,h]}, ...]   # metres
```

### Adapter hook

```python
# arch3d/integrations/atiss.py
from pathlib import Path
import json, subprocess, sys

ATISS_DIR = Path("external/ATISS")

def layout_room(room: dict, ckpt: Path, out_json: Path) -> list[dict]:
    """room = {'type': 'living', 'polygon': [[x,y], ...]} in metres."""
    spec = out_json.with_suffix(".in.json")
    spec.write_text(json.dumps(room))
    subprocess.run(
        [sys.executable, str(ATISS_DIR / "generate_scene.py"),
         "--room", str(spec), "--ckpt", str(ckpt), "--out", str(out_json)],
        cwd=ATISS_DIR, check=True,
    )
    return json.loads(out_json.read_text())
```

Convert each returned placement to a Blender empty/instance inside stage 2 (or
append generated assets from the Infinigen hook). ATISS coordinates are metres
with Y up; rotate `-90°` about X when importing into Blender if needed.

---

## Wiring the hooks together

A typical enriched run:

```text
plan.png
  └─(1) CubiCasa5k ──► walls/doors/windows polygons
        └─(2) stage 1 ──► plan.dxf (mm)
              └─(3) stage 2 (walls, ceiling, cabinets, glass)
                    ├─(4a) Infinigen ──► props
                    └─(4b) ATISS     ──► furniture layout
                          └─(5) stage 3 ──► Kaggle T4 x2 render
```

Keep `external/` out of git (see `.gitignore`) and pin each upstream commit in
`external/LOCK` for reproducibility:

```text
CubiCasa5k          <commit-sha>
FloorplanToBlender3d <commit-sha>
infinigen           <commit-sha>
ATISS               <commit-sha>
```

## License summary

| Project | License / terms |
|---|---|
| CubiCasa5k | Research / non-commercial (check upstream) |
| FloorplanToBlender3d | MIT |
| Infinigen | BSD-3-Clause (check asset licences) |
| ATISS | MIT (model weights may differ) |

You are responsible for complying with each upstream licence when distributing
generated scenes or rendered output.
