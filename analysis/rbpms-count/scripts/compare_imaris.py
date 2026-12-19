"""Compare a micro-SAM run with Spots counted in Imaris (.ims), cell by cell.

    python scripts/compare_imaris.py <run> <folder with .ims files> [--match-um 11]

Imaris Spots are a second automatic method (a fixed diameter and a quality threshold, sometimes edited by
hand), not the truth: agreement supports both, disagreement shows where to look. Spots may cover only
part of a retina, so two questions are asked separately:

- **found**: of the Imaris spots, how many have a micro-SAM cell? Valid however incomplete the Spots are.
- **confirmed**: of micro-SAM's cells, how many have a spot? Only in 500 um squares where Imaris was used
  (at least half as many spots as cells); the other squares are reported as not covered.

An .ims file belongs to the image with the same L/R retina number (e.g. "L7") and pixel size. Files are
only read. Writes `imaris/summary.csv` and, per retina, `imaris/<image>_spots.csv` and `_cells.csv`.
Needs h5py and scipy."""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import numpy as np

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import tiling  # noqa: E402

SQUARE_UM = 500.0
SUMMARY = ["sample", "image", "ims", "spots_object", "spots", "cells", "matched", "found", "covered_mm2",
           "spots_covered", "cells_covered", "confirmed", "cells_per_spot_covered", "median_offset_um"]


def read_spots(path) -> tuple[dict, dict[str, np.ndarray]]:
    """({width, height, um_per_px}, {Spots name: (n, 2) x,y in pixels}) of an Imaris file."""
    import h5py

    def text(obj, key):
        v = obj.attrs.get(key)
        return "" if v is None else b"".join(np.atleast_1d(v)).decode("latin1")
    with h5py.File(path, "r") as h:
        im = h["DataSetInfo/Image"]
        w, hgt = int(text(im, "X")), int(text(im, "Y"))
        x0, x1, y0, y1 = (float(text(im, k)) for k in ("ExtMin0", "ExtMax0", "ExtMin1", "ExtMax1"))
        out = {}
        content = h["Scene8/Content"] if "Scene8/Content" in h else {}
        for key, g in content.items():
            if key.startswith("Points") and "Spot" in g:
                s = g["Spot"][:]
                out[text(g, "Name") or key] = np.c_[(s["PositionX"] - x0) / (x1 - x0) * w,
                                                    (s["PositionY"] - y0) / (y1 - y0) * hgt]
    return dict(width=w, height=hgt, um_per_px=(x1 - x0) / w), out


def match(a: np.ndarray, b: np.ndarray, radius: float) -> np.ndarray:
    """For each point of `a` the index of its partner in `b` (one to one, within `radius`), else -1."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import maximum_bipartite_matching
    from scipy.spatial import cKDTree
    if not len(a) or not len(b):
        return np.full(len(a), -1)
    near = cKDTree(b).query_ball_point(a, radius)
    i = np.repeat(np.arange(len(a)), [len(n) for n in near])
    j = np.array([k for n in near for k in n], int)
    return maximum_bipartite_matching(coo_matrix((np.ones(len(i)), (i, j)), shape=(len(a), len(b))).tocsr(),
                                      perm_type="column")


def read_cells(run: Path, sample: str, image: str) -> list[dict]:
    """The counted cells of one image, from the tiles' cells tables."""
    out = []
    for t in tiling.last_by(tiling.read_csv_rows(run / "counts" / "tiles.csv"), ("sample", "tile")):
        if t["sample"] == sample and t["image"] == image and not t.get("problem"):
            out += [dict(c, tile=t["tile"]) for c in
                    tiling.read_csv_rows(run / "cells" / sample / f"{t['tile']}.csv") if c["status"] == "counted"]
    return out


