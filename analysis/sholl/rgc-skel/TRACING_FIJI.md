# Ground-truth tracing in Fiji / SNT: instructions for an agent

You are helping a person hand-trace retinal ganglion cell (RGC) dendrites in 3D with SNT in Fiji. The traces are
**ground truth** for scoring and tuning the automatic pipeline (`rgcskel`), so they must reflect what the person
sees, not what an algorithm proposes. Your job is to set up and speed up the tracing (open files, check
calibration, set contrast, navigate to somata, start SNT, name and save files, check outputs). The person decides
every path. Never save an auto-trace as ground truth unless the person reviewed and accepted it path by path.

## Hard rules
- Trace in **3D** on the box TIFF as given. Never on a max projection, never rescaled, cropped, binned or converted
  to 8-bit. The person may change display contrast; you must not change the pixel data.
- Paths are in **µm** (SNT uses the TIFF calibration). Coordinates must stay relative to the box TIFF's own
  corner, so they line up with pipeline output for the same box.
- Outputs go to `data/labels/` inside `analysis/sholl/rgc-skel/`. Never commit anything under `data/`: this is a
  public repo. Don't put animal IDs or the original `.ims` file name in any file you create outside `data/`.
- Don't overwrite an existing `.swc` or `.traces` file. Save to a new name (`..._v2`) and tell the person.

## Images to trace (in this order)
| # | File | Cells | Why |
|---|---|---|---|
| 1 | `data/crops/crop01.tif` | somata **1 and 3** first, then 2 and 4 | 1 and 3 have overlapping arbors: the hard ownership case |
| 2 | `data/fields/f01/labelling/f01_s<N>.tif` (isolated cell, chosen from `data/fields/f01/overview.png`) | its own soma | easy case: tracing quality alone |
| 3 | another `f01_s<N>.tif` (a dim cell) | its own soma | faint dendrites |
| 4 | a box from a **second animal** | its own soma | held out for testing only; never used for tuning |

Boxes 2–4 are cut with `.venv/bin/rgcskel cut data/fields/f01 -c configs/field_rfp.yaml --soma N`. Each box
comes with `<name>_somas.tif` (detected soma labels, same shape) and `<name>.json` (where the box sits in the field).

crop01 (245 × 800 × 800 voxels, ZYX; voxel 0.3015 × 0.3015 × 0.1395 µm, x × y × z; background is flat at 100):

| soma | z | y | x (voxels, 0-based) | x, y, z (µm) | note |
|---|---|---|---|---|---|
| 1 | 73 | 372 | 507 | 152.75, 112.08, 10.15 | brightest; strong glow and ringing copies ~8 µm above/below |
| 2 | 78 | 233 | 563 | 169.81, 70.30, 10.81 | dim |
| 3 | 84 | 477 | 369 | 111.26, 143.77, 11.65 | bright; arbor overlaps soma 1 |
| 4 | 78 | 614 | 749 | 225.95, 185.11, 10.89 | dim, near the right edge |

The same table is in `data/crops/crop01_somas.csv`. In Fiji, slice number = z + 1.
crop01 is the field box y 1848–2648, x 464–1264, z 11–255 of `data/fields/f01`. Its somata 1, 3, 2, 4 are field
somata **9, 10, 11, 12** (`data/fields/f01/somas.csv`). Name crop01 traces by the crop01 numbers above.

## Setup steps
1. Open the TIFF with *File › Open* (ImageJ TIFF, not Bio-Formats). Don't open the `.ims` file itself.
2. Check *Image › Properties*: unit µm, pixel width/height 0.3015, voxel depth 0.1395 (for crop01). If it says
   pixels or 1.0, stop and tell the person; the traces would be in the wrong units.
3. Display contrast: about 100 (background) to 180–250 works. Set it with *Image › Adjust › Brightness/Contrast*
   and don't press *Apply*: that changes the data.
4. Optional: open `<name>_somas.tif` as a second image to show where the detected somata are.
5. Start SNT: *Plugins › Neuroanatomy › SNT*, on the image, in 3D (not "use 2D only").
6. Move to the soma being traced (table above). Show it in the XY view, plus the XZ/ZY views if the person wants them.

## Tracing rules (tell the person; check them before saving)
- **One cell at a time.** Start the first path at the soma centre and mark that path as the primary path/soma
  (SNT: tag "soma"). The SWC root must be the soma, because Sholl and E-Cut both root there.
- **Trace the whole cell**, out to the last tip that can be followed in 3D. Step through z: dendrites dive between
  planes.
- **Bridge bead gaps.** These dendrites are deconvolved into strings of beads. Dim gaps between beads of one
  dendrite are part of the dendrite.
- **Crossings:** where this cell's dendrite crosses or touches another cell's, follow this cell's branch by
  continuity of direction and calibre. Note any crossing the person was unsure about (SNT path tag "uncertain").
- **Faint endings:** stop where the dendrite is lost; don't guess. Tag such tips "uncertain".
- **Not dendrite** (don't trace): the bright halo around a soma, and the dimmer copies of a bright soma ~8 µm above
  and below it (deconvolution ringing). The axon (thick, unbranched, heading toward the optic nerve head) is not
  part of the dendrite tree; save it as a separate file if the person wants to (see naming).
- Use A* auto-tracing between the person's clicks. Accept a segment only if it follows the signal; redo it if it
  jumps across background.

## Saving
For each cell, export the tree as SWC (SNT: *File › Save Tracings › SWC*) in µm, one file per cell:

```
data/labels/<box name>_soma<N>.swc          e.g. data/labels/crop01_soma1.swc
data/labels/<box name>_soma<N>.traces       SNT's own format (keeps tags), same name
data/labels/<box name>_soma<N>_axon.swc     optional, axon only
data/labels/<box name>_notes.md             who traced it, date, minutes, uncertain spots in words
```

After saving, check:
- The first node is the soma, and its x, y, z (µm) is within ~3 µm of the soma centre in the table. If it's far
  off, the calibration or the root is wrong.
- All coordinates are within the box: 0 ≤ x, y ≤ box size × 0.3015 µm (241 µm for crop01); 0 ≤ z ≤ depth (34 µm).
- Path count, total length and number of tips look plausible (a complete RGC here is several hundred µm to a few mm).

## After tracing (not your job; for context)
- Score: `evaluate(result_dir, {1: "data/labels/crop01_soma1.swc", 3: ...})` from `tests/evaluate.py` compares the
  pipeline's `cells/soma_<N>.swc` for the same box against these SWCs (recall, purity, Sholl error). The dict
  keys are soma labels, so file names must carry the right soma number.
- "Not dendrite" scribbles (glow, ringing, haze, axon) are painted in napari, not Fiji:
  `~/miniforge3/envs/rgcskel/bin/python scripts/label_napari.py <box>.tif` (classes in that script's docstring),
  saved as `<box>_scribbles.tif` next to the box.
- Budget: 1–2 h per complete cell. Do crop01 somata 1 and 3 first; they unblock E-Cut tuning.
