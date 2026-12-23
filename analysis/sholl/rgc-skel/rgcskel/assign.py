"""Split a multi-soma SWC cluster into one tree per soma with E-Cut (enhanced G-Cut).

Two deliberate departures from the E-Cut defaults:

1. GOF prior: `EnsembleMetric` reloads the mouse *neocortex* GOF distribution in its
   constructor regardless of what you pass. `_FixedDistribution` pins the region chosen in
   the config (default: retina).
2. Cost formula: upstream computes `(angle * w_a * + radius * w_r) * conf`, which multiplies
   the angle and radius terms (a stray `*`), so the angle cost vanishes whenever a child is not
   thicker than its parent. `_SumMetric` adds them as the docstring intends. Toggle with
   `assign.fix_cost_formula`.
"""
from __future__ import annotations

from collections import deque

import numpy as np
from ecut.graph_cut import ECut
from ecut.graph_metrics import EnsembleMetric
from ecut.gcut_utils.distribution import Distribution

from .skeleton import SWC_SOMA, Cluster


class _FixedDistribution(Distribution):
    def __init__(self, region: str, source: str):
        super().__init__()
        self._region, self._source = region, source

    def load_distribution(self, *args, **kwargs):  # ignore the caller's defaults
        if self._source == "mouse":
            super().load_distribution(conditional="mouse", brain_region=self._region)
        else:
            super().load_distribution(conditional=None, brain_region=self._region)


class _SumMetric(EnsembleMetric):
    def __call__(self, cut, soma, frag_par, frag_ch, reverse):
        ret = super().__call__(cut, soma, frag_par, frag_ch, reverse)
        # recompute the local term as a sum, keep upstream's path_dist / gof_cost
        pts_par, radius_par = self._path_upstream(cut, soma, frag_par)
        pts_ch, radius_ch = self._path_within(cut, frag_ch, not reverse)
        conf = np.sqrt(self._get_len(pts_par, cut.res) * self._get_len(pts_ch, cut.res)) / self._anchor_dist
        angle = self.get_angle(pts_par, pts_ch, cut.res) / np.pi
        radius = max(np.mean(radius_ch) - np.mean(radius_par), 0) / max(np.mean(radius_ch), self._epsilon)
        ret["cost"] = (angle * self._angle_weight + radius * self._radius_weight) * conf + \
            ret["gof_cost"] / max(self._soma_radius, ret["path_dist"]) * self._gof_weight
        return ret


def make_metric(cfg: dict) -> EnsembleMetric:
    a = cfg["assign"]
    cls = _SumMetric if a["fix_cost_formula"] else EnsembleMetric
    return cls(gof_weight=a["gof_weight"], angle_weight=a["angle_weight"],
               radius_weight=a["radius_weight"], anchor_dist=a["anchor_dist_um"],
               avg_branch_len=a["avg_branch_len_um"], soma_radius=a["soma_radius_um"],
               distribution=_FixedDistribution(a["gof_region"], a["gof_source"]))


def _reroot(rows: list[tuple], root_id: int) -> list[tuple]:
    """Re-orient a tree so `root_id` is the root, renumbering 1..N with parents first."""
    adj: dict[int, list[int]] = {}
    by_id = {r[0]: r for r in rows}
    for r in rows:
        if r[6] != -1:
            adj.setdefault(r[0], []).append(r[6])
            adj.setdefault(r[6], []).append(r[0])
    new = {root_id: 1}
    out = []
    stack = [(root_id, -1)]
    while stack:
        v, p = stack.pop()
        r = by_id[v]
        out.append((new[v], r[1], r[2], r[3], r[4], r[5], p))
        for w in adj.get(v, []):
            if w not in new:
                new[w] = len(new) + 1
                stack.append((w, new[v]))
    return sorted(out, key=lambda r: r[0])


