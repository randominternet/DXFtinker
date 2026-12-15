"""Glue between the browser page and dxf_check_fix.py, run inside Pyodide.

run() checks and fixes one DXF held in memory and returns JSON with the problems found, what fix changed,
timings, and the drawing before and after as flattened polylines for the preview. The file never leaves
the browser.
"""
import json
import math
import time
from collections import Counter

import ezdxf
from ezdxf import bbox, disassemble

import dxf_check_fix as dcf

IN_PATH = "/tmp/input.dxf"
OUT_PATH = "/tmp/output_fixed.dxf"
KEY_DIGITS = 3  # geometry matching resolution for the before/after diff (0.001 drawing units)


def _flat_distance(doc):
    """Curve flattening distance for the preview: fine enough to look smooth at any sensible zoom."""
    try:
        box = bbox.extents(doc.modelspace(), fast=True)
        if box.has_data:
            return max(math.hypot(box.size.x, box.size.y) / 20000.0, 1e-4)
    except Exception:
        pass
    return 0.01


def _polylines(doc, flat):
    """Everything visible in modelspace (blocks resolved) as polylines: list of (layer, [(x, y), ...])."""
    out = []
    for prim in disassemble.to_primitives(disassemble.recursive_decompose(doc.modelspace()), flat):
        if prim.is_empty:
            continue
        layer = getattr(prim.entity.dxf, "layer", "0") if prim.entity is not None else "0"
        if prim.path is not None:
            for sub in prim.path.sub_paths():
                pts = [(v.x, v.y) for v in sub.flattening(flat)]
                if len(pts) >= 2:
                    out.append((layer, pts))
        elif prim.mesh is not None:
            verts = prim.mesh.vertices
            for face in prim.mesh.faces:
                pts = [(verts[i].x, verts[i].y) for i in face]
                out.append((layer, pts + pts[:1]))
    return out


def _key(pts):
    fwd = tuple((round(x, KEY_DIGITS), round(y, KEY_DIGITS)) for x, y in pts)
    return min(fwd, fwd[::-1])


def _diff(before, after):
    """Split polylines into unchanged / removed / added by matching geometry (as a multiset).

    A removed piece identical to one that is still there (an exact duplicate) goes into `duplicates`
    instead of `removed`, because it looks the same as the kept copy and would only hide it.
    """
    after_keys = Counter(_key(p) for _, p in after)
    after_left = Counter(after_keys)
    unchanged, removed, duplicates = [], [], []
    for item in before:
        k = _key(item[1])
        if after_left[k] > 0:
            after_left[k] -= 1
            unchanged.append(item)
        elif after_keys[k] > 0:
            duplicates.append(item)
        else:
            removed.append(item)
    before_left = Counter(_key(p) for _, p in before)
    added = []
    for item in after:
        k = _key(item[1])
        if before_left[k] > 0:
            before_left[k] -= 1
        else:
            added.append(item)
    return unchanged, removed, duplicates, added


def _pack(items):
    """Polylines as flat coordinate lists, rounded to keep the JSON small."""
    return [[round(c, 4) for xy in pts for c in xy] for _, pts in items]


def run(data=None, splines="arcs", tol=0.01, near_dups=0.5, apply_near_dups=False):
    """Check and fix the DXF in `data` (bytes), or the one already written to IN_PATH when data is None."""
    timings = {}
    t = time.perf_counter()
    if data is not None:
        with open(IN_PATH, "wb") as fh:
            fh.write(bytes(data))

    try:
        before_doc = ezdxf.readfile(IN_PATH)
    except Exception as exc:
        return json.dumps({"error": f"This file can't be read as a DXF: {exc}"})
    timings["read"] = time.perf_counter() - t

    t = time.perf_counter()
    problems = dcf.check(IN_PATH, near_dups or 0)
    timings["check"] = time.perf_counter() - t

    t = time.perf_counter()
    try:
        box, near_stats = dcf.fix(IN_PATH, OUT_PATH, splines, tol, near_dups if apply_near_dups else None)
    except Exception as exc:
        return json.dumps({"error": f"fix failed on this file: {exc}", "problems": problems})
    timings["fix"] = time.perf_counter() - t

    t = time.perf_counter()
    after_doc = ezdxf.readfile(OUT_PATH)
    flat = _flat_distance(before_doc)
    before = _polylines(before_doc, flat)
    after = _polylines(after_doc, flat)
    unchanged, removed, duplicates, added = _diff(before, after)
    timings["preview"] = time.perf_counter() - t

    before_types = Counter(e.dxftype() for _, e in dcf.iter_all_entities(before_doc))
    after_types = Counter(e.dxftype() for e in after_doc.modelspace())
    return json.dumps({
        "version": before_doc.dxfversion,
        "units": before_doc.header.get("$INSUNITS", 0),
        "problems": problems,
        "near_stats": near_stats,
        "before_types": dict(sorted(before_types.items())),
        "after_types": dict(sorted(after_types.items())),
        "bbox": [box.extmin.x, box.extmin.y, box.extmax.x, box.extmax.y] if box.has_data else None,
        "unchanged": _pack(unchanged),
        "removed": _pack(removed),
        "added": _pack(added),
        "counts": {"unchanged": len(unchanged), "removed": len(removed), "duplicates": len(duplicates),
                   "added": len(added)},
        "timings": {k: round(v, 3) for k, v in timings.items()},
    })


def fixed_bytes():
    with open(OUT_PATH, "rb") as fh:
        return fh.read()
