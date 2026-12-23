"""Foreground mask -> kimimaro skeleton -> SWC trees with soma nodes.

Coordinates: kimimaro returns vertices in array-axis order (z, y, x) scaled by `anisotropy`,
i.e. micrometres here. SWC rows are written as (x, y, z) micrometres.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

import cc3d
import kimimaro
import numpy as np
from scipy.spatial import cKDTree

from .somata import Soma

SWC_SOMA, SWC_DENDRITE = 1, 3


@dataclass
class Cluster:
    """One connected arbor cluster: a single SWC tree that may contain several somata."""
    component: int
    swc: list[tuple]                          # (id, type, x, y, z, r, parent), ids 1..N
    soma_nodes: dict[int, int]                # soma label -> SWC node id
    flags: dict[int, str] = field(default_factory=dict)   # soma label -> warning


def _teasar(cfg: dict) -> dict:
    s = cfg["skeleton"]
    keys = ("scale", "const", "pdrf_scale", "pdrf_exponent", "soma_detection_threshold",
            "soma_acceptance_threshold", "soma_invalidation_scale", "soma_invalidation_const")
    return {k: s[k] for k in keys}


def _graph_components(n: int, edges: np.ndarray) -> np.ndarray:
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    if len(edges) == 0:
        return np.arange(n)
    a = coo_matrix((np.ones(len(edges)), (edges[:, 0], edges[:, 1])), shape=(n, n))
    _, comp = connected_components(a, directed=False)
    return comp


def _bfs_tree(root: int, verts_zyx: np.ndarray, radius: np.ndarray, edges: np.ndarray,
              soma_vertex_to_label: dict[int, int]) -> tuple[list[tuple], dict[int, int]]:
    """Spanning tree of the skeleton graph from `root`; cycle-closing edges are dropped."""
    adj: dict[int, list[int]] = {}
    for a, b in edges:
        adj.setdefault(int(a), []).append(int(b))
        adj.setdefault(int(b), []).append(int(a))
    new_id = {root: 1}
    rows = []
    q = deque([(root, -1)])
    while q:
        v, parent = q.popleft()
        z, y, x = verts_zyx[v]
        t = SWC_SOMA if v in soma_vertex_to_label else SWC_DENDRITE
        rows.append((new_id[v], t, float(x), float(y), float(z), float(radius[v]), parent))
        for w in adj.get(v, []):
            if w not in new_id:
                new_id[w] = len(new_id) + 1
                q.append((w, new_id[v]))
    rows.sort(key=lambda r: r[0])
    soma_nodes = {lab: new_id[v] for v, lab in soma_vertex_to_label.items() if v in new_id}
    return rows, soma_nodes


def _contract_somata(verts, edges, radius, soma_labels, vz, somata, cfg, unplaced):
    """Merge every skeleton vertex lying inside a Cellpose soma into one node at its centroid.

    Edges that left the soma now start at the soma node. Returns the new
    (verts, edges, radius, {soma label: vertex index}).
    """
    vox = np.clip(np.round(verts / vz).astype(int), 0, np.array(soma_labels.shape) - 1)
    lab_of = soma_labels[vox[:, 0], vox[:, 1], vox[:, 2]].astype(np.int64)
    wanted = {s.label: s for s in somata}
    lab_of[~np.isin(lab_of, list(wanted))] = 0

    keep = np.flatnonzero(lab_of == 0)
    new_index = -np.ones(len(verts), dtype=int)
    new_index[keep] = np.arange(len(keep))
    v_out, r_out = [verts[keep]], [radius[keep]]
    soma_vertex: dict[int, int] = {}
    nxt = len(keep)
    for lab, s in wanted.items():
        inside = lab_of == lab
        if not inside.any():
            # the arbor passes near but the skeleton never enters the soma: snap instead
            d = np.linalg.norm(verts - s.centroid_zyx_um, axis=1)
            j = int(d.argmin())
            if d[j] > cfg["somata"]["max_snap_um"] or lab_of[j] != 0:
                unplaced[lab] = f"skeleton does not reach soma ({d[j]:.1f} um)"
                continue
            soma_vertex[lab] = int(new_index[j])
            continue
        new_index[inside] = nxt
        v_out.append(s.centroid_zyx_um[None])
        r_out.append(np.array([radius[inside].max()]))
        soma_vertex[lab] = nxt
        nxt += 1
    verts2 = np.vstack(v_out)
    radius2 = np.concatenate(r_out)
    e = new_index[edges]
    e = e[(e[:, 0] >= 0) & (e[:, 1] >= 0) & (e[:, 0] != e[:, 1])]
    e = np.unique(np.sort(e, axis=1), axis=0) if len(e) else e.reshape(-1, 2)
    # a soma with no dendrite leaving it
    deg = np.bincount(e.ravel(), minlength=len(verts2)) if len(e) else np.zeros(len(verts2), int)
    for lab, v in list(soma_vertex.items()):
        if deg[v] == 0:
            unplaced[lab] = "no dendrite leaves the soma"
            del soma_vertex[lab]
    return verts2, e, radius2, soma_vertex


def skeletonize_mask(mask: np.ndarray, soma_labels: np.ndarray, somata: list[Soma],
                     voxel_zyx, cfg: dict, parallel: int = 1) -> tuple[list[Cluster], dict[int, str]]:
    """Skeletonize every foreground component that contains a soma.

    Returns (clusters, unplaced) where `unplaced` maps soma label -> reason for somata that
    could not be attached to any skeleton.
    """
    sk = cfg["skeleton"]
    cc = cc3d.connected_components(mask.astype(np.uint8), connectivity=26)
    vz = np.asarray(voxel_zyx)

    # component of each soma = most common component under its label
    soma_comp: dict[int, int] = {}
    unplaced: dict[int, str] = {}
    for s in somata:
        under = cc[soma_labels == s.label]
        under = under[under > 0]
        if under.size == 0:
            unplaced[s.label] = "soma outside foreground"
            continue
        soma_comp[s.label] = int(np.bincount(under).argmax())

    # extra targets: soma centroid snapped to the nearest voxel of its own label
    targets = []
    for s in somata:
        if s.label not in soma_comp:
            continue
        vox = np.argwhere(soma_labels == s.label)
        c = s.centroid_zyx_um / vz
        targets.append(tuple(int(v) for v in vox[np.argmin(((vox - c) ** 2).sum(1))]))

    comps = sorted(set(soma_comp.values()))
    if not comps:
        return [], unplaced
    skels = kimimaro.skeletonize(
        cc, teasar_params=_teasar(cfg), anisotropy=tuple(vz), object_ids=comps,
        dust_threshold=int(sk["dust_threshold"]), fix_branching=bool(sk["fix_branching"]),
        extra_targets_before=targets, progress=False, parallel=parallel,
    )

    clusters: list[Cluster] = []
    for comp_id, skel in skels.items():
        if sk["join_gap_um"]:
            parts = skel.components()
            if len(parts) > 1:
                skel = kimimaro.join_close_components(parts, radius=float(sk["join_gap_um"]))
        verts = np.asarray(skel.vertices, dtype=float)
        edges = np.asarray(skel.edges, dtype=int).reshape(-1, 2)
        radius = np.asarray(skel.radius, dtype=float) if len(skel.radius) else np.ones(len(verts))
        if len(verts) == 0:
            continue
        verts, edges, radius, snapped = _contract_somata(
            verts, edges, radius, soma_labels, vz,
            [s for s in somata if soma_comp.get(s.label) == comp_id], cfg, unplaced)
        gcomp = _graph_components(len(verts), edges)

        # one SWC tree per skeleton graph component that holds at least one soma
        for g in np.unique(gcomp):
            in_g = {lab: v for lab, v in snapped.items() if gcomp[v] == g}
            if not in_g:
                continue
            keep = np.flatnonzero(gcomp == g)
            remap = -np.ones(len(verts), dtype=int)
            remap[keep] = np.arange(len(keep))
            e = edges[(gcomp[edges[:, 0]] == g)]
            e = remap[e]
            v2lab = {int(remap[v]): lab for lab, v in in_g.items()}
            root = next(iter(v2lab))
            rows, soma_nodes = _bfs_tree(root, verts[keep], radius[keep], e, v2lab)
            clusters.append(Cluster(component=int(comp_id), swc=rows, soma_nodes=soma_nodes))
    return clusters, unplaced
