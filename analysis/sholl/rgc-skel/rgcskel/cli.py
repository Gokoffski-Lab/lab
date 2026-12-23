"""Command line: `rgcskel run <image or folder> -c config.yaml -o results/`."""
from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path

import pandas as pd

from .config import load_config
from .pipeline import run_field

IMAGE_EXT = {".tif", ".tiff", ".ims"}


def _images(target: Path, cfg: dict) -> list[Path]:
    if target.is_file():
        return [target]
    skip = (cfg["input"]["soma_labels_suffix"], cfg["input"]["probability_suffix"])
    return sorted(p for p in target.iterdir()
                  if p.suffix.lower() in IMAGE_EXT and not any(p.stem.endswith(s) for s in skip))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rgcskel", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="process one image or every image in a folder")
    r.add_argument("target", type=Path)
    r.add_argument("-c", "--config", type=Path, default=None)
    r.add_argument("-o", "--out", type=Path, default=Path("results"))
    r.add_argument("--somas", type=Path, default=None, help="Cellpose label TIFF (single image only)")
    r.add_argument("--prob", type=Path, default=None, help="probability map TIFF (single image only)")
    r.add_argument("--select", type=str, default=None, help="comma-separated soma labels to measure")
    r.add_argument("--index", type=int, default=None, help="process only the N-th image (SLURM arrays)")
    r.add_argument("-j", "--parallel", type=int, default=1)
    _field_parsers(sub)
    args = ap.parse_args(argv)

    cfg = load_config(getattr(args, "config", None))
    if args.cmd != "run":
        return _field_main(args, cfg)
    if args.select:
        cfg["somata"]["select"] = [int(s) for s in args.select.split(",")]
    images = _images(args.target, cfg)
    if args.index is not None:
        images = [images[args.index]]
    if not images:
        sys.exit(f"no images found in {args.target}")
    args.out.mkdir(parents=True, exist_ok=True)
    failed = []
    for img in images:
        try:
            run_field(img, cfg, args.out, soma_labels_path=args.somas, prob_path=args.prob,
                      parallel=args.parallel)
        except Exception:
            failed.append(img.name)
            traceback.print_exc()
    # merge per-image tables when a whole folder ran in one process
    if args.index is None and len(images) > 1:
        for name in ("morphometry.csv", "sholl.csv"):
            parts = [pd.read_csv(p) for p in args.out.glob(f"*/{name}")]
            if parts:
                pd.concat(parts).to_csv(args.out / f"all_{name}", index=False)
    if failed:
        sys.exit(f"failed: {failed}")


def _field_parsers(sub):
    def add(name, help_, field=True, cfg=True):
        p = sub.add_parser(name, help=help_)
        if field:
            p.add_argument("field", type=Path, help="field folder (holds field.zarr, tasks.csv, results/)")
        if cfg:
            p.add_argument("-c", "--config", type=Path, default=None)
        return p

    p = sub.add_parser("convert", help="copy one channel of an .ims file into <field>/field.zarr")
    p.add_argument("ims", type=Path)
    p.add_argument("field", type=Path)
    p.add_argument("-c", "--config", type=Path, default=None)
    p = add("somata", "detect somata over the whole field (somas.csv, field.zarr/somas)")
    p.add_argument("-j", "--parallel", type=int, default=1, help="tiles in parallel (~6 GB RAM each)")
    add("tasks", "one box per soma -> tasks.csv + overview.png")
    p = add("run-task", "run one task (SLURM array element) from tasks.csv")
    p.add_argument("--task", type=int, default=None, help="default: $SLURM_ARRAY_TASK_ID")
    p.add_argument("-j", "--parallel", type=int, default=1)
    p.add_argument("--force", action="store_true", help="redo a task that already finished")
    p.add_argument("--keep-inputs", action="store_true", help="keep the cut-out TIFFs in results/_inputs")
    add("collect", "merge task results into <field>/summary/", cfg=False)
    p = add("cut", "write a calibrated TIFF box for hand tracing / labelling (<field>/labelling/)")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--soma", type=int, help="box around this soma label (somas.csv)")
    g.add_argument("--box", type=int, nargs=6, metavar=("Z0", "Z1", "Y0", "Y1", "X0", "X1"),
                   help="explicit box in field.zarr voxels")
    p.add_argument("--radius-um", type=float, default=None, help="half-width around --soma")
    p.add_argument("-o", "--out", type=Path, default=None)


def _field_main(args, cfg):
    import os

    from . import field as fld

    if args.cmd == "convert":
        fc = cfg["field"]
        fld.convert(args.ims, args.field, channels=(fc["channel"],), level=fc["level"], z_bin=fc["z_bin"],
                    chunks=fc["chunks"], trim_frac=fc["trim_frac"])
    elif args.cmd == "somata":
        fld.detect_somata(args.field, cfg, parallel=args.parallel)
    elif args.cmd == "tasks":
        fld.make_tasks(args.field, cfg)
    elif args.cmd == "run-task":
        idx = args.task if args.task is not None else int(os.environ["SLURM_ARRAY_TASK_ID"])
        fld.run_task(args.field, idx, cfg, parallel=args.parallel, force=args.force,
                     keep_inputs=args.keep_inputs)
    elif args.cmd == "collect":
        fld.collect(args.field)
    elif args.cmd == "cut":
        fld.cut_box(args.field, cfg, soma=args.soma, box=args.box, radius_um=args.radius_um, out_dir=args.out)


if __name__ == "__main__":
    main()