def _tree_graph(rows: list[tuple]):
    from scipy.sparse import coo_matrix
    idx = {r[0]: i for i, r in enumerate(rows)}
    xyz = np.array([r[2:5] for r in rows], float)
    e = np.array([(idx[r[0]], idx[r[6]]) for r in rows if r[6] != -1], int).reshape(-1, 2)
    w = np.linalg.norm(xyz[e[:, 0]] - xyz[e[:, 1]], axis=1)
    n = len(rows)
    g = coo_matrix((np.r_[w, w], (np.r_[e[:, 0], e[:, 1]], np.r_[e[:, 1], e[:, 0]])), shape=(n, n)).tocsr()
    return idx, xyz, e, g


def contact_adjacency(rows: list[tuple], d1: float, d2: float, min_path_factor: float = 4.0):
    """Node pairs that touch in space but are far apart along the tree.

    E-Cut's built-in adjacency only excludes parent/child, so on a finely sampled skeleton
    (kimimaro: ~1 voxel spacing) nearly every node is 'adjacent' to its own neighbours on the
    same branch, every node becomes a fragment end, and run time explodes. Here a pair counts
    only if its path distance along the tree exceeds `min_path_factor` x the spatial threshold.
    """
    from scipy.sparse.csgraph import dijkstra
    from scipy.spatial import cKDTree

    ids = [r[0] for r in rows]
    idx, xyz, e, g = _tree_graph(rows)
    deg = np.bincount(e.ravel(), minlength=len(rows))
    kd = cKDTree(xyz)
    pairs = set(map(tuple, kd.query_pairs(d1, output_type="ndarray")))
    crit = np.flatnonzero(deg != 2)
    if len(crit) > 1:
        kc = cKDTree(xyz[crit])
        pairs |= {(int(crit[a]), int(crit[b])) for a, b in kc.query_pairs(d2, output_type="ndarray")}
    adjacency = {i: set() for i in ids}
    if not pairs:
        return adjacency
    pairs = np.array(sorted(pairs))
    src = np.unique(pairs[:, 0])
    limit = min_path_factor * max(d1, d2)
    dist = dijkstra(g, directed=False, indices=src, limit=limit)
    row_of = {s: k for k, s in enumerate(src)}
    for a, b in pairs:
        if dist[row_of[a], b] > limit:          # inf when beyond the limit = far along the tree
            adjacency[ids[a]].add(ids[b])
            adjacency[ids[b]].add(ids[a])
    return adjacency


def _rebuild(rows: list[tuple], members: set[int], root_id: int,
             extra_links: dict[int, set[int]] | None = None) -> list[tuple]:
    """Tree of the `members` reachable from the soma through original skeleton edges, plus
    `extra_links` (E-Cut contact pairs = gap bridges) when both ends belong to this soma.
    Built as a BFS spanning tree so every edge is either a skeleton edge or a short bridge."""
    by_id = {r[0]: r for r in rows if r[0] in members}
    adj: dict[int, set[int]] = {i: set() for i in by_id}
    for r in by_id.values():
        if r[6] in by_id:
            adj[r[0]].add(r[6])
            adj[r[6]].add(r[0])

    # Bridges only attach pieces that the skeleton itself cannot reach from the soma, one
    # shortest bridge per piece; they never replace skeleton edges (no zig-zag shortcuts).
    if extra_links:
        def reach(start, seen):
            stack = [start]
            seen.add(start)
            while stack:
                v = stack.pop()
                for w in adj[v]:
                    if w not in seen:
                        seen.add(w)
                        stack.append(w)
        reached: set[int] = set()
        reach(root_id, reached)
        cand = []
        for a, bs in extra_links.items():
            if a in by_id:
                for b in bs:
                    if b in by_id:
                        d = float(np.linalg.norm(np.subtract(by_id[a][2:5], by_id[b][2:5])))
                        cand.append((d, a, b))
        cand.sort()
        changed = True
        while changed:
            changed = False
            for d, a, b in cand:
                if (a in reached) != (b in reached):
                    adj[a].add(b)
                    adj[b].add(a)
                    reach(b if a in reached else a, reached)
                    changed = True
                    break

    new = {root_id: 1}
    out = []
    queue = deque([(root_id, -1)])
    while queue:
        v, p = queue.popleft()
        r = by_id[v]
        out.append((new[v], r[1], r[2], r[3], r[4], r[5], p))
        for w in sorted(adj[v]):
            if w not in new:
                new[w] = len(new) + 1
                queue.append((w, new[v]))
    return sorted(out, key=lambda t: t[0])


