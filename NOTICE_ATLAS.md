# Atlas Forge — Attribution, License Boundaries & Trademark Notice

**Attribution:** Built on Blender 5.2.5 LTS (GNU GPL-3.0-or-later, upstream `v5.2.5` @ `5f2fd03c4701bff02694e06c861d9a4658155710`). Not an official Blender Foundation release.

## License (GPL-3.0-or-later)
- Upstream Blender source files and all modifications linked or loaded into the Atlas Forge binary (including `scripts/startup/atlas_omni/`) are distributed under the GNU General Public License, Version 3 (or later), retaining all upstream `doc/license/` notices and copyright headers.
- Out-of-process services remain separate programs communicating strictly over loopback HTTP/SSE and atomic file manifests:
  - `atlas-ingine` / `ingine-serve` (Apache-2.0) on `127.0.0.1:8003` (`atlas-omni-ipc/v1`)
  - TRELLIS.2-4B 3D worker (MIT, `workers/trellis_mit/`) over `POST /v1/atlas/3d/trellis` + staged `.glb`
  - Godot by Atlas (MIT) over `127.0.0.1:47192` (`atlas-asset-bridge/v1`)
  - DragonFruit by Atlas (AGPL-3.0-or-later) over `127.0.0.1:47391` (`atlas-mesh-handoff/v1`)

## Trademark Separation
- "Blender" and the Blender logo are registered trademarks of the Blender Foundation.
- "Atlas Forge" is Atlas Creative Lab's independent distribution name (`-DATLAS_BRAND_NAME="Atlas Forge"`, `brand.products.blender.name = "Atlas Forge"`), retaining nominative attribution ("Built on Blender 5.2.5 LTS. Not an official Blender Foundation release.") and excluding all Blender Foundation logo and desktop launcher artwork.
