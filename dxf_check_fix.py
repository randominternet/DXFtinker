#!/usr/bin/env python3
"""dxf_check_fix.py - check customer DXFs for known import problems and optionally normalise them.

    pip install ezdxf
    python dxf_check_fix.py check  file.dxf [more.dxf ...]
    python dxf_check_fix.py fix    file.dxf [-o out.dxf] [--splines arcs|flatten|keep] [--tol 0.01] [--near-dups 0.5]

check : prints warnings, exit code 1 if any file has a problem (handy in a batch script).
fix   : explodes all block inserts (recursively) into plain modelspace geometry,
        recomputes $EXTMIN/$EXTMAX and the active viewport, and converts SPLINE objects according
        to the chosen spline strategy. Keeps the file's DXF version. The original is never overwritten.
"""
import argparse, math, sys, json
from pathlib import Path

import ezdxf
import numpy as np
from ezdxf import bbox, zoom

SENTINEL = 1e19


def fit_circle_from_points(points):
    """Return (cx, cy, r, max_dev) for points that approximate a circle."""
    if len(points) < 3:
        return None
    p = np.asarray(points, dtype=float)
    A = np.c_[2 * p[:, 0], 2 * p[:, 1], np.ones(len(p))]
    b = (p ** 2).sum(axis=1)
    try:
        cx, cy, c = np.linalg.lstsq(A, b, rcond=None)[0]
    except Exception:
        return None
    r = math.sqrt(c + cx * cx + cy * cy)
    dev = float(np.abs(np.hypot(p[:, 0] - cx, p[:, 1] - cy) - r).max())
    return (float(cx), float(cy), float(r), dev)


