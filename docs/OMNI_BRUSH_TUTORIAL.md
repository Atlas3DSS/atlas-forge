# Omni-Brush tutorial

Omni-Brush is the part of Atlas Forge, a fork of Blender 5.2.5 LTS (not an official Blender Foundation release), that turns a typed sentence into one mesh operation: a sculpt dab, a repair, a hollowing, a cut, or a welded part. Each operation is checked afterwards, written to the Verified Ledger, and undone automatically if the mesh is no longer closed.

Every step on this page works offline. No step needs the local model server.

Citations are `file:line` in `scripts/startup/atlas_omni/`.

## What you need to know first

Three facts decide whether a brush command does anything. All three come from the code.

1. **Sizes are in millimetres and Blender's scene is in metres.** A brush radius of 6 mm is 0.006 scene units (`omni_brush.py:547`). Blender's default cube is 2 m wide. Omni-Brush is built for models a few centimetres across.
2. **A typed command acts at the object's origin.** You cannot point at a place on the model from the input bar. A typed sculpt, heal or stamp command is applied at the origin of the active object (`__init__.py:1021-1045`). If no vertex lies within the brush radius of the origin, nothing moves.
3. **Strokes along a path, alpha stamps and candidate forking are Python calls.** No typed command reaches them in this build. Part 2 shows them.

## The brushes

`/brush`, `/hollow`, `/cut`, `/heal`, `/inspect`, `/stamp`, `/diag` and `/alpha` at the start of a line send the whole line to the brush compiler (`__init__.py:283-285`). The compiler picks the operation from words in the line (`omni_brush.py:84-318`). The forms below were each passed through the compiler and the operator.

### Sculpt kinds

All sculpt kinds run in one function, `apply_wall_guarded_sculpt_stroke` (`omni_brush.py:508-905`). A typed command makes one dab at the origin, 4 mm deep times the strength.

| Kind | Typed form that works | What it does | Lines |
|---|---|---|---|
| clay | `/brush clay` | Builds material up along the local surface plane | `omni_brush.py:738-745` |
| crease | `/brush crease` | Carves a groove and pulls the surface toward it | `omni_brush.py:749-755` |
| pinch | `/brush pinch` | Pulls the surface sideways toward the dab and lifts a ridge | `omni_brush.py:756-761` |
| inflate | `/brush inflate` | Moves each vertex outward along its own normal | `omni_brush.py:746-748` |
| flatten | `/brush flatten` | Moves vertices toward a local plane | `omni_brush.py:762-771` |
| scrape | `/brush scrape` | Like flatten, but lowers high points only | `omni_brush.py:762-771` |
| smooth | `/brush smooth` | Relaxes the surface in several passes | `omni_brush.py:610-646` |
| grab | `/brush grab` | Drags vertices; with one dab it drags along the surface normal | `omni_brush.py:648-673` |
| mask and thicken | `/brush mask and thicken` | Marks vertices near the dab and moves only those outward | `omni_brush.py:675-699` |
| generic | `/brush carve`, or any `/brush` text with no recognised word | Carves inward along the normal | `omni_brush.py:772-775` |

That is nine named kinds and one generic kind. Options you can add to the line (`omni_brush.py:89-124`):

- `radius 8mm` sets the radius. The default is 6 mm.
- `strength 80%`, or the words `gentle` (0.25) or `strong` (0.85). The default is 0.55.
- `keep walls >= 1.5mm` sets the wall floor. The default is 1.2 mm.
- `x-symmetry` or `mirrored` mirrors a stroke across X. A dab at the origin lies on the mirror plane, so it has no effect on typed commands.

Write each number before its word: `2mm wall 3mm drain`. In the other order the compiler can attach a number to the wrong word; `/hollow wall 2.5mm drain 4mm` is read as a 2.5 mm drain.

### Surgery kinds

