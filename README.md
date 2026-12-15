# DXF Check / Fix Tool

A DXF validation and cleanup tool for customer CNC/laser files, built around ezdxf and focused on spline/rational-curve issues.

## Install

From this project directory:

    python3 -m pip install .

This installs the `dxf-check-fix` command.

## Usage

Check one file or a whole folder:

    dxf-check-fix check drawing.dxf
    dxf-check-fix check my_folder --json

Verify geometry summary:

    dxf-check-fix verify drawing.dxf --json

Fix a file while converting true splines into arcs/circles/lines:

    dxf-check-fix fix drawing.dxf -o fixed.dxf --splines arcs

Flatten non-arc splines instead:

    dxf-check-fix fix drawing.dxf -o fixed.dxf --splines flatten

Also remove near-duplicate lines (off unless you ask for it):

    dxf-check-fix fix drawing.dxf -o fixed.dxf --near-dups 0.5

`fix` always removes exact duplicate lines. `--near-dups DIST` also removes lines that repeat another
line within `DIST` drawing units, for example an outline drawn a second time 0.25 mm outside the first
(common in Illustrator exports), or a short line lying on top of a longer one. For two complete copies
of an outline, it keeps the inner one. Short joiner lines left hanging are removed too. A removal is only
made if every shape stays closed, so narrow slots and fine lettering are left alone. Use it on cut files,
not on presentation drawings with 3D views or title blocks, where close parallel edges are intended.
`check` reports what `--near-dups` would remove (`--near-gap DIST`, default 0.5; `--near-gap 0` turns that off).

The tool reports common import problems such as:

- unset or stale DXF extents
- rational or degree-1 splines
- duplicate lines, near-duplicate (offset) outlines and bad 3D polylines
- zero-scale inserts / zero-length extrusion
- blocks and viewport mismatch issues that make files open empty in some CAM software

## Notes

- The original file is never overwritten.
- The output keeps the original DXF version unless you explicitly save to a new file.
- Customer DXF files are intentionally kept local and ignored by Git.
