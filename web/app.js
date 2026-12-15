// DXF Check / Fix in the browser: runs dxf_check_fix.py with Pyodide and draws before / after / changes.
"use strict";

const EZDXF = "ezdxf==1.4.5";
const UNITS = { 0: "unitless", 1: "inches", 2: "feet", 4: "mm", 5: "cm", 6: "m" };
const $ = (id) => document.getElementById(id);

let py = null;          // Pyodide instance
let bridge = null;      // the bridge.py module
let fileName = null;    // name of the loaded DXF
let result = null;      // last run() result
let layers = null;      // Path2D per category
let mode = "changes";
const view = { s: 1, ox: 0, oy: 0 };   // screen = (ox + x*s, oy - y*s) in CSS pixels

// ---------- Python setup ----------
async function boot() {
  try {
    const t0 = performance.now();
    status("Loading Python in your browser…", true);
    py = await loadPyodide();
    status("Loading geometry libraries…", true);
    await py.loadPackage(["micropip", "numpy", "pyparsing", "typing-extensions", "fonttools"]);
    await py.pyimport("micropip").install(EZDXF);
    status("Loading the DXF tool…", true);
    for (const [url, name] of [["../dxf_check_fix.py", "dxf_check_fix.py"], ["bridge.py", "bridge.py"]]) {
      const res = await fetch(url, { cache: "no-cache" });
      if (!res.ok) throw new Error(`could not load ${url} (${res.status})`);
      py.FS.writeFile(`/home/pyodide/${name}`, await res.text());
    }
    bridge = py.pyimport("bridge");
    $("open").disabled = false;
    status(`Ready (loaded in ${((performance.now() - t0) / 1000).toFixed(1)} s). Open or drop a DXF file.`);
  } catch (err) {
    status(`Could not start: ${err.message || err}`);
    $("status").classList.add("err");
    console.error(err);
  }
}

function status(text, busy = false) {
  const el = $("status");
  el.textContent = text;
  el.classList.toggle("busy", busy);
}

// ---------- running the tool ----------
async function loadFile(file) {
  if (!bridge) return;
  fileName = file.name;
  py.FS.writeFile("/tmp/input.dxf", new Uint8Array(await file.arrayBuffer()));
  await run(true);
}

let runTimer = null;
function rerunSoon() {
  if (!fileName) return;
  clearTimeout(runTimer);
  runTimer = setTimeout(() => run(false), 300);
}

async function run(refit) {
  status(`Checking and fixing ${fileName}…`, true);
  $("download").disabled = true;
  await new Promise((r) => setTimeout(r, 30)); // let the status message paint before Python blocks the page
  const t0 = performance.now();
  try {
    const near = parseFloat($("near").value) || 0;
    const json = bridge.run(undefined,$("splines").value, parseFloat($("tol").value) || 0.01, near, $("nearOn").checked && near > 0);
    result = JSON.parse(json);
  } catch (err) {
    result = { error: String(err.message || err) };
    console.error(err);
  }
  const secs = (performance.now() - t0) / 1000;
  buildLayers();
  renderReport(secs);
  if (refit) fit();
  draw();
  $("drop").classList.add("hidden");
  $("download").disabled = !!result.error;
  status(result.error ? `Problem with ${fileName}` : `${fileName}: done in ${secs.toFixed(2)} s`);
}