| Kind | Typed form that works | What it does | Lines |
|---|---|---|---|
| hollow and drain | `/hollow`, `/hollow 2mm wall 3mm drain` | Subtracts a shrunken copy of the mesh, then cuts one drain hole at the bottom centre | `omni_brush.py:912-1038` |
| keyed cut and peg | `/cut`, `/cut at z=22mm with 6mm peg and 0.22mm clearance` | Makes two new objects, a lower half with a peg and an upper half with a socket. The original object stays. | `omni_brush.py:1041-1216` |
| scar heal | `/heal`, `/heal radius 5mm` | Smooths the surface within the radius of the origin | `omni_brush.py:1219-1328` |
| inspector repair | `/inspect` | Deletes detached parts except the largest, merges doubles, fills holes | `omni_brush.py:1331-1411` |
| stamp and weld | `/stamp`, `/stamp boss rivet`, `/stamp spike stud`, `/stamp lug bracket` | Unions a small part (rivet, spike or bracket) at the origin, pointing up | `omni_brush.py:1414-1497` |
| masked TRELLIS weld | none | Python only. Needs a TRELLIS worker. | `omni_brush.py:1500-1636` |

`/cut`, `/inspect` and `/diag` typed alone are recognised by name (`omni_brush.py:192`, `omni_brush.py:227`, `omni_brush.py:267`). With no numbers, a cut is made at half height with a 6 mm peg and 0.22 mm clearance.

### Diagnostics and alpha

| Kind | Typed form | What it does | Lines |
|---|---|---|---|
| diagnostics | `/diag` | Changes nothing. Stores overhangs, thin walls, trapped pockets and centre-of-mass stability on the object as `atlas_diagnostics_json`. | `omni_brush.py:1686-1804`, `__init__.py:993-1002` |
| alpha stamp | none | Python only: presses a 16-bit height image into the surface at one place | `omni_brush.py:1943-2099` |
| alpha rake | none | Python only: repeats a tiling height image along a path | `omni_brush.py:2102-2290` |

A line that starts with `/alpha` does not make or apply an alpha. The operator has no alpha branch, so the line runs a generic carve and the checkpoint is labelled `omni-brush sculpt_alpha` (`__init__.py:1039-1045`). The same is true of a `/brush` line containing `trellis`.

### Keep and discard

