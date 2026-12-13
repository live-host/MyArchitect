# MyArchitect

An **OpenCode master skill** (`arch3d-master-skill`) for turning 2D floor plans
into upgraded CAD and parametric 3D architecture, then rendering it on GPUs.

```
plan.pdf ──► layered DXF ──► Blender/IFC scene ──► Kaggle T4 x2 render
```

## What's inside

| Path | Purpose |
|---|---|
| `SKILL.md` | Master skill instructions (YAML frontmatter + workflow) |
| `opencode.json` | Registers the `blender` MCP server via `uvx blender-mcp` |
| `install_skill.sh` | Symlinks the repo to `~/.config/opencode/skills/my-architect` |
| `scripts/01_parse_and_upgrade_cad.py` | PyMuPDF 180° fix, colour-layer extraction, ezdxf upgrade |
| `scripts/02_build_blender_scene.py` | Headless Blender/Bifrost: walls, cove ceilings, cabinets, glass, camera, IFC |
| `scripts/03_kaggle_gpu_runner.py` | Kaggle T4 x2 push / status / pull runner |
| `references/repo_integrations.md` | Hooks for CubiCasa5k, FloorplanToBlender3d, Infinigen, ATISS |

## Quick start

```sh
git clone git@github.com:live-host/MyArchitect.git
cd MyArchitect
./install_skill.sh

# 1) parse a plan into CAD
python scripts/01_parse_and_upgrade_cad.py plan.pdf -o build/plan.dxf --rotate auto

# 2) build the 3D scene (run with Blender, not plain Python)
blender -b -P scripts/02_build_blender_scene.py -- --spec build/spec.json --out-blend build/scene.blend

# 3) render on Kaggle
python scripts/03_kaggle_gpu_runner.py run \
  --kernel-id live-host/myarchitect-render \
  --script scripts/02_build_blender_scene.py \
  --out renders/
```

## Requirements

- Stage 1: `pymupdf`, `ezdxf`
- Stage 2: Blender 4.x (bundled Python), optional `ifcopenshell`
- Stage 3: `kaggle` CLI + credentials (`~/.kaggle/kaggle.json`)
- MCP: [`uv`](https://docs.astral.sh/uv/) (`uvx blender-mcp`)

See `SKILL.md` for the full workflow, conventions, and quality gates.
