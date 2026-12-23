"""Per-cell cleanup and morphometry with navis (units: micrometres)."""
from __future__ import annotations

import io

import navis
import numpy as np
import pandas as pd


def rows_to_swc_text(rows: list[tuple]) -> str:
    buf = io.StringIO()
    buf.write("# id type x y z radius parent  (units: um)\n")
    for i, t, x, y, z, r, p in rows:
        buf.write(f"{int(i)} {int(t)} {x:.4f} {y:.4f} {z:.4f} {r:.4f} {int(p)}\n")
    return buf.getvalue()


def neuron_rows(n: navis.TreeNeuron) -> list[tuple]:
    """navis neuron -> SWC rows renumbered 1..N (root first), root typed as soma."""
    nodes = n.nodes
    # parents before children: walk from the root
    children: dict[int, list[int]] = {}
    for nid, pid in zip(nodes.node_id, nodes.parent_id):
        children.setdefault(int(pid), []).append(int(nid))
    root = int(n.root[0])
    new = {root: 1}
    stack = [root]
    walk = []
    while stack:
        v = stack.pop()
        walk.append(v)
        for c in children.get(v, []):
            new[c] = len(new) + 1
            stack.append(c)
    tab = nodes.set_index("node_id")
    rows = []
    for v in walk:
        r = tab.loc[v]
        p = int(r.parent_id)
        rows.append((new[v], 1 if v == root else 3, float(r.x), float(r.y), float(r.z),
                     float(r.radius) if r.radius == r.radius else 0.0, new[p] if p >= 0 else -1))
    return sorted(rows, key=lambda t: t[0])


def to_neuron(rows: list[tuple], name: str) -> navis.TreeNeuron:
    n = navis.read_swc(rows_to_swc_text(rows), units="um")
    n.name = name
    n.soma = int(rows[0][0])
    return n


def clean(neuron: navis.TreeNeuron, cfg: dict) -> navis.TreeNeuron:
    m = cfg["measure"]
    n = neuron.copy()
    if m["prune_twigs_um"]:
        navis.prune_twigs(n, size=float(m["prune_twigs_um"]), inplace=True)
    soma = neuron.soma if neuron.soma is not None else n.root[0]
    if soma in n.nodes.node_id.values:
        navis.reroot_skeleton(n, soma, inplace=True)
        n.soma = soma
    return n


def sholl(neuron: navis.TreeNeuron, cfg: dict) -> pd.DataFrame:
    m = cfg["measure"]
    radii = np.arange(m["sholl_step_um"], m["sholl_max_um"] + m["sholl_step_um"], m["sholl_step_um"])
    df = navis.sholl_analysis(neuron, radii=radii, center="root", geodesic=bool(m["sholl_geodesic"]))
    df = df.reset_index()
    first = df.columns[0]
    return df.rename(columns={first: "radius_um"})


def morphometry(neuron: navis.TreeNeuron, sholl_df: pd.DataFrame, touches_border: bool) -> dict:
    nodes = neuron.nodes
    root = nodes.set_index("node_id").loc[neuron.root[0], ["x", "y", "z"]].to_numpy(float)
    xyz = nodes[["x", "y", "z"]].to_numpy(float)
    d = np.linalg.norm(xyz - root, axis=1)
    inter = sholl_df["intersections"].to_numpy()
    r = sholl_df["radius_um"].to_numpy()
    try:
        from scipy.spatial import ConvexHull
        hull_area = float(ConvexHull(xyz[:, :2]).volume) if len(xyz) >= 3 else 0.0
    except Exception:
        hull_area = float("nan")
    return {
        "cable_length_um": float(neuron.cable_length),
        "n_branch_points": int(len(neuron.branch_points)),
        "n_tips": int(len(neuron.leafs)),
        "max_radial_extent_um": float(d.max()) if len(d) else 0.0,
        "field_area_xy_um2": hull_area,       # convex hull of the arbor projected onto XY
        "sholl_max_intersections": int(inter.max()) if len(inter) else 0,
        "sholl_critical_radius_um": float(r[inter.argmax()]) if len(inter) else float("nan"),
        "sholl_auc": float(np.trapezoid(inter, r)) if len(inter) > 1 else 0.0,
        "touches_xy_border": bool(touches_border),
    }
