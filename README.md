# DXF Check / Fix Tool

A command-line tool that checks DXF files for problems that make CAD/CAM, CNC and laser programs drop
or distort geometry, and fixes them. It is aimed at files that come from design programs such as
Adobe Illustrator, which often look fine on screen but import badly: missing curves, parts in the
wrong place, faceted circles, or lines cut twice.

Built on [ezdxf](https://ezdxf.mozman.at/).

## Install

You need Python 3.9 or newer. From this project folder:

    python3 -m pip install .

This installs the `dxf-check-fix` command. You can also run the script directly without installing:
`python3 dxf_check_fix.py ...` (it needs `ezdxf` and `numpy`).

## Browser app (preview)

`web/` is a version that runs entirely in a web browser, with nothing to install. Open a DXF (or drop it
on the page) and it is checked and fixed inside the browser tab; the file is never uploaded anywhere.
It shows the drawing before and after, highlights what `fix` removed (red) and added (green), lists the
problems found, and lets you download the fixed file. Drag to pan, scroll to zoom, double-click to fit.

It runs this same Python tool in the browser using [Pyodide](https://pyodide.org). The first visit
downloads about 11 MB (Python and its libraries), which the browser then caches. Expect roughly half
the speed of normal Python: a few seconds for a typical cut file, around 8 s for 10,000 lines.

To try it on your own computer, run this from the project folder and open http://127.0.0.1:8765/web/

    python3 -m http.server 8765 --bind 127.0.0.1

It can also be published for free with GitHub Pages (Settings → Pages → deploy from the `main`
branch), and is then at `https://<user>.github.io/<repo>/web/`.

## Quick start

    dxf-check-fix check drawing.dxf            # what is wrong with it?
    dxf-check-fix fix drawing.dxf              # writes drawing_fixed.dxf next to it
    dxf-check-fix verify drawing.dxf --compare drawing_fixed.dxf   # did anything go missing?

The original file is never changed.

## Commands

### `check`: find problems, change nothing

    dxf-check-fix check drawing.dxf
    dxf-check-fix check incoming_folder

Prints a summary of each file (DXF version, layers, entity types, size) followed by `ok` or `PROBLEM`
and a list of what it found. A folder is searched for `.dxf` files, including sub-folders. The exit code
is 1 if any file has a problem, so you can use it in a batch script.

What it looks for:

| Problem | Why it matters |
|---|---|
| Header extents never set | Programs that trust the header think the drawing is empty or zoom to the wrong place. |
| Geometry inside blocks (INSERT) | Some importers ignore or misplace block references, so whole parts go missing. |
| Splines (curves), especially weighted ("rational") or straight (degree-1) ones | Many CAM programs skip splines or draw them wrongly. |
| Splines marked "closed" but not periodic | Importers disagree on how to read them. |
| Exact duplicate lines, arcs and circles | The machine cuts the same path twice. |
| Near-duplicate lines (see `--near-dups`) | An outline drawn twice slightly apart: cut twice, or a sliver of material. |
| 3D polylines with only two points | Some programs drop them. |
| Zero scale on a block, zero-length extrusion | Geometry collapses or vanishes in some programs. |
| Text, dimensions, hatches, solids | Usually dropped by CNC importers; check nothing important relies on them. |
| Saved view far away from the geometry | The file opens looking at empty space. |
| Geometry outside the sheet outline | If the largest closed polyline is a sheet rectangle, parts sticking out of it by more than 1% are reported. |

Options:

- `--near-dups DIST` (default `0.5`): also report lines that repeat another line within `DIST`
  drawing units (usually mm), and say how many `fix --near-dups DIST` would remove. It's the same
  option as on `fix`, but `check` only reports. Use `--near-dups 0` to skip this check, for example on large presentation drawings where it is just noise.
- `--json`: machine-readable output instead of text.

### `fix`: write a cleaned copy

    dxf-check-fix fix drawing.dxf -o cleaned.dxf

Writes a new file (default: `<name>_fixed.dxf` next to the original) in the same DXF version as the
original. It always:

- explodes blocks so every part is plain geometry in modelspace;
- converts splines as chosen with `--splines` (below);
- turns two-point 3D polylines into ordinary lines;
- repairs zero-length extrusion vectors and a zero Z scale on blocks;
- removes exact duplicate lines, arcs and circles on the same layer;
- recalculates the drawing extents and saves the view zoomed to the geometry.

Options:

- **`--splines arcs|flatten|keep`** (default `arcs`): what to do with curves stored as splines.
  - `arcs`: replaces splines that are really straight lines, arcs or circles with true LINE, ARC and
    CIRCLE entities. Any spline that isn't one of those (a freeform curve) is turned into a polyline
    instead. This gives the cleanest result in most CAM programs and is the right choice for most files.
  - `flatten`: turns every spline into a polyline of short straight segments, even when it is a perfect
    circle. Use it only if your program can't handle arcs either, or you want every curve treated the
    same way. Circles become faceted.
  - `keep`: leaves splines as splines, only clearing their "closed" flag, which confuses some importers.
    Use it when your program reads splines fine and you only want the other fixes.
- **`--tol TOL`** (default `0.01`, drawing units): how closely the result must follow the original
  curve. It is the maximum error when splines are turned into polylines, and how far a spline may
  stray from a perfect arc and still be converted to one. Smaller values mean more polyline segments.
  The default suits mm drawings; you rarely need to change it.
- **`--near-dups DIST`** (off unless given; `0.5` is a good start for mm drawings): also removes lines
  that repeat another line within `DIST`, such as an outline drawn a second time 0.25 mm outside the
  first (common in Illustrator exports), or a short line lying on top of a longer one.
  - If two complete copies of an outline exist, the inner one is kept. Short joining lines left
    hanging are removed too.
  - A removal is only made if every shape stays closed, so narrow slots and fine lettering are left
    alone. Anything it isn't sure about is left in place and counted as "skipped".
  - **Use it** on cut files when `check` reports near-duplicate lines, or you can see doubled outlines.
  - **Don't use it** on presentation drawings (3D views, title blocks, dimensioned sheets), where close
    parallel lines are intended, or when two parts are deliberately drawn less than `DIST` apart.
  - Set `DIST` just above the gap you want to remove, and well below the narrowest real feature.
- `--json`: machine-readable report of the input and output.

### `verify`: compare before and after

    dxf-check-fix verify drawing.dxf --compare drawing_fixed.dxf

Prints the DXF version, entity counts (including inside blocks), the overall bounding box, and the
number and total area of closed shapes. With `--compare`, it prints the same for the second file and
the difference in area. Use it after `fix` as a quick sanity check that nothing has moved or gone missing.
The area only counts closed polylines and closed splines, not shapes built from separate lines, arcs or
circles, so a change in area after `--splines arcs` is expected.

Options: `--compare FILE`, `--json`.

## Typical workflow

1. `check` the incoming file or folder.
2. If it reports problems, `fix` it. Add `--near-dups 0.5` only if doubled outlines were reported.
3. `verify --compare` the original against the fixed file, then open the fixed file in your CAM program.

## Notes

- Units are whatever the drawing uses (`DIST` and `TOL` are in drawing units, usually mm).
- The original file is never overwritten.
- `fix` keeps the original DXF version.
