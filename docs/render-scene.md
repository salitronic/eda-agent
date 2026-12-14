# Reuse a PCB render in another scene

Call `pcb_render_3d` with these arguments to render a PNG and export a board
without reference designators, comments or other overlay lettering.

```json
{
  "view": "top",
  "background": "studio",
  "output_path": "renders/board.png",
  "silk_text": false,
  "scene_out": "renders/board.npz"
}
```

Both options are independent. By default lettering is visible and no archive
is written. Hiding text keeps silkscreen lines, arcs and outlines on both
faces. Text converted to drawing primitives remains visible.

The result includes `scene_out` when requested. Use a different file from the
PNG. The archive contains the board and any loaded component meshes after
view-dependent turnover, before adding a floor. Lights, camera and background
are excluded. A flat top or bottom preview can export a mesh without a native
tracer. Angled views still require the tracer.

## Read the version 1 archive

```python
import json
import numpy as np

with np.load("renders/board.npz", allow_pickle=False) as data:
    meta = json.loads(data["metadata"].item())
    print(meta["size_mm"], meta["thickness_mm"])
    triangles = data["positions"][data["indices"]]
    material = meta["materials"][int(data["material_ids"][0])]
    tex = meta["textures"][0]
    rgba = data["texture_0_rgba"].reshape(tex["height"], tex["width"], 4)
```

- `positions` and `normals` have three columns per vertex, and `uvs` has two.
  Positions are in millimetres relative to the board centre in XY. The board
  spans Z from zero to its thickness.
- Each row of `indices` holds three zero-based vertex indices. The matching
  entry in `material_ids` selects a material in the JSON metadata.
- A material's nonnegative `texture` index selects an entry in `textures`.
  Each entry supplies width, height and `wrap_u`. The corresponding raw
  byte arrays are `texture_N_rgba`, `texture_N_params` and, when present,
  `texture_N_fine`, with N starting at zero. Rows retain renderer order.
