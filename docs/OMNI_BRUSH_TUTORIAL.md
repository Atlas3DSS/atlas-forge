# Omni-Brush tutorial

Omni-Brush is the part of Atlas Forge, a fork of Blender 5.2.5 LTS (not an official Blender Foundation release), that turns a typed line into one mesh operation: a sculpt dab, a repair, a hollowing, a cut, or a welded part. Each operation is checked afterwards. A result that passes is written to the Verified Ledger. A result that fails is undone.

Every step on this page works offline. Only `/trellis` needs another program, a TRELLIS worker, and no step uses it.

References name a file in `scripts/startup/atlas_omni/` and a function or class in it.

## What you need to know first

Three facts decide whether a brush command does anything. All three come from the code.

1. **Sizes are in millimetres and Blender's scene is in metres.** A brush radius of 6 mm is 0.006 scene units. Blender's default cube is 2 m wide. Omni-Brush is built for models a few centimetres across.
2. **A command acts at an aim point.** The aim point is where the last stroke drawn with `D` lies on the active mesh or, with no stroke, Blender's 3D cursor (`_resolve_omni_target` in `__init__.py`). In a new scene the cursor is at the world origin, and Creative Mode does not draw it. If no vertex lies within the brush radius of the aim point, the command is refused.
3. **There is one ledger per file, not one per object.** This limits what `/rollback` and `/discard` can restore. See [Going back](#going-back).

## The brushes

`/brush`, `/hollow`, `/cut`, `/heal`, `/inspect`, `/stamp`, `/diag`, `/alpha` and `/trellis`, alone or followed by a space and more text, send the whole line to the brush compiler, `compile_omni_brush_prompt` in `omni_brush.py`. Every command but `/brush` runs its own operation. After `/brush` the compiler picks the operation from words in the line. The forms below were each passed through the compiler.

On success the bar shows `Omni-Brush <kind> (<aim>): <result> (<checkpoint id>)`. On refusal it shows `Omni-Brush <kind> rejected (<aim>): <reason>` in the error colour. A refused sculpt, stamp or alpha command, and any failed check, puts the mesh back from a copy that keeps less than the mesh had; see [Going back](#going-back). With no active mesh every brush command answers `Select a mesh object for Omni-Brush`.

### Sculpt kinds

All sculpt kinds run in one function, `apply_wall_guarded_sculpt_stroke`. A typed command makes one dab at the aim point, or a stroke along the `D` stroke, 4 mm deep times the strength.

| Kind | Typed form | What it does |
|---|---|---|
| clay | `/brush clay` | Builds material up along the local surface plane |
| crease | `/brush crease` | Carves a groove and pulls the surface toward it |
| pinch | `/brush pinch` | Pulls the surface sideways toward the dab and lifts a ridge |
| inflate | `/brush inflate` | Moves each vertex outward along its own normal |
| flatten | `/brush flatten` | Moves vertices toward a local plane |
| scrape | `/brush scrape` | Like flatten, but lowers high points only |
| smooth | `/brush smooth` | Relaxes the surface in several passes |
| grab | `/brush grab` | Drags vertices; with one dab it drags along the surface normal |
| mask and thicken | `/brush mask and thicken` | Marks vertices near the dab and moves only those outward |
| generic | `/brush`, `/brush carve`, or any `/brush` text with no recognised word | Carves inward along the normal |

- **Ledger:** one checkpoint `omni-brush <kind> (wall>=<floor>mm)` with a mesh copy. The generic kind is labelled `sculpt`.
- **Refused when:** no vertex moved (`no vertices moved within radius …`, no checkpoint), or the result is not closed or is under the wall floor (`rolled back: …`, a `failed` checkpoint).

Options you can add to the line:

- `radius 8mm` sets the radius. The default is 6 mm.
- `strength 80%`, or the words `gentle` (0.25) or `strong` (0.85). The default is 0.55.
- `keep walls >= 1.5mm`, `min wall 2mm` or `at least 3mm` raises the wall floor. The floor cannot be set under 1.2 mm; `keep walls >= 0.5mm` leaves it at 1.2 mm.
- `x-symmetry` or `mirrored` repeats the stroke on the other side of the object's own X = 0 plane, when the aim point is off that plane. `y-sym` does the same across Y.

Write each number before its word: `2mm wall 3mm drain`. In the other order the compiler can attach a number to the wrong word; `/hollow wall 2.5mm drain 4mm` is read as a 2.5 mm wall and a 2.5 mm drain.

### Surgery kinds

| Kind and typed forms | What it does | Ledger | Refused when |
|---|---|---|---|
| **Hollow and drain.** `/hollow`, `/hollow 2mm wall 3mm drain` | Subtracts a copy of the mesh shrunk toward the centre of its bounding box, then cuts one drain hole at the bottom centre. Not aimed. Defaults: 2 mm wall, 3 mm drain. | `hollow <wall>mm + 1 drain (<hole>mm)`, with a mesh copy | The volume did not fall, a trapped pocket was found, the mesh is not closed, or the thinnest wall is under the larger of 1.2 mm and 0.75 times the requested wall |
| **Keyed cut and peg.** `/cut`, `/cut at z=22mm with 6mm peg and 0.22mm clearance` | Adds two objects, `<object>_Lower` with a peg and `<object>_Upper` with a socket. The original object stays. The upper half becomes the active object. Not aimed. Defaults: half height, 6 mm peg, 0.22 mm clearance. | `keyed cut z=<height>mm (<clearance>mm clearance)`, with no mesh copy | Either half is not closed, or the thinner half is under 1.2 mm. Both new objects are then removed. |
| **Scar heal.** `/heal`, `/heal radius 5mm` | Smooths the surface within the radius of the aim point | `heal support scars (<n> verts)`, with a mesh copy | No vertex in reach (`scar heal affected 0 vertices …`, no checkpoint); not closed; under the floor |
| **Inspector repair.** `/inspect` | Deletes detached parts except the largest, merges doubles, fills holes. Not aimed. | `inspector repair (<n> islands, <n> edges)`, with a mesh copy. On a clean mesh it reports `mesh already manifold & watertight …` and writes nothing. | The audit score fell; not closed; under the floor |
| **Stamp and weld.** `/stamp`, `/stamp boss rivet`, `/stamp spike stud`, `/stamp lug bracket`, each with an optional `radius` | Unions a small part (rivet, spike or bracket) at the aim point, pointing along world +Z | `kitbash stamp-weld <part>`, with a mesh copy | The part lies wholly inside the solid (`… produced 0 surface change at target …`, no checkpoint); not closed; under 1.2 mm |
| **Masked TRELLIS weld.** `/trellis <prompt>` | Asks a TRELLIS worker for a part, in up to three attempts of up to 300 seconds each, imports it and unions it at the aim point. The program waits while the worker runs. Completes only in the dry-run setup described below. | One checkpoint per attempt, such as `trellis a0 generate failed` or `trellis a0 pass`, then `masked trellis weld (<prompt>)` with a mesh copy | No worker answers (`TRELLIS generation failed: …`, three `failed` attempt checkpoints, mesh as it was); not closed; under 1.2 mm. It never falls back to another operation. |

`/trellis` sends its request to the worker named in the file that `ATLAS_TRELLIS_DISCOVERY` points to, or else to the model server address. The only setup in which it has completed is a worker started with `--backend dry-run`, which returns a stand-in part without a GPU, together with `ATLAS_TRELLIS_DRY_RUN=1`; the result text then ends `local TRELLIS boolean weld (dry-run)`. Without that variable the command stops with `TRELLIS worker unavailable (fail-closed, no carve fallback): name 'json' is not defined` after the part has been welded in: the mesh stays changed, an object `AtlasTrellisCandidate_a0` is left in the scene, and no weld checkpoint is written (`brush_local_masked_trellis_weld` uses `json` without importing it). A worker started with `--backend gpu` and a real model has not been verified.

`/stamp` does not check that the part touches the model. Aimed away from the surface it adds a detached part and still records a verified checkpoint.

### Diagnostics and alpha

| Kind and typed forms | What it does | Ledger | Refused when |
|---|---|---|---|
| **Diagnostics.** `/diag` | Changes nothing. Stores overhangs, thin walls, trapped pockets and centre-of-mass stability on the object as `atlas_diagnostics_json`, and shows `Diagnostics: overhangs=… min_wall=…mm trapped=… stable=…`. | none | never |
| **Alpha stamp.** `/alpha <words>`, for example `/alpha stamp overlapping dragon scales radius 10mm` | Takes a 16-bit height image (128 x 128 from the built-in patterns) and presses it into the surface at the aim point | `alpha stamp <image id>`, with a mesh copy | No vertex moved (`alpha stamp moved 0 vertices …`, no checkpoint); not closed; under the floor |
| **Alpha rake.** `/alpha rake <words>`, for example `/alpha rake battle-damaged chainmail radius 7mm` | Repeats a tiling height image along the `D` stroke or, with no stroke, along a line two radii long through the aim point | `alpha rake <image id>`, with a mesh copy | As for the stamp (`alpha rake moved 0 vertices …`) |

The line is a rake when it has one of the words `rake`, `tile`, `chainmail`, `scale`, `stitch`, `stroke` or `seamless` and none of `stamp`, `anchored`, `rune` or `from photo`. Otherwise it is a stamp.

The image is not made from the meaning of the words. `synthesize_procedural_alpha_heightfield` in `sculpt_alpha.py` holds eight fixed procedural patterns, each picked by a keyword in the line (`scale` or `dragon`, `rune`, `chain`, `wax`, `cyber`, `barnacle`, `cape`, `armor`, and a few variants of each), and a ninth for a line with none of them. The seed is fixed, so two lines that pick the same pattern and mode give the same image, and no server or model is asked.

If the line holds a file path that starts with `/` or `~`, has no space, and ends in `.png`, `.jpg`, `.jpeg` or `.webp`, the image is made from that file instead. A missing file gives `Alpha photo file not found: <path>`. A bare file name is ignored and a built-in pattern is used. A relative path with a folder, or a path with a space, is cut to its last part and reported as not found. Only a PNG file was exercised.

The relief height is 0.22 times the radius, kept between 1.2 and 2.4 mm. The image is saved in the ledger's `alphas/` folder and attached to a Blender brush named `AtlasAlpha_…`; both stay when the command is refused.

### Fork, keep, blend, discard and rollback

- `/fork <prompt>` adds three previews beside the model: A is two sculpt strokes, B is an alpha stamp or rake, C is a group of welded parts. The model is not changed and nothing is written to the ledger.
- `/keep A`, `/keep B` or `/keep C` applies one candidate to the model. `/blend` applies A and then B. Each writes one checkpoint, `fork keep <letter> (…)` or `fork blend A+B (…)`. `/discard` removes the previews and writes a `fork discard (…)` checkpoint.
- With no fork, `/keep` marks the last brush result as kept, and `/discard` reverses the last brush result that has not been kept.
- `/rollback` restores the active mesh from a checkpoint.

The exact forms, result texts and failure messages are in the [command table](ZERO_CHROME.md#typed-commands). Step 5 below uses them.

## What the checks are

**The wall floor.** The floor is 1.2 mm unless the line raises it (`HARD_MIN_WALL_FLOOR_MM`). It is applied in three places:

- A vertex that a sculpt or alpha operation moves inward may move no further than the distance to the opposite wall, measured by a ray, minus the floor.
- After a sculpt or alpha operation the whole mesh is audited. While its thinnest wall is under the floor, the stroke is scaled back in up to sixteen rounds, first at the thin faces and then everywhere; the last round removes the stroke (`_backoff_mesh_for_wall_floor`). A stroke with nothing left is refused as having moved no vertex. On a mesh already under the floor, every sculpt and alpha command ends this way.
- Before a checkpoint is written, the thinnest wall is compared with the floor, with a tolerance of 0.001 mm (`_commit_surgery_ledger`). Under the floor, or with no wall measured, the operation is put back and recorded as `failed`.

What the floor does not cover. The audit measures the wall at face centres, and on a mesh of 4,000 triangles or more at every n-th triangle only, so a thin spot between samples can be missed. Hollow is checked against the larger of 1.2 mm and 0.75 times the requested wall, not against the requested wall. `/repair`, `/audit` and `/diag` report the thinnest wall and do not enforce the floor.

**Manifold and watertight.** Every operation ends with an audit of the triangulated mesh (`audit_bmesh_object` in `geometry_audit.py`). Manifold means no edge has zero or more than two faces, no vertex is non-manifold, and there are at least four faces. Watertight means manifold with no open edge. If the result is not both, the mesh is put back as it was and the result is reported as rolled back.

**Booleans.** Hollow, cut, stamp and the TRELLIS weld use Blender's Boolean modifier with the `MANIFOLD` solver, or `EXACT` where that solver is not available (`_apply_manifold_boolean`).

**The ledger.** A passed operation appends one `verified` checkpoint and a failed one a `failed` checkpoint (`_commit_surgery_ledger`). A checkpoint holds a label, the audits before and after, the operation's measurements, and a SHA-256 of the result's geometry: the vertex positions rounded to 0.01 mm and the triangles. Each checkpoint also stores a SHA-256 chained to the one before (`append_checkpoint` in `verified_ledger.py`). A verified checkpoint, except that of `/cut`, also stores a copy of the mesh as `mesh_snapshot.json.gz`, which `/rollback` uses. The first accepted result in an empty ledger is preceded by a `baseline <object>` checkpoint holding the mesh as it was.

## Part 1: typed commands

### Step 0: make a test piece

Work in a new file. This script deletes every object in the scene.

1. Press `Ctrl+F10` for Power User Mode and open the **Scripting** workspace.
2. In the Text Editor press **New**, paste this script and press **Run Script**.
   ```python
   import bpy, bmesh
   from mathutils import Matrix

   def test_piece(name, sx, sy, sz, cuts, origin_on_top):
       """A solid block, sizes in metres. With origin_on_top the object origin sits on the top face."""
       bm = bmesh.new()
       shift = -sz / 2 if origin_on_top else 0.0
       bmesh.ops.create_cube(bm, size=1.0, matrix=Matrix.Translation((0, 0, shift)) @ Matrix.Diagonal((sx, sy, sz, 1.0)))
       if cuts:
           bmesh.ops.subdivide_edges(bm, edges=bm.edges[:], cuts=cuts, use_grid_fill=True)
       bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
       mesh = bpy.data.meshes.new(name)
       bm.to_mesh(mesh)
       bm.free()
       obj = bpy.data.objects.new(name, mesh)
       bpy.context.scene.collection.objects.link(obj)
       obj.location = (0, 0, sz if origin_on_top else sz / 2)
       return obj

   for o in list(bpy.data.objects):
       bpy.data.objects.remove(o)
   plate = test_piece("Plate", 0.040, 0.040, 0.006, 24, True)      # 40 x 40 x 6 mm, origin on the top face
   thin = test_piece("ThinPlate", 0.040, 0.040, 0.0025, 24, True)  # 40 x 40 x 2.5 mm
   block = test_piece("Block", 0.024, 0.024, 0.024, 0, False)      # 24 mm cube, origin at its centre
   cut_block = test_piece("CutBlock", 0.024, 0.024, 0.024, 0, False)
   thin.location.x = 0.06
   block.location.x = -0.06
   cut_block.location.x = -0.12
   bpy.ops.object.select_all(action="DESELECT")
   plate.select_set(True)
   bpy.context.view_layer.objects.active = plate
   bpy.context.scene.cursor.location = plate.location              # aim point: centre of Plate's top face
   ```
   Result: four small objects. `Plate` is selected and active, and the 3D cursor is at the centre of its top face. The scene has no camera, so Creative Mode keeps your view.
3. Save the file with Blender's File menu. The ledger is kept in `.atlas_ledger` next to it.
4. Go to the **Layout** workspace, put the pointer over the 3D viewport and choose **View > Frame Selected**. The pieces are a few centimetres across.
5. Press `Ctrl+F10` for Creative Mode.

To work on another piece, switch to Power User Mode, click it, and switch back. To aim at the active piece's origin, run this line in the Python console of the Scripting workspace first:

```python
bpy.context.scene.cursor.location = bpy.context.object.matrix_world.translation
```

In Creative Mode you can aim instead by holding `D` and dragging across the piece before you type.

### Step 1: a first stroke

With `Plate` active, press `Space`, type `/brush crease` and press `Enter`.

Result: a round dent with a pinched centre appears at the middle of the top face. The bar shows `Omni-Brush crease (3d_cursor): verified (chk-…)`. 44 vertices move, by 1.26 mm at most, and the thinnest wall goes from 6.0 mm to 4.75 mm. Press `L`: the strip shows `01 baseline Plate` and `02 omni-brush crease (wall>=1.2mm)`, both with a filled square.

Try the same line on Blender's 2 m default cube and it is refused with `no vertices moved within radius 6.0mm at target …`, because no vertex is within 6 mm of the cursor. No checkpoint is written.

### Step 2: the wall floor

Make `ThinPlate` active and move the cursor to it with the console line above. It is 2.5 mm thick. Type `/brush carve`.

The line asks for a carve 4 mm x 0.55 = 2.2 mm deep. That would leave 0.3 mm. Result: the carve stops at 1.3 mm deep and the wall under it is 1.2 mm. 12 vertices are clamped.

Now type `/discard`. It is refused: `discard rollback failed: Checkpoint chk-… belongs to object 'Plate', not active object 'ThinPlate'`. The only earlier mesh copies in this ledger are `Plate`'s, and `ThinPlate` has no baseline, so its first result cannot be reversed from the ledger.

### Step 3: surgery commands

Make `Block` active. Type `/hollow 2mm wall 3mm drain`.

Result: the cube becomes a shell with a hole in the bottom centre. The volume goes from 13.82 cm3 to 6.09 cm3 (56 % less), the audited thinnest wall is 2.12 mm, and no trapped pocket is found. The strip shows `hollow 2.0mm + 1 drain (3.0mm)`.

The hollow shape is the mesh scaled toward the centre of its bounding box, by 1.06 times the wall on each side (`brush_hollow_and_drain`). On a box this gives an even wall. On an irregular shape the wall is not even.

Other commands on the test pieces, in this order:

| Active object | Type | Result |
|---|---|---|
| `CutBlock` | `/cut` | Two new objects, `CutBlock_Lower` and `CutBlock_Upper`, cut at z = 12 mm. Peg 6.00 mm, socket 6.44 mm. `CutBlock` itself is unchanged, and `CutBlock_Upper` is now the active object. |
| `Plate`, with the cursor moved back to it | `/heal` | 44 vertices around the crease are smoothed; the roughness measure falls by 24 %. |
| `Plate` | `/stamp spike stud radius 3mm` | A spike is welded onto the top face at the cursor. The thinnest wall is now 2.26 mm, at the spike. |
| `Plate` | `/diag` | No change. The bar shows `Diagnostics: overhangs=0 min_wall=2.2647mm trapped=0 stable=True`. |
| `Block` | `/inspect` | Nothing to repair: `mesh already manifold & watertight (no changes needed; no ledger checkpoint written)`. |

### Step 4: find the checkpoints

Press `L`. The strip lists the last 8 checkpoints with their labels: after step 3 there are seven, from `01 baseline Plate` to `07 kitbash stamp-weld spike_stud`. A filled square is a verified checkpoint. An outline square is any other state, such as a result that failed a check and was put back.

The full record is in the folder `.atlas_ledger` next to the file. `snapshots/<checkpoint id>/geometry_audit.json` holds the audits before and after and the operation's measurements, and `mesh_snapshot.json.gz` the mesh copy. [Tutorial 3](TUTORIAL_03_offline_commands_and_ledger.md), step 7, checks the hash chain.

### Step 5: go back, then fork

Make `Plate` active.

1. Type `/rollback`. Result: the spike is gone. The bar shows `restored 'Plate' to chk-… (seq 6, …`, and the head line in the strip moves to `06 heal support scars (44 verts)`.
2. Type `/rollback 1`. Result: `Plate` is the plain plate again, restored from its baseline.
3. Type `/fork make it look melted and gothic`. Result: three objects, `Plate_Fork_A`, `Plate_Fork_B` and `Plate_Fork_C`, appear beside `Plate` along +X; the first overlaps `ThinPlate`. The bar shows `forked candidates A/B/C (3d_cursor); use /keep A|B|C, /blend, or /discard`. `Plate` is unchanged.
4. Type `/keep B`. Result: the previews are removed and candidate B, an alpha stamp, is applied to `Plate`. The bar shows `kept fork candidate B` and the strip a new entry, `08 fork keep B (make it look melted and go)`.
5. Type `/discard`. It is refused with `Nothing proposing to discard — use /rollback <checkpoint_id> to revert kept work`, because the result was kept.
6. Make `ThinPlate` active and type `/rollback`. It is refused: the newest earlier mesh copy belongs to `Plate`. `/rollback 3` names `ThinPlate`'s own checkpoint and is accepted.

A fork made at the spike of step 3, before the rollback, reports `forked candidates A/C`: candidate B fails there, and `/keep B` then answers `fork B failed verification (…)`.

## Part 2: Python calls

Run these in the Text Editor of the Scripting workspace, in Power User Mode. Start from a new file: run the Step 0 script again and save the file. They work offline.

### A stroke along a path

```python
import bpy
from pathlib import Path
from atlas_omni import omni_brush as ob
from atlas_omni.verified_ledger import AtlasVerifiedLedger

plate = bpy.data.objects["Plate"]
top = plate.location.z
ledger_dir = Path(bpy.data.filepath).parent / ".atlas_ledger"

program = ob.compile_omni_brush_prompt("crease radius 5mm strong")
stroke = [(-0.010, 0.0, top), (0.0, 0.0, top), (0.010, 0.0, top)]   # world positions in metres
with AtlasVerifiedLedger(ledger_dir) as ledger:
    result = ob.apply_wall_guarded_sculpt_stroke(
        plate, stroke_points_world=stroke, program=program, inward=True, depth_mm=3.0, ledger=ledger)
print(result.ok, result.reason, result.metrics["affected_verts"], result.metrics["min_remaining_wall_mm"])
```

Result: a 20 mm groove across the plate. It prints `True verified 104 4.4074`.

### An alpha stamp

```python
alpha, source = ob.synthesize_or_convert_sculpt_alpha(
    prompt="dragon scale", alpha_library_dir=ledger_dir / "alphas",
    mode="stamp", client=None, prefer_neural_ipc=False)
with AtlasVerifiedLedger(ledger_dir) as ledger:
    result = ob.apply_sculpt_alpha_stamp(
        plate, alpha=alpha, center_world=(0.0, 0.012, top), radius_mm=8.0, amplitude_mm=1.5, ledger=ledger)
print(source["pipeline"], result.ok, result.metrics["affected_verts"])
```

Result: a raised pattern beside the groove. It prints `cpu_procedural_heightfield True 72`. With `client=None` the pattern comes from the built-in procedural generator. With a model server client the image is requested from the server first; that path was not exercised. A photo can be used in place of a prompt through `photo_path`.

### Forking: three candidates for an unclear request

The code calls this uncertainty-gated forking. The score behind it is a keyword-and-pattern heuristic computed offline from the text. It is not a model's uncertainty, and no model server is involved.

```python
proposal = ob.compile_omni_brush_candidates("make it look melted and gothic")
print(proposal.forked, proposal.assessment.confidence)
for candidate in proposal.candidates:
    print(candidate.slot, candidate.label)
```

Result:

```
True 0.2124
A A: Sculpt Combo (Inflate Bulge + Drip Drag)
B B: 16-bit Alpha (Zero-Border Stamp)
C C: Kitbash Weld (Manifold Spike/Barnacle Cluster)
```

How the score is computed (`assess_brush_prompt_confidence`): it starts at 0.56, adds 0.30 for a tool word such as `hollow` or `crease`, up to 0.12 for numbers with units and 0.05 for a parameter word such as `radius`, then is multiplied by 0.77 for each mood word such as `melted` or `gothic`, by 0.76 for each `but` or `while`, by 0.82 when three or more words name no tool, and by 0.78 for a vague phrase such as `make it`, and is finally limited to the range 0.10 to 0.99. At 0.85 or above this Python call gives one direct candidate. Below 0.85 it forks. `crease radius 5mm` scores 0.99 and gives one candidate. The typed `/fork` always gives three candidates, whatever the score.

A fork has three candidates (`compile_omni_brush_candidates`): A is two sculpt strokes, B is an alpha stamp or rake, C is a group of welded parts. Which strokes, which alpha mode and which parts are chosen by more word lists.

Apply a choice:

```python
stroke = [(-0.008, -0.012, top), (0.0, -0.012, top), (0.008, -0.012, top)]
with AtlasVerifiedLedger(ledger_dir) as ledger:
    outcome = ob.apply_fork_selection(
        plate, proposal, action="pick_A", stroke_points_world=stroke,
        alpha_library_dir=ledger_dir / "alphas", ledger=ledger)
print(outcome["ok"], outcome["reason"])
```

It prints `True verified`. The actions (`apply_fork_selection`):

| `action` | What it does |
|---|---|
| `pick_A`, `pick_B`, `pick_C` | Applies that candidate and writes one checkpoint. If the candidate fails, or the result is not closed or is under 1.2 mm, the mesh is put back. |
| `blend_AB` | Applies candidate A and then candidate B to the same mesh, one after the other, with the same checks. It is not a mix of the two shapes. |
| `discard` | Leaves the mesh untouched, checks that its geometry hash has not changed, and writes a checkpoint for the discard. |

On a fresh `Plate` each, all five actions returned `ok`, and `discard` returned `restored_exact: True`.

## Going back

- **Automatic.** When an operation fails a check, the mesh is put back from a copy taken before the operation and a `failed` checkpoint is written. A sculpt, stamp or alpha command refused for changing nothing puts the mesh back the same way.
- **`/discard`.** After `/fork`, it removes the previews. Otherwise it reverses the last brush result on the active mesh, if that result has not been kept.
- **`/rollback`.** With no argument it restores the newest verified checkpoint before the head that holds a mesh copy. `/rollback <number>` or `/rollback <checkpoint id>` names one.

All three rebuild the mesh from a stored copy of its vertices, faces, material slots, smooth flags, UV maps and vertex groups (`_snapshot_mesh`, `_restore_mesh`). Seams, sharp edges, custom normals and colour attributes are dropped, and shape keys are not stored. So a refused command is not always without effect on such a mesh. `/rollback` and `/discard` also restore the object's world matrix, work only on the object the checkpoint was taken from, and cannot use a `/cut` checkpoint or a failed one. Only the first object worked on in a ledger has a baseline. The full list of limits is in [ZERO_CHROME.md](ZERO_CHROME.md#going-back).

The brush operators register no Blender undo step. Save the file before a command you may want to reverse some other way, and use Blender's **File > Revert**.

## The proof

The repository contains a test that runs every brush kind on a generated model inside Atlas Forge, renders before and after pictures, and writes one report.

### Reproduce it

```sh
CUDA_VISIBLE_DEVICES="" atlas-forge -b --factory-startup --python-exit-code 1 \
  --python tests/test_omni_brush_full_matrix_live.py -- --out-dir ./omni_brush_matrix_out
python3 tools/compose_omni_brush_contact_sheets.py --out-dir ./omni_brush_matrix_out
```

The first command starts the TRELLIS worker in its dry-run mode as a separate Python process. It ends with a line starting `ATLAS_OMNI_BRUSH_FULL_MATRIX_PASS`, or stops at the first failed assertion. The second command needs the Pillow package and the DejaVu fonts. Everything is written under `--out-dir`.

### What it checks

It has 18 entries (`tests/test_omni_brush_full_matrix_live.py`). The test runs in background mode, with no window. Every entry calls a Python brush function directly, with stroke positions chosen by the test. It does not go through the input bar or the typed-command operator, and no stroke is drawn by hand.

| Entries | What must hold for the test to pass |
|---|---|
| 01 to 09, sculpt: clay, crease, pinch, inflate, flatten with scrape, smooth, grab, mask and thicken, clay with X symmetry | The prompt compiles to the expected kind. The stroke is accepted. The mesh stays manifold and watertight. More than 20 vertices move and the largest move is over 0.25 mm. Then the same brush is run 5 mm deep on a 2.5 mm plate and the thinnest wall must stay at or above the floor. |
| 10 hollow and drain | Accepted, manifold and watertight |
| 11 keyed cut and peg | Both halves manifold and watertight |
| 12 scar heal | Roughness measure falls by more than 30 % |
| 13 inspector repair | Two detached parts removed, open edges closed, result watertight |
| 14 stamp and weld | Three parts welded, result manifold and watertight |
| 15 masked TRELLIS weld | Accepted, manifold and watertight. The worker runs in dry-run mode; no TRELLIS model is loaded. |
| 16 prompt alpha stamp, 17 alpha rake, 18 photo alpha | Accepted. The stamp image's border and the rake image's seam have zero error. For the stamp and the rake the thinnest wall is at least 1.2 mm. For the photo, a lighting gradient is reduced by at least 70 %. Entries 16 and 17 take their image from a stand-in server inside the test; no model is used. |
| Forking | Two plain prompts give one candidate. Five unusual prompts each score under 0.85 and give three candidates; every candidate and `blend_AB` leave the mesh manifold and watertight; `discard` leaves the exact geometry hash on the first prompt. |
| Ledger | The hash chain verifies. |

The test counts flatten and scrape as one entry and X symmetry as its own entry. That is how nine sculpt entries, six surgery entries and three alpha entries make 18.

### Results

`docs/evidence/omni_brush_full_matrix_report.json` holds one recorded run. It was not re-run.

| Field | Value |
|---|---|
| `binary_version_line` | `Atlas Forge 5.2.5 LTS` |
| `blender_version` | `5.2.5 LTS` |
| `release_tarball_name` | `atlas-forge-5.2.5-linux-x64.tar.gz` |
| `release_tarball_sha256` | `b6cb1968251b175e42c2b860c8d962eaead08b79d2e7c75bdd5045590f6c218f` |
| `renderer` | `Cycles CPU (headless, 0 GPUs)` |
| `captured_at_utc` | `2026-11-29T22:51:18Z` |
| `gpu_used` | 0 |
| `brush_matrix_count` | 18 |
| `all_brushes_manifold` | `true` |
| `uncertainty_forking.weird_prompt_count` | 5 |
| `verified_ledger.ok` | `true` |
| `verified_ledger.checkpoint_count` | 109 |

The version line, bundle name, bundle hash and renderer are text passed on the test's command line. The test does not measure them. `blender_version` is read from the program.

All 18 entries are recorded manifold and watertight, each with mesh statistics before and after, a checkpoint id and the checkpoint's chain hash. No entry was refused or rolled back. The smallest wall recorded anywhere in the report is 1.2 mm, in the thin-plate probes of entries 05 and 07.

| Entry | Compiled kind | Vertices moved | Largest move (mm) | Volume change (cm3) | Thin-plate probe: thinnest wall (mm), vertices clamped |
|---|---|---|---|---|---|
| 01 clay | `clay` | 214 | 2.75 | +0.65 | 2.50, 0 |
| 02 crease | `crease` | 191 | 3.09 | -0.30 | 1.34, 16 |
| 03 pinch | `pinch` | 524 | 0.93 | +0.10 | 2.50, 0 |
| 04 inflate | `inflate` | 196 | 3.54 | +0.72 | 2.50, 0 |
| 05 flatten and scrape | `scrape` | 807 | 4.22 | -0.59 | 1.20, 44 |
| 06 smooth | `smooth` | 978 | 0.31 | -0.00 | 2.50, 0 |
| 07 grab | `grab` | 140 | 14.26 | +1.14 | 1.20, 40 |
| 08 mask and thicken | `mask_thicken` | 530 | 2.70 | +0.60 | 2.50, 0 |
| 09 clay with X symmetry | `clay` | 252 | 3.08 | +0.82 | 2.50, 0 |

| Entry | Recorded result |
|---|---|
| 10 hollow and drain | Volume 40.00 to 11.50 cm3 (71.2 % less), 0 trapped pockets. Requested wall 2.0 mm; audited thinnest wall afterwards 1.89 mm. |
| 11 keyed cut and peg | Cut at z = 22 mm. Peg 6.00 mm, socket 6.44 mm, clearance 0.22 mm. |
| 12 scar heal | 468 vertices, roughness measure down 68.4 % |
| 13 inspector repair | 2 detached parts removed, 8 open edges closed |
| 14 stamp and weld | Spike, rivet and bracket welded into one shell, +0.29 cm3 |
| 15 masked TRELLIS weld | One part welded, +0.92 cm3. Dry-run worker. |
| 16 prompt alpha stamp | 867 vertices, largest move 2.16 mm, border error 0.0, thinnest wall afterwards 6.0 mm |
| 17 alpha rake | 1,110 vertices along a 40.5 mm path, largest move 1.75 mm, seam difference 0.0. 153 vertices were limited by the wall guard. Thinnest wall afterwards 3.49 mm. |
| 18 photo alpha | 876 vertices, lighting gradient down 76.0 %, border error 0.0 |

Forking, as recorded:

| Prompt | Score | Candidates A, B, C: audited thinnest wall (mm) | A then B | Discard |
|---|---|---|---|---|
| `melted gothic wax dripping off rusty iron` | 0.10 | 6.0, 1.57, 1.81 | ok | exact hash kept |
| `make it chunky cyber-organic for 28mm` | 0.142 | 6.0, 1.45, 2.64 | ok | not run |
| `beat up the cape dramatically` | 0.2124 | 6.0, 1.22, 1.67 | ok | not run |
| `squish like old clay but keep armor crispy` | 0.3875 | 6.0, 6.0, 5.70 | ok | not run |
| `corrupted eldritch barnacles creeping over ancient bronze` | 0.10 | 6.0, 1.63, 1.80 | ok | not run |

All fifteen candidates and all five A-then-B results are recorded manifold and watertight. The two plain prompts, `hollow 2mm with 3mm drain holes` and `smooth brush radius 6mm, keep walls >= 1.2mm`, each scored 0.99 and gave one candidate.

How to read these numbers:

- **The thin-plate probe exercised the guard for three kinds.** Crease, flatten with scrape, and grab had vertices clamped and ended at or above 1.2 mm. For the other six entries no vertex was clamped and the plate stayed 2.5 mm, because those strokes did not move the plate's surface inward. For them the probe shows that the stroke did no harm, and it does not show the guard acting.
- **The alpha rake entry shows the guard acting on raised relief.** 153 of its vertices were limited and the entry ended at 3.49 mm.
- **The hollow entry asked for 2.0 mm and measured 1.89 mm.** Hollow is accepted down to 0.75 times the requested wall. See the note on hollowing in Part 1.
- **Entry 15 did not use a TRELLIS model and entries 16 and 17 did not use an image model.** See the table under [What it checks](#what-it-checks).
- **`max_border_displacement_mm` is 0.0 by construction.** `apply_sculpt_alpha_stamp` sets it to zero and never updates it. The border check that carries information is `border_max_error`, measured on the image.

![Contact sheet: 18 panels in six rows, each with a rendering before and after one brush operation and a line of measured values](screenshots/omni_brush_full_matrix_contact_sheet.png)

*The contact sheet made by `tools/compose_omni_brush_contact_sheets.py` from the same run. Each panel shows a clay-coloured test shape before and after one operation. Panels 10 and 11 show cut-open views. In the nine sculpt panels the value after `Wall>=` is the thin-plate probe result, not the wall of the shape in the picture. In panel 10, `Wall 2.0mm` is the requested wall.*

![Swatch sheet: five rows, one per prompt, each with a plain patch, candidates A, B and C, and A followed by B](screenshots/weird_prompts_multicandidate_swatches.png)

*The forking swatches from the same run. Each row is one prompt applied to a curved 44 mm patch: the patch before, candidate A (two sculpt strokes), candidate B (alpha relief), candidate C (welded parts), and A followed by B.*

## What it does not do

- It does not show where it will act. With no stroke the aim point is the 3D cursor, which Creative Mode does not draw.
- It does not work at Blender's default scale. Radius and depth are millimetres in a metre scene.
- It does not use a model to understand the line. The compiler and the fork score are word lists.
- It does not make an alpha from the meaning of the words; a keyword picks one of nine fixed patterns. It does not ask a model for one from a typed line.
- It does not complete `/trellis` outside the dry-run setup, and the program does not respond while `/trellis` waits.
- It does not let you pick a fork candidate by clicking. You choose by typing.
- It does not restore everything, and a put-back drops seams, sharp edges, custom normals and colour attributes. See [Going back](#going-back).
- It does not check a wall everywhere, and it does not check that a stamped part touches the model.
- It does not give an even wall when hollowing an irregular shape.

## How these steps were checked

The commands of Part 1, in the order given, and the Python calls of Part 2 were run with the program from the release bundle in background mode, each line passed to the command function `_submit_omni_prompt`. The texts and numbers quoted in Parts 1 and 2 come from those runs, and the compiler forms in the tables were run through `compile_omni_brush_prompt` in the same program. Nothing on this page was typed into the input bar of a window: the key presses, the Power User Mode clicks, Step 0 items 3 to 5 and the appearance of each result on screen were not exercised. The one recorded run of a stroke drawn with `D` and a command typed with key events is described in [ZERO_CHROME.md](ZERO_CHROME.md#docsevidencex11_space_keymap_reportjson).

The proof test was not re-run; the Results section reports the recorded run. The recorded typed-command run, with its 16 checks, is described in [ZERO_CHROME.md](ZERO_CHROME.md#docsevidenceomni_input_typed_e2e_reportjson).