def compare(cells: np.ndarray, spots: np.ndarray, um: float, match_um: float = 11.0) -> tuple[dict, np.ndarray, np.ndarray]:
    """(numbers, partner of each spot, covered flag of each cell)."""
    partner = match(spots, cells, match_um / um)
    side = SQUARE_UM / um
    n = np.ceil(np.maximum(cells.max(0, initial=1), spots.max(0, initial=1)) / side).astype(int) + 1
    sq = [np.minimum((p // side).astype(int).clip(0), n - 1) for p in (cells, spots)]
    count = [np.bincount(s[:, 1] * n[0] + s[:, 0], minlength=n.prod()) for s in sq]
    covered = (count[1] > 0) & (count[1] >= 0.5 * count[0])
    cell_cov, spot_cov = (covered[s[:, 1] * n[0] + s[:, 0]] for s in sq)
    hit = np.zeros(len(cells), bool)
    hit[partner[partner >= 0]] = True
    m = partner >= 0
    off = np.linalg.norm(cells[partner[m]] - spots[m], axis=1) * um if m.any() else np.array([np.nan])
    nc, ns = int(cell_cov.sum()), int(spot_cov.sum())
    return dict(spots=len(spots), cells=len(cells), matched=int(m.sum()),
                found=round(m.mean(), 3) if len(m) else "", covered_mm2=round(covered.sum() * (SQUARE_UM / 1000) ** 2, 1),
                spots_covered=ns, cells_covered=nc, confirmed=round(hit[cell_cov].mean(), 3) if nc else "",
                cells_per_spot_covered=round(nc / ns, 3) if ns else "",
                median_offset_um=round(float(np.median(off)), 1)), partner, cell_cov


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("run")
    p.add_argument("ims", help="an .ims file or a folder of them")
    p.add_argument("--match-um", type=float, default=11.0, help="a spot and a cell centre this close are one cell")
    a = p.parse_args(argv)
    run, src = Path(a.run), Path(a.ims)
    files = sorted(src.glob("*.ims")) if src.is_dir() else [src]
    images = tiling.read_csv_rows(run / "counts" / "images.csv")
    rows = []
    for f in files:
        info, objects = read_spots(f)
        eye = re.search(r"(?<![A-Za-z0-9])[LR]\d+(?!\d)", f.stem)
        hits = [r for r in images if (tiling._as_int(r["width_px"]), tiling._as_int(r["height_px"]))
                == (info["width"], info["height"]) and (not eye or re.search(rf"(?<![A-Za-z0-9]){eye[0]}(?!\d)", r["image"].replace("_", " ")))]
        if len(hits) != 1:
            print(f"{f.name}: {len(hits)} images of this run have its name and size; skipped")
            continue
        r = hits[0]
        cells = read_cells(run, r["sample"], r["image"])
        xy = np.array([[float(c["x_px"]), float(c["y_px"])] for c in cells]).reshape(-1, 2)
        for name, spots in objects.items():
            if not len(spots) or not len(xy):
                print(f"{r['image']}: {name}: {len(spots)} spots, {len(xy)} cells; nothing to compare")
                continue
            res, partner, cov = compare(xy, spots, info["um_per_px"], a.match_um)
            rows.append(dict(sample=r["sample"], image=r["image"], ims=f.name, spots_object=name, **res))
            stem = f"{r['image']}_{name}".replace(" ", "_").replace("/", "_")
            tiling.write_csv_rows(run / "imaris" / f"{stem}_spots.csv", ["x_px", "y_px", "tile", "cell"], [
                dict(x_px=round(x, 1), y_px=round(y, 1), tile=cells[k]["tile"] if k >= 0 else "",
                     cell=cells[k]["cell"] if k >= 0 else "") for (x, y), k in zip(spots, partner)])
            hit = set(partner.tolist())
            tiling.write_csv_rows(run / "imaris" / f"{stem}_cells.csv", ["tile", "cell", "x_px", "y_px", "has_spot", "covered"], [
                dict(tile=c["tile"], cell=c["cell"], x_px=c["x_px"], y_px=c["y_px"], has_spot=i in hit, covered=bool(cov[i]))
                for i, c in enumerate(cells)])
            print(f"{r['image']} / {name}: {res['spots']} spots, {res['cells']} cells. Found {res['found']:.1%} of the spots; "
                  f"where Imaris was used ({res['covered_mm2']} mm2) {res['confirmed']:.1%} of the cells have a spot "
                  f"and there are {res['cells_per_spot_covered']} cells per spot")
    tiling.write_csv_rows(run / "imaris" / "summary.csv", SUMMARY, rows)


if __name__ == "__main__":
    main()