def _geodesic_split(cluster: Cluster) -> dict[int, list[tuple]]:
    """Baseline: each node goes to the soma with the shortest path along the skeleton."""
    from scipy.sparse.csgraph import dijkstra
    idx, _, _, g = _tree_graph(cluster.swc)
    ids = [r[0] for r in cluster.swc]
    soma_nodes = list(cluster.soma_nodes.values())
    d = dijkstra(g, directed=False, indices=[idx[s] for s in soma_nodes])
    win = d.argmin(axis=0)
    out = {}
    for k, (lab, s) in enumerate(cluster.soma_nodes.items()):
        members = {ids[i] for i in np.flatnonzero(win == k)} | {s}
        rows = _rebuild(cluster.swc, members, s)
        rows[0] = (rows[0][0], SWC_SOMA, *rows[0][2:])
        out[lab] = rows
    return out


def split_cluster(cluster: Cluster, cfg: dict) -> tuple[dict[int, list[tuple]], dict]:
    """Return ({soma label: SWC rows rooted at that soma}, info).

    E-Cut decides which soma owns each fragment; the per-cell tree is then rebuilt from the
    original skeleton edges, so geometry is never altered by the assignment step.
    """
    labels = list(cluster.soma_nodes)
    if len(labels) == 1:
        lab = labels[0]
        return {lab: _reroot(cluster.swc, cluster.soma_nodes[lab])}, {"ecut": False}
    a = cfg["assign"]
    node_to_label = {n: lab for lab, n in cluster.soma_nodes.items()}
    if a["baseline"]:
        return _geodesic_split(cluster), {"ecut": False, "baseline": "geodesic nearest soma"}
    adjacency = contact_adjacency(cluster.swc, *a["adjacency_um"])
    cut = ECut(cluster.swc, list(cluster.soma_nodes.values()), res=(1.0, 1.0, 1.0),
               adjacency=adjacency, metric=make_metric(cfg))
    cut.run()

    # a node can belong to several somata: fragment end nodes are shared at junctions/crossings
    owner: dict[int, set[int]] = {}
    for frag in cut.fragment.values():
        if not frag.source:
            continue
        s = max(frag.source, key=frag.source.get)
        for node in frag.nodes:
            owner.setdefault(node, set()).add(s)
    for soma_node in cluster.soma_nodes.values():
        owner[soma_node] = {soma_node}

    # gap bridges: only contact pairs with a tip or branch point at one end (a real breakup),
    # not side-by-side contacts along two continuous dendrites
    bridges = None
    if a["bridge_gaps"]:
        deg: dict[int, int] = {}
        for r in cluster.swc:
            if r[6] != -1:
                deg[r[0]] = deg.get(r[0], 0) + 1
                deg[r[6]] = deg.get(r[6], 0) + 1
        bridges = {n: {m for m in nb if deg.get(n, 0) != 2 or deg.get(m, 0) != 2}
                   for n, nb in adjacency.items()}

    out = {}
    xyz = {r[0]: np.array(r[2:5]) for r in cluster.swc}
    assigned_len = 0.0
    for soma_node, lab in node_to_label.items():
        members = {n for n, s in owner.items() if soma_node in s}
        rows = _rebuild(cluster.swc, members, soma_node, bridges)
        rows[0] = (rows[0][0], SWC_SOMA, *rows[0][2:])
        out[lab] = rows
        assigned_len += sum(np.linalg.norm(np.array(r[2:5]) - np.array(rows[r[6] - 1][2:5]))
                            for r in rows if r[6] != -1)
    total = sum(np.linalg.norm(xyz[r[0]] - xyz[r[6]]) for r in cluster.swc if r[6] != -1)
    info = {"ecut": True, "contact_pairs": int(sum(len(v) for v in adjacency.values()) // 2),
            "fragments": len(cut.fragment),
            "cable_assigned_fraction": round(assigned_len / total, 3) if total else 0.0}
    return out, info
