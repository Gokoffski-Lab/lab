"""Quality-control figure: XY max projection with each cell's skeleton in its own colour."""
from __future__ import annotations

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.collections import LineCollection


def qc_figure(path, image: np.ndarray, voxel_zyx, cells: dict, sholl_tables: dict, flags: dict):
    """`cells`: {label: navis neuron}; `sholl_tables`: {label: DataFrame}."""
    mip = image.max(axis=0).astype(float)
    lo, hi = np.percentile(mip, (1, 99.7))
    mip = np.clip((mip - lo) / max(hi - lo, 1e-9), 0, 1)
    _, vy, vx = voxel_zyx
    extent = (0, mip.shape[1] * vx, mip.shape[0] * vy, 0)

    fig, (ax, ax2) = plt.subplots(1, 2, figsize=(13, 6), gridspec_kw={"width_ratios": [1.3, 1]})
    ax.imshow(mip, cmap="gray", extent=extent)
    cmap = plt.get_cmap("tab10")
    for k, (lab, n) in enumerate(sorted(cells.items())):
        col = cmap(k % 10)
        nodes = n.nodes.set_index("node_id")
        ch = n.nodes[n.nodes.parent_id >= 0]
        par = nodes.loc[ch.parent_id.to_numpy()]
        segs = np.stack([ch[["x", "y"]].to_numpy(float), par[["x", "y"]].to_numpy(float)], axis=1)
        ax.add_collection(LineCollection(segs, colors=[col], linewidths=0.8))
        r = nodes.loc[n.root[0]]
        ax.text(r.x, r.y, str(lab), color="white", fontsize=9, ha="center", va="center",
                bbox=dict(boxstyle="round,pad=0.2", fc=col, ec="none"))
        t = sholl_tables.get(lab)
        if t is not None:
            ax2.plot(t["radius_um"], t["intersections"], color=col, label=f"soma {lab}")
    ax.set_xlabel("x (um)")
    ax.set_ylabel("y (um)")
    ax.set_title("Skeletons by assigned soma (XY max projection)")
    last = [t.loc[t["intersections"] > 0, "radius_um"].max() for t in sholl_tables.values() if len(t)]
    last = [v for v in last if v == v]
    if last:
        ax2.set_xlim(0, max(last) * 1.15)
    ax2.set_xlabel("distance from soma (um)")
    ax2.set_ylabel("Sholl intersections")
    ax2.set_title("Sholl profiles")
    if cells:
        ax2.legend(frameon=False, fontsize=8)
    if flags:
        txt = "\n".join(f"soma {k}: {v}" for k, v in sorted(flags.items()))
        ax2.text(0.98, 0.98, txt, transform=ax2.transAxes, ha="right", va="top", fontsize=7, color="firebrick")
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)