`/keep` sets the object's `atlas_proposal_state` property to `accepted` (`__init__.py:1055-1067`). `/discard` calls Blender's undo once (`__init__.py:1070-1083`). What that undo restores after a brush command was not confirmed. See [Going back](#going-back).

## What the checks are

**The wall guard.** For every vertex a sculpt kind moves inward, the code casts a ray from the vertex through the model to the opposite wall and measures that distance. The vertex may move inward by that distance minus the floor and no further (`omni_brush.py:581-598`). After the stroke the whole mesh is audited. If its thinnest sampled wall is under the floor, the inward part of the stroke is scaled back in steps of 0.72, and removed completely on the tenth step (`omni_brush.py:801-821`). So the guard clamps a stroke. It does not refuse it and it does not warn. The floor is in millimetres, 1.2 by default, and never lower than 0.2 (`omni_brush.py:549`). The floor is whatever the line says: `keep walls >= 0.5mm` lowers it.

The guard applies to inward movement in the sculpt kinds and in the alpha stamp and rake. Clay, inflate and mask-and-thicken skip the scale-back step because they move outward. Hollow uses its own wall value. Stamp, cut, heal and inspector have no wall guard.

**Manifold and watertight.** Every operation ends with an audit of the triangulated mesh (`geometry_audit.py:90-258`). Manifold means no edge has zero or more than two faces, no vertex is non-manifold, and there are at least four faces. Watertight means manifold with no open edge (`geometry_audit.py:121-127`). If the result is not both, the mesh is put back as it was and the result is reported as rolled back (`omni_brush.py:388-413`, `omni_brush.py:879-892`).

**Booleans.** Hollow, cut and stamp use Blender's Boolean modifier with the `MANIFOLD` solver, or `EXACT` where that solver is not available (`omni_brush.py:370-385`).

**The ledger.** Each operation appends one checkpoint (`omni_brush.py:405-412`). It holds a label, the state `verified` or `failed`, the audits before and after, the operation's measurements, and a SHA-256 of the result's geometry: the vertex positions rounded to 0.01 mm and the triangles (`geometry_audit.py:248-254`). Each checkpoint also stores a SHA-256 chained to the one before (`verified_ledger.py:162-253`). A checkpoint does not hold a copy of the mesh.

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
   thin.location.x = 0.06
   block.location.x = -0.06
   bpy.ops.object.select_all(action="DESELECT")
   plate.select_set(True)
   bpy.context.view_layer.objects.active = plate
   ```
   Result: three small objects. `Plate` is selected and active. The scene has no camera, so Creative Mode keeps your view.
3. Save the file with Blender's File menu. The ledger is kept in `.atlas_ledger` next to it.
4. Go to the **Layout** workspace, put the pointer over the 3D viewport and choose **View > Frame Selected**. The pieces are a few centimetres across.
5. Press `Ctrl+F10` for Creative Mode.

To make another object the active one, switch to Power User Mode, click it, and switch back.

### Step 1: a first stroke

With `Plate` active, press `Space`, type `/brush crease` and press `Enter`.

Result: a round dent with a pinched centre appears at the middle of the top face, where the origin is. In the check run 44 vertices moved, by 1.26 mm at most, and the thinnest wall went from 6.0 mm to 4.75 mm. Press `L`: the strip shows a filled square and `omni-brush crease (wall>=1.2mm)` (`omni_brush.py:872-878`).

Try the same line on Blender's 2 m default cube and nothing moves, because no vertex is within 6 mm of its origin. A checkpoint is still written.

### Step 2: the wall guard

Make `ThinPlate` active. It is 2.5 mm thick. Type `/brush carve`.

The line asks for a carve 4 mm x 0.55 = 2.2 mm deep. That would leave 0.3 mm. Result: the carve stops at 1.3 mm deep and the wall under it is 1.2 mm. In the check run 12 vertices were clamped and the audited thinnest wall was exactly 1.2 mm.

Now change the floor in the line. On a fresh thin plate, `/brush carve keep walls >= 2.0mm` leaves 2.0 mm (the carve is 0.5 mm deep), and `/brush carve keep walls >= 0.5mm` leaves 0.51 mm. The guard holds whatever floor the line gives it.

### Step 3: one surgery command

Make `Block` active. Type `/hollow 2mm wall 3mm drain`.

Result: the cube becomes a shell with a hole in the bottom centre. In the check run the volume went from 13.82 cm3 to 5.81 cm3 (58 % less), the thinnest wall was 2.0 mm, and no trapped pocket was found. The strip shows `hollow 2.0mm + 1 drain (3.0mm)`.

The hollow shape is the mesh scaled toward the centre of its bounding box (`omni_brush.py:945-953`). On a box this gives an even wall. On an irregular shape the wall is not even.

Other surgery commands on the test pieces:

| Active object | Type | Result in the check run |
|---|---|---|
| `Block` (a fresh one) | `/cut` | Two new objects, `Block_Lower` and `Block_Upper`, cut at half height. Peg 6.00 mm, socket 6.44 mm. `Block` itself is unchanged. |
| `Plate` | `/stamp spike stud radius 3mm` | A spike is welded onto the top face at the origin. |
| `Plate` | `/heal` | The surface within 6 mm of the origin is smoothed. On a plate roughened by 0.3 mm the roughness measure fell by 82 %. |
| `Block` | `/inspect` | Nothing to repair on a clean cube. On a cube with one face deleted and a detached part, it removed 1 part and closed 4 open edges. |
| `Plate` | `/diag` | No change. The result is stored on the object. |

`/stamp` on `Block` shows the origin rule: the part is welded at the cube's centre, inside the solid, and nothing changes on the outside.

### Step 4: find the checkpoints

Press `L`. The strip lists the last 8 checkpoints with their labels. A filled square is a verified checkpoint. An outline square is one whose mesh failed the manifold check and was put back.

The full record is in the folder `.atlas_ledger` next to the file. `snapshots/<checkpoint id>/geometry_audit.json` holds the audits before and after and the operation's measurements. [Tutorial 3](TUTORIAL_03_offline_commands_and_ledger.md), step 7, checks the hash chain.

## Part 2: Python calls

Run these in the Text Editor of the Scripting workspace, in Power User Mode, with `Plate` active. They work offline.

### A stroke along a path

```python
import bpy
from pathlib import Path
from atlas_omni import omni_brush as ob
from atlas_omni.verified_ledger import AtlasVerifiedLedger

plate = bpy.context.active_object
top = plate.location.z
ledger_dir = Path(bpy.data.filepath).parent / ".atlas_ledger"

program = ob.compile_omni_brush_prompt("crease radius 5mm strong")
stroke = [(-0.010, 0.0, top), (0.0, 0.0, top), (0.010, 0.0, top)]   # world positions in metres
with AtlasVerifiedLedger(ledger_dir) as ledger:
    result = ob.apply_wall_guarded_sculpt_stroke(
        plate, stroke_points_world=stroke, program=program, inward=True, depth_mm=3.0, ledger=ledger)
print(result.ok, result.reason, result.metrics["affected_verts"], result.metrics["min_remaining_wall_mm"])
```

Result: a 20 mm groove across the plate. The check run printed `True verified 104 4.4074`.

### An alpha stamp

```python
alpha, source = ob.synthesize_or_convert_sculpt_alpha(
    prompt="dragon scale", alpha_library_dir=Path(bpy.app.tempdir) / "alpha_library",
    mode="stamp", client=None, prefer_neural_ipc=False)
with AtlasVerifiedLedger(ledger_dir) as ledger:
    result = ob.apply_sculpt_alpha_stamp(
        plate, alpha=alpha, center_world=(0.0, 0.0, top), radius_mm=8.0, amplitude_mm=1.5, ledger=ledger)
print(source["pipeline"], result.ok, result.metrics["affected_verts"])
```

Result: a raised pattern 16 mm across. The check run printed `cpu_procedural_heightfield True 80`. The height image is a 128 x 128, 16-bit greyscale PNG. With `client=None` the pattern comes from a built-in procedural generator, chosen by words in the prompt (`omni_brush.py:1851-1859`). With a model server client the image is requested from the server first (`omni_brush.py:1834-1849`); that path was not exercised. A photo can be used in place of a prompt through `photo_path`.

### Forking: three candidates for an unclear request

The code calls this uncertainty-gated forking. The score behind it is a keyword-and-pattern heuristic computed offline from the text. It is not a model's uncertainty, and no model server is involved.

```python
proposal = ob.compile_omni_brush_candidates("make it look melted and gothic")
print(proposal.forked, proposal.assessment.confidence)
for candidate in proposal.candidates:
    print(candidate.slot, candidate.label)
```

Result in the check run:

```
True 0.2124
A A: Sculpt Combo (Inflate Bulge + Drip Drag)
B B: 16-bit Alpha (Zero-Border Stamp)
C C: Kitbash Weld (Manifold Spike/Barnacle Cluster)
```

How the score is computed (`omni_brush.py:2439-2499`): it starts at 0.56, adds 0.30 for a tool word such as `hollow` or `crease`, up to 0.12 for numbers with units and 0.05 for a parameter word such as `radius`, then is multiplied by 0.77 for each mood word such as `melted` or `gothic`, by 0.76 for each `but` or `while`, by 0.82 when three or more words name no tool, and by 0.78 for a vague phrase such as `make it`, and is finally limited to the range 0.10 to 0.99. At 0.85 or above there is one direct candidate. Below 0.85 the request forks. `crease radius 5mm` scores 0.99 and gives one candidate.

A fork always has three candidates (`omni_brush.py:2502-2665`): A is two sculpt strokes, B is an alpha stamp or rake, C is a group of welded parts. Which strokes, which alpha mode and which parts are chosen by more word lists.

Apply a choice:

```python
stroke = [(-0.008, 0.0, top), (0.0, 0.0, top), (0.008, 0.0, top)]
with AtlasVerifiedLedger(ledger_dir) as ledger:
    outcome = ob.apply_fork_selection(
        plate, proposal, action="pick_A", stroke_points_world=stroke,
        alpha_library_dir=Path(bpy.app.tempdir) / "alpha_library", ledger=ledger)
print(outcome["ok"])
```

The actions (`omni_brush.py:2830-2902`):

| `action` | What it does |
|---|---|
| `pick_A`, `pick_B`, `pick_C` | Applies that candidate. If the result is not manifold and watertight, the mesh is put back. |
| `blend_AB` | Applies candidate A and then candidate B to the same mesh, one after the other. It is not a mix of the two shapes. |
| `discard` | Applies candidate A, puts the mesh back, and checks that the geometry hash equals the one from before. Writes a checkpoint for the discard. |

In the check run all five actions returned `ok` on a fresh plate each, and `discard` returned `restored_exact: True`.

## Going back

- **Automatic.** When an operation leaves the mesh open or non-manifold, the mesh is restored from a copy taken before the operation and a `failed` checkpoint is written. The copy holds vertex positions and faces only (`omni_brush.py:343-367`), so UV maps and other mesh data are not restored with it.
- **Fork discard.** As in the table above.
- **By hand.** No command restores the mesh from an earlier checkpoint. The ledger's `undo()` moves its head marker and leaves the mesh as it is (`verified_ledger.py:263-276`). Save the file before a brush command and use Blender's **File > Revert** to go back. `/discard` calls Blender's undo; the brush operator does not register an undo step of its own, and what the undo restores was not confirmed.

## The proof

The repository contains a test that runs every brush kind on a generated model inside Atlas Forge, renders before and after pictures, and writes one report.

### Reproduce it

```sh
CUDA_VISIBLE_DEVICES="" atlas-forge -b --factory-startup --python-exit-code 1 \
  --python tests/test_omni_brush_full_matrix_live.py -- --out-dir ./omni_brush_matrix_out
python3 tools/compose_omni_brush_contact_sheets.py --out-dir ./omni_brush_matrix_out
```

The first command needs `python3` on the path, because it starts the TRELLIS worker in its dry-run mode. It ends with a line starting `ATLAS_OMNI_BRUSH_FULL_MATRIX_PASS`, or stops at the first failed assertion. The second command needs the Pillow package and the DejaVu fonts. Everything is written under `--out-dir`.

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
| 16 prompt alpha stamp, 17 alpha rake, 18 photo alpha | Accepted. The stamp image's border and the rake image's seam have zero error. For the photo, a lighting gradient is reduced by at least 70 %. The prompt alpha comes from a stand-in server inside the test that returns the procedural pattern; no model is used. |
| Forking | Two plain prompts give one candidate. Five unusual prompts each score under 0.85 and give three candidates; every candidate and `blend_AB` leave the mesh manifold and watertight; `discard` restores the exact geometry hash on the first prompt. |
| Ledger | The hash chain verifies. |

The test counts flatten and scrape as one entry and X symmetry as its own entry. That is how nine sculpt entries, six surgery entries and three alpha entries make 18.

### Results

`docs/evidence/omni_brush_full_matrix_report.json` holds one recorded run. This page did not re-run it.

| Field | Value |
|---|---|
| `binary_version_line` | `Atlas Forge 5.2.5 LTS (hash 5f2fd03c4701 built 2026-11-29 18:58:24)` |
| `blender_version` | `5.2.5 LTS` |
| `release_tarball_name` | `atlas-forge-5.2.5-linux-x64.tar.gz` |
| `release_tarball_sha256` | `70d7ecaf236fc8faa2fd7b2693a9cf62106ce51d85f2a84f739664030078f16d` |
| `renderer` | `CYCLES (CPU Embree, 0 GPUs)` |
| `captured_at_utc` | `2026-11-29T18:59:58Z` |
| `gpu_used` | 0 |
| `brush_matrix_count` | 18 |
| `all_brushes_manifold` | `true` |
| `uncertainty_forking.weird_prompt_count` | 5 |
| `verified_ledger.ok` | `true` |
| `verified_ledger.checkpoint_count` | 88 |

The version line, bundle name, bundle hash and renderer are text passed on the test's command line. The test does not measure them. `blender_version` is read from the program.

All 18 entries are recorded manifold and watertight, each with mesh statistics before and after, a checkpoint id and the checkpoint's chain hash. No entry was refused or rolled back. In the 18 entries themselves no vertex was clamped; clamping occurred only in the thin-plate probes. The smallest wall recorded anywhere in the report is 0.88 mm, in entry 17, against a floor of 1.2 mm.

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
| 10 hollow and drain | Volume 40.00 to 10.92 cm3 (72.7 % less), 0 trapped pockets. Requested wall 2.0 mm; audited thinnest wall afterwards 1.78 mm. |
| 11 keyed cut and peg | Cut at z = 22 mm. Peg 6.00 mm, socket 6.44 mm, clearance 0.22 mm. |
| 12 scar heal | 468 vertices, roughness measure down 68.4 % |
| 13 inspector repair | 2 detached parts removed, 8 open edges closed |
| 14 stamp and weld | Spike, rivet and bracket welded into one shell, +0.29 cm3 |
| 15 masked TRELLIS weld | One part welded, +0.99 cm3. Dry-run worker. |
| 16 prompt alpha stamp | 876 vertices, largest move 2.16 mm, border error 0.0, thinnest wall afterwards 6.0 mm |
| 17 alpha rake | 1,114 vertices along a 40.5 mm path, seam difference 0.0. Audited thinnest wall afterwards 0.88 mm, with a floor of 1.2 mm. |
| 18 photo alpha | 876 vertices, lighting gradient down 76.0 %, border error 0.0 |

Forking, as recorded:

| Prompt | Score | Candidates A, B, C: audited thinnest wall (mm) | A then B | Discard |
|---|---|---|---|---|
| `melted gothic wax dripping off rusty iron` | 0.10 | 6.0, 6.0, 1.81 | ok | exact hash restored |
| `make it chunky cyber-organic for 28mm` | 0.142 | 6.0, 1.45, 2.64 | ok | not run |
| `beat up the cape dramatically` | 0.2124 | 6.0, 1.22, 1.67 | ok | not run |
| `squish like old clay but keep armor crispy` | 0.3875 | 6.0, 6.0, 5.70 | ok | not run |
| `corrupted eldritch barnacles creeping over ancient bronze` | 0.10 | 6.0, 6.0, 1.80 | ok | not run |

All fifteen candidates and all five A-then-B results are recorded manifold and watertight. The two plain prompts, `hollow 2mm with 3mm drain holes` and `smooth brush radius 6mm, keep walls >= 1.2mm`, each scored 0.99 and gave one candidate.

How to read these numbers:

- **The thin-plate probe exercised the guard for three kinds.** Crease, flatten with scrape, and grab had vertices clamped and ended at or above 1.2 mm. For the other six entries no vertex was clamped and the plate stayed 2.5 mm, because those strokes did not move the plate's surface inward. For them the probe shows that the stroke did no harm, and it does not show the guard acting.
- **The alpha rake entry ended with a thinnest wall of 0.88 mm, under the 1.2 mm floor, and was accepted.** No vertex was clamped in that entry. The guard limits how far a vertex is carved toward the opposite wall (`omni_brush.py:2201-2208`); it does not limit the thickness of relief raised above the surface, and an operation is accepted when the mesh is manifold and watertight (`omni_brush.py:388-413`). The test does not assert a wall value for the alpha entries.
- **The hollow entry asked for 2.0 mm and measured 1.78 mm.** See the note on hollowing in Part 1.
- **Entry 15 did not use a TRELLIS model and entry 16 did not use an image model.** See the table under [What it checks](#what-it-checks).
- **`max_border_displacement_mm` is 0.0 by construction.** The code sets it to zero and never updates it (`omni_brush.py:1984`, `omni_brush.py:2061`). The border check that carries information is `border_max_error`, measured on the image.

![Contact sheet: 18 panels in six rows, each with a rendering before and after one brush operation and a line of measured values](screenshots/omni_brush_full_matrix_contact_sheet.png)

*The contact sheet made by `tools/compose_omni_brush_contact_sheets.py` from the same run. Each panel shows a clay-coloured test shape before and after one operation. Panels 10 and 11 show cut-open views. In the nine sculpt panels the value after `Wall>=` is the thin-plate probe result, not the wall of the shape in the picture. In panel 10, `Wall 2.0mm` is the requested wall.*

![Swatch sheet: five rows, one per prompt, each with a plain patch, candidates A, B and C, and A followed by B](screenshots/weird_prompts_multicandidate_swatches.png)

*The forking swatches from the same run. Each row is one prompt applied to a curved 44 mm patch: the patch before, candidate A (two sculpt strokes), candidate B (alpha relief), candidate C (welded parts), and A followed by B.*

## What it does not do

- It does not take a stroke from the pointer, a pen or a sketch. A typed command acts at the object's origin.
- It does not work at Blender's default scale. Radius and depth are millimetres in a metre scene.
- It does not use a model to understand the line. The compiler and the fork score are word lists.
- It does not make or apply an alpha from a typed line, and it does not call TRELLIS from a typed line. Those lines run a generic carve.
- It does not show candidates on screen and has no keys or buttons for pick, blend or discard. Forking is a Python call.
- It does not restore the mesh from a ledger checkpoint.
- It does not keep UV maps or other mesh data when it puts a mesh back after a failed check.
- It does not guarantee a 1.2 mm wall. 1.2 mm is the default floor, the line can set a lower one, stamp, cut, heal and inspector have no wall guard, and relief raised by an alpha can be thinner than the floor (0.88 mm in the recorded run).
- It does not tell you when nothing happened. A command that moves no vertex still writes a verified checkpoint and shows a receipt.
- It does not withdraw a checkpoint when hollow or inspector repair rolls back for its own reasons: the checkpoint is written before that check (`omni_brush.py:1004-1013`, `omni_brush.py:1378-1386`).
- It does not give an even wall when hollowing an irregular shape.

## How these steps were checked

The compiler forms in the tables were run through `compile_omni_brush_prompt` with Python 3.12. The typed commands of Part 1 were passed to the command function, and the Python calls of Part 2 were run, in stock Blender 4.0.2 in background mode with this repository's modules on the path; the numbers quoted come from that run. That Blender version has no `MANIFOLD` boolean solver, so hollow, cut and stamp used the `EXACT` fallback there. Nothing on this page was typed into the input bar of a window, and nothing was run in the Atlas Forge program for this page. Step 0, items 3 to 5, and the appearance of each result on screen were not exercised.

The proof test was not run in Atlas Forge for this page; the Results section reports the recorded run. In stock Blender 4.0.2 the test stops at its first render, because that build has no denoiser. In a copy with denoising switched off, entries 01 to 09 passed their assertions there and entry 10 failed its manifold assertion with the fallback solver.