function download() {
  const bytes = py.FS.readFile("/tmp/output_fixed.dxf");
  const blob = new Blob([bytes], { type: "application/dxf" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = fileName.replace(/\.dxf$/i, "").trimEnd() + "_fixed.dxf";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

// ---------- report panel ----------
function esc(s) {
  return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

function renderReport(secs) {
  const r = result;
  let h = "";
  if (r.error) h += `<h2>Error</h2><p class="err">${esc(r.error)}</p>`;
  if (r.problems) {
    h += "<h2>Check</h2>";
    h += r.problems.length
      ? `<ul>${r.problems.map((p) => `<li>${esc(p)}</li>`).join("")}</ul>`
      : `<p class="ok">No problems found.</p>`;
  }
  if (!r.error) {
    const c = r.counts;
    h += "<h2>What fix changed</h2><table>";
    h += `<tr><td><span class="swatch" style="background:var(--removed)"></span>removed</td><td class="n">${c.removed}</td></tr>`;
    h += `<tr><td><span class="swatch"></span>exact duplicates removed (not drawn)</td><td class="n">${c.duplicates}</td></tr>`;
    h += `<tr><td><span class="swatch" style="background:var(--added)"></span>added</td><td class="n">${c.added}</td></tr>`;
    h += `<tr><td><span class="swatch" style="background:var(--unchanged)"></span>unchanged</td><td class="n">${c.unchanged}</td></tr></table>`;
    h += `<p class="muted">Counted as drawn pieces (a polyline or curve counts as one).</p>`;
    if (r.near_stats) {
      const n = r.near_stats;
      h += `<p>Near-duplicates: ${n.offset_removed} offset copies and ${n.stubs_removed} short joiners removed, ` +
           `${n.collinear_removed} overlapping lines removed, ${n.merged} merged, ${n.skipped} skipped.</p>`;
    }
    const types = new Set([...Object.keys(r.before_types), ...Object.keys(r.after_types)]);
    h += `<h2>Entities</h2><table><tr class="muted"><td></td><td class="n">before</td><td class="n">after</td></tr>`;
    for (const t of [...types].sort()) {
      h += `<tr><td>${esc(t)}</td><td class="n">${r.before_types[t] || 0}</td><td class="n">${r.after_types[t] || 0}</td></tr>`;
    }
    h += "</table>";
    if (r.bbox) {
      const [x0, y0, x1, y1] = r.bbox;
      h += `<h2>Drawing</h2><p>${(x1 - x0).toFixed(2)} × ${(y1 - y0).toFixed(2)} ${esc(UNITS[r.units] || "drawing units")}, DXF ${esc(r.version)}</p>`;
    }
    const t = r.timings;
    h += `<h2>Timing</h2><p class="muted">read ${t.read} s · check ${t.check} s · fix ${t.fix} s · preview ${t.preview} s · total ${secs.toFixed(2)} s</p>`;
  }
  $("report").innerHTML = h;
}

// ---------- drawing ----------
function buildLayers() {
  layers = null;
  if (!result || result.error) return;
  const mk = (list) => {
    const p = new Path2D();
    for (const c of list) {
      p.moveTo(c[0], c[1]);
      for (let i = 2; i < c.length; i += 2) p.lineTo(c[i], c[i + 1]);
    }
    return p;
  };
  layers = { unchanged: mk(result.unchanged), removed: mk(result.removed), added: mk(result.added) };
}

function bounds() {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const k of ["unchanged", "removed", "added"]) {
    for (const c of result[k]) {
      for (let i = 0; i < c.length; i += 2) {
        if (c[i] < x0) x0 = c[i];
        if (c[i] > x1) x1 = c[i];
        if (c[i + 1] < y0) y0 = c[i + 1];
        if (c[i + 1] > y1) y1 = c[i + 1];
      }
    }
  }
  return x0 === Infinity ? null : [x0, y0, x1, y1];
}

function fit() {
  if (!layers) return;
  const b = bounds();
  if (!b) return;
  const cv = $("canvas");
  const w = cv.clientWidth, h = cv.clientHeight, pad = 40;
  const bw = Math.max(b[2] - b[0], 1e-9), bh = Math.max(b[3] - b[1], 1e-9);
  view.s = Math.min((w - 2 * pad) / bw, (h - 2 * pad) / bh);
  view.ox = w / 2 - ((b[0] + b[2]) / 2) * view.s;
  view.oy = h / 2 + ((b[1] + b[3]) / 2) * view.s;
  draw();
}

function draw() {
  const cv = $("canvas");
  const dpr = window.devicePixelRatio || 1;
  const w = cv.clientWidth, h = cv.clientHeight;
  if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
    cv.width = Math.round(w * dpr);
    cv.height = Math.round(h * dpr);
  }
  const ctx = cv.getContext("2d");
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, cv.width, cv.height);
  if (!layers) return;
  ctx.setTransform(dpr * view.s, 0, 0, -dpr * view.s, dpr * view.ox, dpr * view.oy);
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  const css = getComputedStyle(document.documentElement);
  const stroke = (path, color, px) => {
    ctx.strokeStyle = css.getPropertyValue(color).trim();
    ctx.lineWidth = px / view.s;
    ctx.stroke(path);
  };
  if (mode === "before") {
    stroke(layers.unchanged, "--unchanged", 1);
    stroke(layers.removed, "--unchanged", 1);
  } else if (mode === "after") {
    stroke(layers.unchanged, "--unchanged", 1);
    stroke(layers.added, "--unchanged", 1);
  } else {
    // changes: removed and added underneath, so a removed exact duplicate stays hidden under its kept copy
    stroke(layers.removed, "--removed", 2.5);
    stroke(layers.added, "--added", 2.5);
    ctx.globalAlpha = 0.55;
    stroke(layers.unchanged, "--unchanged", 1);
    ctx.globalAlpha = 1;
  }
}

// ---------- pan / zoom ----------
function setupView() {
  const cv = $("canvas");
  let drag = null;
  cv.addEventListener("pointerdown", (e) => {
    drag = { x: e.clientX, y: e.clientY, ox: view.ox, oy: view.oy };
    cv.setPointerCapture(e.pointerId);
    cv.classList.add("dragging");
  });
  cv.addEventListener("pointermove", (e) => {
    const r = cv.getBoundingClientRect();
    const mx = e.clientX - r.left, my = e.clientY - r.top;
    if (layers) $("coords").textContent = `x ${((mx - view.ox) / view.s).toFixed(3)}   y ${((view.oy - my) / view.s).toFixed(3)}`;
    if (!drag) return;
    view.ox = drag.ox + (e.clientX - drag.x);
    view.oy = drag.oy + (e.clientY - drag.y);
    draw();
  });
  const end = () => { drag = null; cv.classList.remove("dragging"); };
  cv.addEventListener("pointerup", end);
  cv.addEventListener("pointercancel", end);
  cv.addEventListener("wheel", (e) => {
    e.preventDefault();
    const r = cv.getBoundingClientRect();
    const mx = e.clientX - r.left, my = e.clientY - r.top;
    const k = Math.exp(-e.deltaY * (e.deltaMode === 1 ? 0.05 : 0.0015));
    view.ox = mx - (mx - view.ox) * k;
    view.oy = my - (my - view.oy) * k;
    view.s *= k;
    draw();
  }, { passive: false });
  cv.addEventListener("dblclick", fit);
  new ResizeObserver(draw).observe(cv);
}

// ---------- wiring ----------
function setup() {
  setupView();
  $("open").addEventListener("click", () => $("file").click());
  $("file").addEventListener("change", (e) => { if (e.target.files[0]) loadFile(e.target.files[0]); e.target.value = ""; });
  $("download").addEventListener("click", download);
  $("fit").addEventListener("click", fit);
  for (const id of ["splines", "tol", "near", "nearOn"]) $(id).addEventListener("change", rerunSoon);
  for (const b of document.querySelectorAll("#mode button")) {
    b.addEventListener("click", () => {
      mode = b.dataset.mode;
      for (const o of document.querySelectorAll("#mode button")) o.classList.toggle("on", o === b);
      draw();
    });
  }
  const stage = $("stage");
  stage.addEventListener("dragover", (e) => { e.preventDefault(); stage.classList.add("dragover"); });
  stage.addEventListener("dragleave", () => stage.classList.remove("dragover"));
  stage.addEventListener("drop", (e) => {
    e.preventDefault();
    stage.classList.remove("dragover");
    const f = e.dataTransfer.files[0];
    if (f) loadFile(f);
  });
  boot();
}

setup();