def convert_true_spline_to_geometry(ms, e, tol=0.01):
    """Convert a true arc/circle/line spline to plain DXF geometry. Returns True when converted."""
    layer = e.dxf.layer
    if e.dxf.degree == 1:
        # a degree-1 spline passes through its control points in order: one LINE per segment.
        # Closure comes from the points themselves, not the spline's closed flag.
        pts = [tuple(p[:2]) for p in e.control_points]
        segments = [(a, b) for a, b in zip(pts, pts[1:]) if math.dist(a, b) > 1e-9]
        if not segments:
            return False
        for a, b in segments:
            ms.add_line(a, b, dxfattribs={"layer": layer})
        ms.delete_entity(e)
        return True

    points = [(p.x, p.y) for p in e.flattening(tol)]
    if len(points) < 3:
        return False
    if len(points) > 2 and math.dist(points[0], points[-1]) < 1e-6:
        points = points[:-1]
    result = fit_circle_from_points(points)
    if result is None:
        return False
    cx, cy, r, dev = result
    if dev > max(0.01, tol * 2.0):
        return False

    closed = bool((e.dxf.flags & 1) or np.allclose(points[0], points[-1], atol=1e-6))
    if closed:
        ms.add_circle((cx, cy), r, dxfattribs={"layer": layer})
    else:
        ang = lambda p: math.degrees(math.atan2(p[1] - cy, p[0] - cx)) % 360
        a0 = ang(points[0])
        a1 = ang(points[-1])
        # choose the shorter path consistent with the flattened point order
        if len(points) > 2:
            mid = points[len(points) // 2]
            am = ang(mid)
            ccw = ((am - a0) % 360) <= ((a1 - a0) % 360)
        else:
            ccw = True
        start = a0 if ccw else a1
        end = a1 if ccw else a0
        ms.add_arc((cx, cy), r, start, end, dxfattribs={"layer": layer})
    ms.delete_entity(e)
    return True


def model_extents(doc):
    """Bounding box of everything in modelspace, tolerant of broken inserts."""
    try:
        return bbox.extents(doc.modelspace(), fast=False)
    except Exception:
        return bbox.extents(doc.modelspace(), fast=True)


def iter_all_entities(doc):
    """Modelspace entities plus everything in blocks reachable from modelspace."""
    seen, todo = set(), [doc.modelspace()]
    while todo:
        layout = todo.pop()
        for e in layout:
            yield layout.name, e
            if e.dxftype() == "INSERT" and e.dxf.name not in seen and e.dxf.name in doc.blocks:
                seen.add(e.dxf.name)
                todo.append(doc.blocks.get(e.dxf.name))


def flatten_2d(point):
    try:
        xs = point[:2]
        return tuple(round(float(v), 6) for v in xs)
    except Exception:
        try:
            return (round(float(point.x), 6), round(float(point.y), 6))
        except Exception:
            return (0.0, 0.0)


def check(path, near_dups=0.5):
    problems = []
    try:
        doc = ezdxf.readfile(path)
    except Exception as exc:
        return [f"cannot be read by ezdxf: {exc}"]

    ms = doc.modelspace()
    types = {}
    for e in ms:
        types[e.dxftype()] = types.get(e.dxftype(), 0) + 1

    # 1. Header extents
    emin, emax = doc.header.get("$EXTMIN"), doc.header.get("$EXTMAX")
    if emin is None or emax is None or abs(emin[0]) > SENTINEL or abs(emax[0]) > SENTINEL:
        problems.append("header $EXTMIN/$EXTMAX are unset (1e20 sentinel): software that trusts "
                        "the header for zoom/placement/nesting sees an 'empty' drawing")

    # 2. Parts hidden inside blocks
    n_ins = types.get("INSERT", 0)
    nested = sum(1 for name, e in iter_all_entities(doc)
                 if e.dxftype() == "INSERT" and not name.startswith("*"))
    if n_ins or nested:
        problems.append(f"geometry lives inside blocks ({n_ins} INSERT in modelspace, "
                        f"{nested} nested inserts): importers that ignore/mis-handle INSERT drop parts")

    # 3. Rational / linear splines and odd closed flags
    rational = 0
    linear = 0
    closed_but_not_periodic = 0
    for name, e in iter_all_entities(doc):
        if e.dxftype() == "SPLINE":
            weights = getattr(e, "weights", None)
            if weights is not None and len(weights) == len(e.control_points):
                rational += 1
            if e.dxf.degree == 1:
                linear += 1
            if (e.dxf.flags & 1) and not (e.dxf.flags & 2):
                closed_but_not_periodic += 1
    if rational:
        problems.append(f"{rational} rational SPLINE(s): some CAM/importers reject weighted splines")
    if linear:
        problems.append(f"{linear} linear SPLINE(s): degree-1 splines are effectively polyline segments")
    if closed_but_not_periodic:
        problems.append(f"{closed_but_not_periodic} SPLINE(s) have the 'closed' flag but are not periodic: ambiguous, some importers wrap/skip them")

    # 4. Duplicate lines / 3D polyline edge cases
    seen_lines = set()
    dup_lines = 0
    poly3d = 0
    for name, e in iter_all_entities(doc):
        if e.dxftype() in {"LINE", "CIRCLE", "ARC"}:
            key = entity_key(e, tol=1e-3)
            if key is None:
                continue
            if key in seen_lines:
                dup_lines += 1
            else:
                seen_lines.add(key)
        elif e.dxftype() == "POLYLINE" and e.is_3d_polyline and len(list(e.vertices)) == 2:
            poly3d += 1
    if dup_lines:
        problems.append(f"{dup_lines} duplicate LINE(s) detected")
    if poly3d:
        problems.append(f"{poly3d} 3D POLYLINE(s) with exactly two vertices are being treated as single segments")

    # 5. Degenerate transforms and bad extrusion
    for name, e in iter_all_entities(doc):
        if e.dxftype() == "INSERT" and (e.dxf.zscale == 0 or e.dxf.xscale == 0 or e.dxf.yscale == 0):
            problems.append("INSERT with a zero scale factor")
            break
    for name, e in iter_all_entities(doc):
        if e.dxf.hasattr("extrusion") and tuple(e.dxf.extrusion) == (0, 0, 0):
            problems.append("entity with a zero-length extrusion vector")
            break

    # 6. Common unsupported / dropped entity types
    unsupported = {"MTEXT", "TEXT", "DIMENSION", "HATCH", "SOLID", "3DFACE"}
    others = []
    for name, e in iter_all_entities(doc):
        t = e.dxftype()
        if t in unsupported:
            others.append(t)
    if others:
        problems.append(f"contains entity types commonly dropped by CNC importers: {', '.join(sorted(set(others)))}")

    # 7. View / content mismatch + parts outside the sheet outline
    try:
        box = model_extents(doc)
        if box.has_data:
            vp = doc.viewports.get("*Active")
            if vp:
                cx, cy = vp[0].dxf.center.x, vp[0].dxf.center.y
                if not (box.extmin.x <= cx <= box.extmax.x and box.extmin.y <= cy <= box.extmax.y):
                    problems.append("active viewport is centred outside the geometry "
                                    "(file opens 'empty' until you Zoom Extents)")
            rects = [e for e in ms if e.dxftype() == "LWPOLYLINE" and e.closed]
            if rects:
                r = max(rects, key=lambda p: bbox.extents([p]).size.x * bbox.extents([p]).size.y)
                rb = bbox.extents([r])
                tol = 0.01 * max(rb.size.x, rb.size.y)
                if (box.extmin.x < rb.extmin.x - tol or box.extmax.x > rb.extmax.x + tol or
                        box.extmin.y < rb.extmin.y - tol or box.extmax.y > rb.extmax.y + tol):
                    problems.append("geometry extends beyond the sheet rectangle by more than 1% "
                                    f"(geometry {box.extmin.xy}..{box.extmax.xy}, "
                                    f"sheet {rb.extmin.xy}..{rb.extmax.xy})")
    except Exception as exc:
        problems.append(f"could not compute extents: {exc}")

    # 8. Lines repeated within a small gap (dry run of fix --near-dups on this in-memory copy)
    if near_dups:
        remove_duplicate_lines(ms)
        st = remove_near_duplicate_lines(ms, near_dups)
        if st["offset_removed"] or st["collinear_removed"]:
            problems.append(
                f"{st['offset_removed']} LINE(s) are offset copies of another outline within {near_dups} drawing "
                f"units (+{st['stubs_removed']} short joiners), {st['collinear_removed']} lie on top of another "
                f"line; 'fix --near-dups {near_dups}' removes them")
    return problems


def fix(path, out, splines, tol, near_dups=None):
    doc = ezdxf.readfile(path)
    ms = doc.modelspace()

    # explode inserts until none remain
    for _ in range(20):
        inserts = [e for e in ms if e.dxftype() == "INSERT"]
        if not inserts:
            break
        for ins in inserts:
            if ins.dxf.zscale == 0:
                ins.dxf.zscale = 1
            ins.explode()

    for e in list(ms):
        if e.dxftype() == "SPLINE":
            if splines == "keep":
                e.dxf.flags = 8
                continue
            if splines == "flatten":
                pts = [(p.x, p.y) for p in e.flattening(tol)]
                closed = bool(e.dxf.flags & 1)
                if closed and pts and math.dist(pts[0], pts[-1]) < 1e-6:
                    pts.pop()
                ms.add_lwpolyline(pts, close=closed, dxfattribs={
                    "layer": e.dxf.layer, "color": e.dxf.color})
                ms.delete_entity(e)
                continue
            if splines == "arcs":
                converted = convert_true_spline_to_geometry(ms, e, tol)
                if converted:
                    continue
                # fallback to flatten if it is not a true arc/circle/line
                pts = [(p.x, p.y) for p in e.flattening(tol)]
                closed = bool(e.dxf.flags & 1)
                if closed and pts and math.dist(pts[0], pts[-1]) < 1e-6:
                    pts.pop()
                ms.add_lwpolyline(pts, close=closed, dxfattribs={
                    "layer": e.dxf.layer, "color": e.dxf.color})
                ms.delete_entity(e)
                continue

        if e.is_alive and e.dxf.hasattr("extrusion") and tuple(e.dxf.extrusion) == (0, 0, 0):
            e.dxf.extrusion = (0, 0, 1)

    for e in list(ms):
        if e.dxftype() == "POLYLINE" and e.is_3d_polyline and len(list(e.vertices)) == 2:
            start = e.vertices[0].dxf.location.xy
            end = e.vertices[1].dxf.location.xy
            ms.add_line(start, end, dxfattribs={"layer": e.dxf.layer, "color": e.dxf.color})
            ms.delete_entity(e)

    # remove duplicate line segments introduced by explode/conversion passes
    remove_duplicate_lines(ms)

    # optional: lines repeated within a small gap (offset copies of an outline, lines lying on top of lines)
    near_stats = None
    if near_dups:
        near_stats = remove_near_duplicate_lines(ms, near_dups)

    # drop the now-unreferenced user blocks
    for blk in list(doc.blocks):
        if not blk.name.startswith("*"):
            doc.blocks.delete_block(blk.name, safe=False)

    box = bbox.extents(ms)
    ms.dxf.extmin, ms.dxf.extmax = tuple(box.extmin), tuple(box.extmax)
    doc.header["$EXTMIN"], doc.header["$EXTMAX"] = tuple(box.extmin), tuple(box.extmax)
    zoom.extents(ms)
    doc.saveas(out)
    return box, near_stats


def snap_value(value, tol):
    return round(float(value) / tol) * tol


def snap_point(point, tol):
    return tuple(snap_value(v, tol) for v in flatten_2d(point))


def circle_key(center, radius, layer=None, tol=1e-3):
    """Tolerance-aware key for a circle on a layer."""
    center = snap_point(center, tol)
    radius = snap_value(radius, tol)
    if layer is not None:
        return (layer, "CIRCLE", center, radius)
    return ("CIRCLE", center, radius)


def arc_key(center, radius, start_angle, end_angle, layer=None, tol=1e-3):
    """Tolerance-aware key for an arc on a layer.

    DXF arcs always run counter-clockwise from start to end angle, so (start, end) must stay in that
    order: 90->270 is the left half of a circle and 270->90 the right half. Angles are taken mod 360.
    """
    center = snap_point(center, tol)
    radius = snap_value(radius, tol)
    s = snap_value(start_angle % 360.0, tol) % 360.0
    e = snap_value(end_angle % 360.0, tol) % 360.0
    if layer is not None:
        return (layer, "ARC", center, radius, s, e)
    return ("ARC", center, radius, s, e)


def entity_key(e, tol=1e-3):
    """Geometry key for a simple DXF entity on a specific layer."""
    layer = getattr(e.dxf, "layer", None) or "0"
    t = e.dxftype()
    if t == "LINE":
        a = snap_point(e.dxf.start, tol)
        b = snap_point(e.dxf.end, tol)
        return (layer, "LINE", tuple(sorted((a, b))))
    if t == "CIRCLE":
        return circle_key(e.dxf.center, e.dxf.radius, layer=layer, tol=tol)
    if t == "ARC":
        return arc_key(e.dxf.center, e.dxf.radius, e.dxf.start_angle, e.dxf.end_angle, layer=layer, tol=tol)
    return None


def segment_key(start, end, layer=None, digits=6):
    """Stable key for a 2D segment, optionally scoped to a layer."""
    a = flatten_2d(start)
    b = flatten_2d(end)
    a = tuple(round(float(v), digits) for v in a)
    b = tuple(round(float(v), digits) for v in b)
    key = tuple(sorted((a, b)))
    if layer is not None:
        return (layer, "LINE", key)
    return key


def remove_duplicate_lines(ms, tol=1e-3):
    """Delete duplicate simple geometry on the same layer, including tolerance-based repeats."""
    seen = set()
    for e in list(ms):
        if not e.is_alive:
            continue
        key = entity_key(e, tol=tol)
        if key is None:
            continue
        if key in seen:
            ms.delete_entity(e)
        else:
            seen.add(key)


def _line_records(ms):
    """LINE entities in modelspace as (entity, layer, start_xy, end_xy, length); zero-length lines skipped."""
    recs = []
    for e in ms:
        if e.dxftype() != "LINE" or not e.is_alive:
            continue
        a = np.array(flatten_2d(e.dxf.start), dtype=float)
        b = np.array(flatten_2d(e.dxf.end), dtype=float)
        n = float(np.hypot(*(b - a)))
        if n > 1e-9:
            recs.append((e, e.dxf.layer, a, b, n))
    return recs


def find_near_duplicate_lines(recs, gap, angle_tol_deg=0.5):
    """Pairs of LINEs on the same layer that run parallel, at most `gap` apart, and overlap along their length.

    Exact duplicates are included (offset 0). Returns a list of dicts sorted by offset:
    i, j (indices into recs), offset, overlap, cover_i / cover_j (fraction of each line that the other covers).
    """
    if len(recs) < 2:
        return []
    A = np.array([r[2] for r in recs])
    B = np.array([r[3] for r in recs])
    N = np.array([r[4] for r in recs])
    U = (B - A) / N[:, None]
    layers = [r[1] for r in recs]
    sin_tol = math.sin(math.radians(angle_tol_deg))
    pairs = []
    for i in range(len(recs) - 1):
        u = U[i]
        j = np.arange(i + 1, len(recs))
        cross = np.abs(u[0] * U[j, 1] - u[1] * U[j, 0])
        rel_a, rel_b = A[j] - A[i], B[j] - A[i]
        off_a = np.abs(-u[1] * rel_a[:, 0] + u[0] * rel_a[:, 1])
        off_b = np.abs(-u[1] * rel_b[:, 0] + u[0] * rel_b[:, 1])
        t_a = u[0] * rel_a[:, 0] + u[1] * rel_a[:, 1]
        t_b = u[0] * rel_b[:, 0] + u[1] * rel_b[:, 1]
        overlap = np.minimum(N[i], np.maximum(t_a, t_b)) - np.maximum(0.0, np.minimum(t_a, t_b))
        ok = (cross <= sin_tol) & (np.maximum(off_a, off_b) <= gap) & (overlap > 1e-6)
        for k in np.nonzero(ok)[0]:
            jj = int(j[k])
            if layers[i] != layers[jj]:
                continue
            ov = float(overlap[k])
            pairs.append({"i": i, "j": jj, "offset": float(max(off_a[k], off_b[k])), "overlap": ov,
                          "cover_i": ov / N[i], "cover_j": ov / N[jj]})
    pairs.sort(key=lambda p: p["offset"])
    return pairs


def _snap_key(q, tol=0.01):
    return (round(float(q[0]) / tol), round(float(q[1]) / tol))


def remove_near_duplicate_lines(ms, gap, min_cover=0.9):
    """Remove LINEs that repeat another LINE within `gap` (drawing units), e.g. an outline drawn twice 0.25 mm apart.

    Off by default in `fix`; enabled with --near-dups. Rules:
    - Collinear overlaps (a line lying on another line): the covered line is deleted, or the two are merged into
      one line when they only partly overlap. No cut path is lost.
    - Offset copies: lines are grouped into runs (lines joined end to end, ignoring lines no longer than `gap`).
      A run is a copy when every line in it has a parallel partner within `gap` in another run that covers at
      least `min_cover` of it. A copy run is deleted when it is the outer one of the pair, or when it only
      duplicates part of a longer outline. Short joiner lines (<= gap) left with a loose end are deleted too.
    - Safety: a deletion is only made if it leaves no new open end, so a closed shape is never opened. This keeps
      genuine narrow features (slots, fine lettering) whose two sides are closer than `gap`.
    Returns a dict of counts.
    """
    stats = {"collinear_removed": 0, "merged": 0, "offset_removed": 0, "stubs_removed": 0, "skipped": 0}
    recs = _line_records(ms)
    pairs = find_near_duplicate_lines(recs, gap)
    if not pairs:
        return stats
    dead = set()

    # 1. collinear overlaps
    collinear_eps = min(1e-3, gap)
    for p in pairs:
        i, j = p["i"], p["j"]
        if p["offset"] > collinear_eps or i in dead or j in dead:
            continue
        # a line counts as covered when it sticks out past the other by at most `gap` in total
        covered_i = p["overlap"] >= recs[i][4] - gap
        covered_j = p["overlap"] >= recs[j][4] - gap
        if covered_j and (not covered_i or recs[j][4] <= recs[i][4]):
            drop = j
        elif covered_i:
            drop = i
        else:
            # partial overlap on the same line: extend i to cover both, drop j
            pts = [recs[i][2], recs[i][3], recs[j][2], recs[j][3]]
            u = (recs[i][3] - recs[i][2]) / recs[i][4]
            ts = [float(np.dot(q - recs[i][2], u)) for q in pts]
            lo, hi = pts[int(np.argmin(ts))], pts[int(np.argmax(ts))]
            recs[i][0].dxf.start, recs[i][0].dxf.end = (lo[0], lo[1]), (hi[0], hi[1])
            drop = j
            stats["merged"] += 1
            stats["collinear_removed"] -= 1
        ms.delete_entity(recs[drop][0])
        dead.add(drop)
        stats["collinear_removed"] += 1

    # 2. offset copies
    offset_pairs = [p for p in pairs if p["offset"] > collinear_eps and p["i"] not in dead and p["j"] not in dead]
    if not offset_pairs:
        return stats
    live = [k for k in range(len(recs)) if k not in dead]
    ends = {k: (_snap_key(recs[k][2]), _snap_key(recs[k][3])) for k in live}
    degree = {}
    for k in live:
        for n in ends[k]:
            degree[n] = degree.get(n, 0) + 1
    by_node = {}
    for k in live:
        for n in ends[k]:
            by_node.setdefault(n, []).append(k)
    short = {k for k in live if recs[k][4] <= gap}

    # runs: connected groups of the longer lines
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for k in live:
        if k not in short:
            a, b = find(ends[k][0]), find(ends[k][1])
            if a != b:
                parent[a] = b
    run_of = {k: find(ends[k][0]) for k in live if k not in short}
    runs = {}
    for k, r in run_of.items():
        runs.setdefault(r, []).append(k)

    partners = {}  # line -> lines in other runs that cover it
    for p in offset_pairs:
        i, j = p["i"], p["j"]
        if i in short or j in short or run_of[i] == run_of[j]:
            continue
        if p["cover_i"] >= min_cover:
            partners.setdefault(i, set()).add(j)
        if p["cover_j"] >= min_cover:
            partners.setdefault(j, set()).add(i)

    def is_copy(r):
        return all(any(q not in dead for q in partners.get(k, ())) for k in runs[r])

    def mean_dist(lines, ref):
        return sum(float(np.hypot(*((recs[k][2] + recs[k][3]) / 2 - ref))) for k in lines) / len(lines)

    candidates = [r for r in runs if is_copy(r)]
    # biggest runs first, so a whole doubled outline goes in one step
    candidates.sort(key=lambda r: -sum(recs[k][4] for k in runs[r]))
    for r in candidates:
        if any(k in dead for k in runs[r]) or not is_copy(r):
            continue
        partner_runs = {run_of[q] for k in runs[r] for q in partners[k] if q not in dead}
        mine = runs[r]
        theirs = [k for pr in partner_runs for k in runs[pr] if k not in dead]
        pts = np.array([recs[k][m] for k in mine + theirs for m in (2, 3)])
        ref = (pts.min(axis=0) + pts.max(axis=0)) / 2
        partners_are_copies = all(is_copy(pr) for pr in partner_runs)
        if partners_are_copies and mean_dist(mine, ref) < mean_dist(theirs, ref):
            continue  # this is the inner one of two complete copies: the outer one goes instead

        # simulate deleting the run plus any short joiners left hanging, and require no new open ends
        deg = dict(degree)
        remove = set(mine)
        for k in mine:
            for n in ends[k]:
                deg[n] -= 1
        changed = True
        while changed:
            changed = False
            for k in list(short):
                if k in remove or k in dead:
                    continue
                if any(deg[n] == 1 for n in ends[k]) and any(
                        q in remove for n in ends[k] for q in by_node[n]):
                    remove.add(k)
                    for n in ends[k]:
                        deg[n] -= 1
                    changed = True
        touched = {n for k in remove for n in ends[k]}
        if any(deg[n] % 2 == 1 and degree[n] % 2 == 0 for n in touched):
            stats["skipped"] += 1
            continue
        for k in remove:
            ms.delete_entity(recs[k][0])
            dead.add(k)
            if k in short:
                stats["stubs_removed"] += 1
            else:
                stats["offset_removed"] += 1
        degree = deg
    return stats


def polygon_area(points):
    if len(points) < 3:
        return 0.0
    pts = list(points)
    if pts[0] != pts[-1]:
        pts.append(pts[0])
    area = 0.0
    for i in range(len(pts) - 1):
        x1, y1 = pts[i]
        x2, y2 = pts[i + 1]
        area += x1 * y2 - x2 * y1
    return abs(area) / 2.0


def summarize_geometry(doc):
    counts = {}
    total_area = 0.0
    closed_count = 0
    for name, e in iter_all_entities(doc):
        t = e.dxftype()
        counts[t] = counts.get(t, 0) + 1
        try:
            if t == "LWPOLYLINE" and e.closed:
                pts = [(p.x, p.y) for p in e.vertices]
                if pts:
                    total_area += polygon_area(pts)
                    closed_count += 1
            elif t == "POLYLINE" and e.closed:
                pts = [(v.dxf.location.x, v.dxf.location.y) for v in e.vertices]
                if pts:
                    total_area += polygon_area(pts)
                    closed_count += 1
            elif t == "SPLINE":
                pts = [(p.x, p.y) for p in e.flattening(0.05)]
                if len(pts) >= 3 and (e.dxf.flags & 1 or math.dist(pts[0], pts[-1]) < 1e-6):
                    total_area += polygon_area(pts)
                    closed_count += 1
        except Exception:
            pass

    try:
        box = model_extents(doc)
        extmin = (float(box.extmin.x), float(box.extmin.y), float(box.extmin.z))
        extmax = (float(box.extmax.x), float(box.extmax.y), float(box.extmax.z))
    except Exception:
        extmin = extmax = (0.0, 0.0, 0.0)

    return {
        "version": doc.dxfversion,
        "entity_counts": counts,
        "bbox_min": extmin,
        "bbox_max": extmax,
        "closed_contours": closed_count,
        "total_closed_area": total_area,
    }


def verify(path):
    doc = ezdxf.readfile(path)
    info = summarize_geometry(doc)
    return info


def iter_dxf_files(paths):
    seen = set()
    for raw in paths:
        p = Path(raw)
        if not p.exists():
            continue
        if p.is_dir():
            for child in sorted(p.rglob("*.dxf")):
                if child.is_file() and str(child) not in seen:
                    seen.add(str(child))
                    yield child
        elif p.is_file() and p.suffix.lower() == ".dxf":
            if str(p) not in seen:
                seen.add(str(p))
                yield p


def path_is_dir_like(value):
    return Path(value).is_dir()


def layout_name_for(doc, layout_or_name):
    """Return a readable layout name for a layout object or name string."""
    if layout_or_name is None:
        return None
    if isinstance(layout_or_name, str):
        return layout_or_name
    for attr in ("name", "layout_name"):
        value = getattr(layout_or_name, attr, None)
        if value:
            return str(value)
    return str(layout_or_name)


def entity_details_for(e):
    """Return a compact but useful coordinate summary for a DXF entity."""
    base = {
        "type": e.dxftype(),
        "layer": getattr(e.dxf, "layer", None) or "0",
    }
    try:
        if e.dxftype() == "LINE":
            return {**base, "start": tuple(float(v) for v in flatten_2d(e.dxf.start)), "end": tuple(float(v) for v in flatten_2d(e.dxf.end))}
        if e.dxftype() == "ARC":
            return {**base,
                    "center": tuple(float(v) for v in flatten_2d(e.dxf.center)),
                    "radius": float(e.dxf.radius),
                    "start_angle": float(e.dxf.start_angle),
                    "end_angle": float(e.dxf.end_angle)}
        if e.dxftype() == "CIRCLE":
            return {**base,
                    "center": tuple(float(v) for v in flatten_2d(e.dxf.center)),
                    "radius": float(e.dxf.radius)}
        if e.dxftype() in {"LWPOLYLINE", "POLYLINE"}:
            pts = []
            if e.dxftype() == "LWPOLYLINE":
                pts = [tuple(float(v) for v in flatten_2d(p)) for p in e.vertices]
            else:
                pts = [tuple(float(v) for v in flatten_2d(v.dxf.location)) for v in e.vertices]
            return {**base, "points": pts, "closed": bool(getattr(e, "closed", False))}
        if e.dxftype() == "INSERT":
            return {**base,
                    "name": getattr(e.dxf, "name", None),
                    "insert": tuple(float(v) for v in flatten_2d(e.dxf.insert)),
                    "xscale": float(e.dxf.xscale),
                    "yscale": float(e.dxf.yscale),
                    "zscale": float(e.dxf.zscale)}
        if e.dxftype() == "SPLINE":
            pts = [(float(p.x), float(p.y)) for p in e.control_points[:min(8, len(e.control_points))]]
            return {**base, "degree": int(e.dxf.degree), "control_points": pts, "is_closed": bool(e.dxf.flags & 1)}
    except Exception:
        pass
    return base


def bbox_summary(layout):
    """Return a compact bounding-box summary for any layout or iterable of entities."""
    try:
        box = bbox.extents(layout, fast=False)
    except Exception:
        try:
            box = bbox.extents(layout, fast=True)
        except Exception:
            return {"bbox_min": None, "bbox_max": None, "size": None}
    if not getattr(box, "has_data", False):
        return {"bbox_min": None, "bbox_max": None, "size": None}
    extmin = (float(box.extmin.x), float(box.extmin.y), float(box.extmin.z))
    extmax = (float(box.extmax.x), float(box.extmax.y), float(box.extmax.z))
    size = (float(box.size.x), float(box.size.y), float(box.size.z))
    return {"bbox_min": extmin, "bbox_max": extmax, "size": size}


def dxf_summary(doc):
    """Return a detailed structural summary for a DXF document."""
    active_layout_obj = getattr(doc, "active_layout", None)
    try:
        active_layout_name = layout_name_for(doc, active_layout_obj() if callable(active_layout_obj) else active_layout_obj)
    except Exception:
        active_layout_name = None

    summary = {
        "version": doc.dxfversion,
        "active_layout": active_layout_name,
        "layouts": [],
        "entity_counts": {},
        "layer_counts": {},
        "total_entities": 0,
        "header_extents": {
            "$EXTMIN": doc.header.get("$EXTMIN"),
            "$EXTMAX": doc.header.get("$EXTMAX"),
        },
        "modelspace_entities": [],
    }

    for name in doc.layout_names():
        layout = doc.modelspace() if name == "Model" else doc.layout(name)
        entry = {
            "name": name,
            "entity_count": 0,
            "layer_counts": {},
            "bbox": bbox_summary(layout),
            "entities": [],
        }
        for e in layout:
            entry["entity_count"] += 1
            summary["total_entities"] += 1
            t = e.dxftype()
            summary["entity_counts"][t] = summary["entity_counts"].get(t, 0) + 1
            layer = getattr(e.dxf, "layer", None) or "0"
            entry["layer_counts"][layer] = entry["layer_counts"].get(layer, 0) + 1
            summary["layer_counts"][layer] = summary["layer_counts"].get(layer, 0) + 1
            details = entity_details_for(e)
            entry["entities"].append(details)
            if name == "Model":
                summary["modelspace_entities"].append(details)
        summary["layouts"].append(entry)

    summary["modelspace_bbox"] = bbox_summary(doc.modelspace())
    return summary


def print_dxf_summary(summary, label="DXF summary"):
    print(f"{label}:")
    print(f"  version: {summary['version']}")
    print(f"  layouts: {', '.join(l['name'] for l in summary['layouts']) or 'none'}")
    print(f"  active layout: {summary['active_layout']}")
    print(f"  total entities: {summary['total_entities']}")
    print(f"  layers: {len(summary['layer_counts'])}")
    if summary['layer_counts']:
        layer_items = sorted(summary['layer_counts'].items())
        print("  layer counts:")
        for layer, count in layer_items:
            print(f"    - {layer}: {count}")
    if summary['entity_counts']:
        type_items = sorted(summary['entity_counts'].items())
        print("  entity types:")
        for etype, count in type_items:
            print(f"    - {etype}: {count}")
    ms_bbox = summary.get('modelspace_bbox', {})
    if ms_bbox.get('bbox_min') is not None:
        minv = ms_bbox['bbox_min']
        maxv = ms_bbox['bbox_max']
        size = ms_bbox['size']
        print(f"  modelspace bbox: min={minv}  max={maxv}  size={size}")
    if summary.get('header_extents', {}).get('$EXTMIN') is not None:
        print(f"  header $EXTMIN: {summary['header_extents']['$EXTMIN']}")
    if summary.get('header_extents', {}).get('$EXTMAX') is not None:
        print(f"  header $EXTMAX: {summary['header_extents']['$EXTMAX']}")
    for entry in summary['layouts']:
        bboxd = entry.get('bbox', {})
        if bboxd.get('bbox_min') is not None:
            print(f"  layout {entry['name']} bbox: min={bboxd['bbox_min']}  max={bboxd['bbox_max']}  size={bboxd['size']}")
    if summary.get('modelspace_entities'):
        print("  modelspace entities (sample):")
        for ent in summary['modelspace_entities'][:10]:
            print(f"    - {ent}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check"); c.add_argument("files", nargs="+"); c.add_argument("--json", action="store_true")
    c.add_argument("--near-dups", dest="near_dups", type=float, default=0.5, metavar="DIST",
                   help="report LINEs that repeat another LINE within DIST drawing units, i.e. what "
                        "'fix --near-dups DIST' would remove (default 0.5; 0 turns this check off)")
    f = sub.add_parser("fix"); f.add_argument("file"); f.add_argument("-o", "--out")
    f.add_argument("--splines", choices=["keep", "arcs", "flatten"], default="arcs")
    f.add_argument("--tol", type=float, default=0.01)
    f.add_argument("--near-dups", dest="near_dups", type=float, default=None, metavar="DIST",
                   help="also remove LINEs that repeat another LINE within DIST drawing units, e.g. an outline "
                        "drawn twice 0.25 mm apart (off unless given; try 0.5)")
    f.add_argument("--json", action="store_true")
    for p in (c, f):  # --near-gap: old name of --near-dups, still accepted but not shown in --help
        p.add_argument("--near-gap", dest="near_dups", type=float, default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    v = sub.add_parser("verify"); v.add_argument("file");
    v.add_argument("--compare", help="Optional second file to compare versus the source")
    v.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if a.cmd == "check":
        results = []
        bad = 0
        for p in iter_dxf_files(a.files):
            doc = ezdxf.readfile(str(p))
            summary = dxf_summary(doc)
            if not a.json:
                print_dxf_summary(summary, f"check file: {p}")
            probs = check(str(p), a.near_dups)
            entry = {"file": str(p), "problems": probs, "summary": summary}
            results.append(entry)
            bad += bool(probs)
            if not a.json:
                print(f"{'PROBLEM' if probs else 'ok     '}  {p}")
                for s in probs:
                    print(f"          - {s}")
        if a.json:
            print(json.dumps(results, indent=2))
        sys.exit(1 if bad else 0)
    elif a.cmd == "verify":
        src = Path(a.file)
        doc = ezdxf.readfile(str(src))
        info = verify(str(src))
        summary = dxf_summary(doc)
        if not a.json:
            print_dxf_summary(summary, f"verify file: {src}")
        payload = {
            "file": str(src),
            "version": info["version"],
            "entity_counts": dict(sorted(info["entity_counts"].items())),
            "bbox_min": info["bbox_min"],
            "bbox_max": info["bbox_max"],
            "closed_contours": info["closed_contours"],
            "total_closed_area": info["total_closed_area"],
            "summary": summary,
        }
        if a.compare:
            cmp = verify(a.compare)
            payload["compare_file"] = a.compare
            payload["compare_version"] = cmp["version"]
            payload["compare_entity_counts"] = dict(sorted(cmp["entity_counts"].items()))
            payload["compare_bbox_min"] = cmp["bbox_min"]
            payload["compare_bbox_max"] = cmp["bbox_max"]
            payload["area_delta"] = cmp["total_closed_area"] - info["total_closed_area"]
        if a.json:
            print(json.dumps(payload, indent=2))
            return
        print(f"file: {src}")
        print(f"version: {info['version']}")
        print(f"entity_counts: {dict(sorted(info['entity_counts'].items()))}")
        print(f"bbox_min: {info['bbox_min']}")
        print(f"bbox_max: {info['bbox_max']}")
        print(f"closed_contours: {info['closed_contours']}")
        print(f"total_closed_area: {info['total_closed_area']}")
        if a.compare:
            cmp = verify(a.compare)
            print("--- compare ---")
            print(f"compare_file: {a.compare}")
            print(f"compare_version: {cmp['version']}")
            print(f"compare_entity_counts: {dict(sorted(cmp['entity_counts'].items()))}")
            print(f"compare_bbox_min: {cmp['bbox_min']}")
            print(f"compare_bbox_max: {cmp['bbox_max']}")
            print(f"area_delta: {cmp['total_closed_area'] - info['total_closed_area']}")
    else:
        src = Path(a.file)
        out = a.out or str(src.with_name(src.stem + "_fixed.dxf"))
        doc = ezdxf.readfile(str(src))
        summary_before = dxf_summary(doc)
        if not a.json:
            print_dxf_summary(summary_before, f"fix input: {src}")
        box, near_stats = fix(a.file, out, a.splines, a.tol, a.near_dups)
        fixed_doc = ezdxf.readfile(out)
        summary_after = dxf_summary(fixed_doc)
        if a.json:
            print(json.dumps({
                "source": str(src),
                "output": out,
                "near_duplicates": near_stats,
                "bbox_min": (box.extmin.x, box.extmin.y, box.extmin.z),
                "bbox_max": (box.extmax.x, box.extmax.y, box.extmax.z),
                "input_summary": summary_before,
                "output_summary": summary_after,
            }, indent=2))
        else:
            print_dxf_summary(summary_after, f"fix output: {out}")
            if near_stats is not None:
                print(f"near-duplicate lines (within {a.near_dups}): "
                      + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in near_stats.items()))
            print(f"wrote {out}  extents {box.extmin.xy} .. {box.extmax.xy}")


if __name__ == "__main__":
    main()
