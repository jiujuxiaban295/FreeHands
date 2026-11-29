"""Check and preview pixel-art animations written as character-grid frames.

  python3 -I roo_anim.py check   <anim.json>             validate, and report what each frame changes
  python3 -I roo_anim.py preview <anim.json> <out.html>  frame strip + change map + live playback
  python3 -I roo_anim.py sheet   <dir> <out.html>        every anim-*.json in a folder, playing

Animation JSON (next to the base sprite it animates):
  {"name": "typing", "base": "roo-base.json", "loop": true,
   "frames": [{"ms": 110, "rows": ["...", ...]}, ...]}
Every frame is a full grid with the base sprite's size and palette characters ("." = transparent).
"""
import glob
import html
import json
import os
import sys


def load_base(path):
    s = json.load(open(path, encoding="utf-8"))
    assert len(s["rows"]) == s["h"] and all(len(r) == s["w"] for r in s["rows"]), "base sprite is malformed"
    return s


def load_anim(path):
    """Frames are written as row overrides on top of the base sprite:
       {"ms": 110, "set": {"21": "<48 chars>", "22": "<48 chars>"}}            rows not listed stay as in the base
       {"ms": 110, "like": 0, "set": {...}}                                     start from frame 0's result instead
    (a frame may also carry a full "rows" list). Returns the animation with every frame expanded to "rows"."""
    a = json.load(open(path, encoding="utf-8"))
    base = load_base(os.path.join(os.path.dirname(os.path.abspath(path)), a["base"]))
    problems = []
    frames = a.get("frames", [])
    if not frames:
        problems.append("no frames")
    allowed = set(base["palette"]) | set(a.get("extraPalette", {})) | {"."}
    for i, f in enumerate(frames):
        if not isinstance(f.get("ms"), (int, float)) or f["ms"] < 30:
            problems.append(f"frame {i}: 'ms' must be a number >= 30")
        if "rows" in f:
            rows = list(f["rows"])
        else:
            like = f.get("like")
            if like is not None and not (isinstance(like, int) and 0 <= like < i):
                problems.append(f"frame {i}: 'like' must be the index of an EARLIER frame")
                like = None
            rows = list(frames[like]["rows"]) if like is not None else list(base["rows"])
            for key, row in f.get("set", {}).items():
                if not key.isdigit() or int(key) >= base["h"]:
                    problems.append(f"frame {i}: bad row index '{key}'")
                    continue
                rows[int(key)] = row
        if len(rows) != base["h"]:
            problems.append(f"frame {i}: expected {base['h']} rows, found {len(rows)}")
        for y, r in enumerate(rows):
            if len(r) != base["w"]:
                problems.append(f"frame {i} row {y}: {len(r)} characters, expected {base['w']}")
            bad = set(r) - allowed
            if bad:
                problems.append(f"frame {i} row {y}: characters not in the palette: {''.join(sorted(bad))}")
        f["rows"] = rows
    return a, base, problems


def diff(rows_a, rows_b):
    pts = [(x, y) for y, (ra, rb) in enumerate(zip(rows_a, rows_b)) for x, (ca, cb) in enumerate(zip(ra, rb)) if ca != cb]
    if not pts:
        return 0, None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return len(pts), (min(xs), min(ys), max(xs), max(ys))


def report(a, base):
    lines = []
    total = sum(f["ms"] for f in a["frames"])
    lines.append(f"{a['name']}: {len(a['frames'])} frames, {total} ms per cycle, loop={a.get('loop', True)}")
    prev = a["frames"][-1]["rows"] if a.get("loop", True) else None
    for i, f in enumerate(a["frames"]):
        n, box = diff(base["rows"], f["rows"])
        line = f"  frame {i} ({f['ms']} ms): {n} px differ from the base"
        if box:
            line += f", inside x {box[0]}..{box[2]}, y {box[1]}..{box[3]}"
        if prev is not None:
            m, _ = diff(prev, f["rows"])
            line += f"; {m} px differ from the frame before"
        lines.append(line)
        prev = f["rows"]
    return "\n".join(lines)


def palette(a, base, dark):
    pal = dict(base["palette"])
    pal.update(a.get("extraPalette", {}) if a else {})
    if dark:
        pal.update(base.get("paletteDark", {}))
        pal.update(a.get("extraPaletteDark", {}) if a else {})
    return pal


def paths(rows, pal, mark=None):
    """One <path> per colour: far fewer nodes than one rect per run."""
    by = {}
    for y, row in enumerate(rows):
        x = 0
        while x < len(row):
            ch = row[x]
            run = 1
            while x + run < len(row) and row[x + run] == ch:
                run += 1
            if ch != "." and ch in pal:
                by.setdefault(ch, []).append(f"M{x} {y}h{run}v1h-{run}z")
            x += run
    return "".join(f'<path fill="{pal[ch]}" d="{"".join(d)}"></path>' for ch, d in by.items())


def still(rows, pal, w, h, scale, extra=""):
    return (f'<svg viewBox="0 0 {w} {h}" width="{w * scale}" height="{h * scale}" shape-rendering="crispEdges" '
            f'style="display:block">{paths(rows, pal)}{extra}</svg>')


def change_map(base_rows, rows, w, h, scale):
    d = []
    for y, (ra, rb) in enumerate(zip(base_rows, rows)):
        for x, (ca, cb) in enumerate(zip(ra, rb)):
            if ca != cb:
                d.append(f"M{x} {y}h1v1h-1z")
    return f'<path fill="#ff3b30" fill-opacity=".55" d="{"".join(d)}"></path>' if d else ""


def player(a, base, scale, dark, uid):
    """All frames stacked in one svg; CSS shows one at a time."""
    pal = palette(a, base, dark)
    w, h = base["w"], base["h"]
    total = sum(f["ms"] for f in a["frames"])
    css, groups, t = [], [], 0
    loop = "infinite" if a.get("loop", True) else "1 forwards"
    last = len(a["frames"]) - 1
    for i, f in enumerate(a["frames"]):
        start, end = 100 * t / total, 100 * (t + f["ms"]) / total
        t += f["ms"]
        name = f"{uid}-{i}"
        keys = []
        if start > 0:
            keys.append("0%{visibility:hidden}")
        keys.append(f"{start:.3f}%{{visibility:visible}}")
        if end < 100:
            keys.append(f"{end:.3f}%{{visibility:hidden}}")
            keys.append("100%{visibility:hidden}" if (a.get("loop", True) or i != last) else "100%{visibility:visible}")
        else:
            keys.append("100%{visibility:visible}")
        css.append(f"@keyframes {name}{{{' '.join(keys)} }}")
        css.append(f".{name}{{visibility:hidden;animation:{name} {total}ms step-end {loop}}}")
        groups.append(f'<g class="{name}">{paths(f["rows"], pal)}</g>')
    svg = (f'<svg viewBox="0 0 {w} {h}" width="{w * scale}" height="{h * scale}" shape-rendering="crispEdges" '
           f'style="display:block">{"".join(groups)}</svg>')
    return "\n".join(css), svg


PAGE_CSS = """
body{margin:0;padding:24px;font:13px system-ui;background:#777;color:#111}
h2{margin:28px 0 8px;font-size:15px}
pre{background:#fff;padding:8px 10px;margin:0 0 10px;font:12px ui-monospace,Menlo,monospace;white-space:pre-wrap}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:flex-start;margin-bottom:10px}
.cell{padding:8px;border-radius:8px;font:11px ui-monospace,Menlo,monospace}
.dk{background:#161412;color:#aba193}.lt{background:#f8f5ef;color:#5c5347}
.ctx{position:relative;width:330px;padding:16px}
.ctx .box{height:70px;border-radius:6px 6px 14px 14px;border:1px solid rgba(45,36,26,.13);background:#fdfbf7}
.dk .box{background:#221f1b;border-color:rgba(238,228,212,.1)}
.ctx svg{position:relative;margin-left:auto;margin-right:30px;z-index:2}
"""


def block(a, base, problems, uid):
    out = [f"<h2>{html.escape(a.get('name', '?'))}</h2>"]
    if problems:
        out.append("<pre style='color:#b00'>" + html.escape("\n".join(problems)) + "</pre>")
        return "", "".join(out)
    out.append("<pre>" + html.escape(report(a, base)) + "</pre>")
    w, h = base["w"], base["h"]
    for dark in (True, False):
        pal = palette(a, base, dark)
        theme = "dk" if dark else "lt"
        out.append('<div class="row">')
        for i, f in enumerate(a["frames"]):
            out.append(f'<div class="cell {theme}">{still(f["rows"], pal, w, h, 5)}<div>#{i} · {f["ms"]} ms</div></div>')
        out.append("</div>")
    out.append('<div class="row">')
    pal = palette(a, base, True)
    for i, f in enumerate(a["frames"]):
        out.append(f'<div class="cell dk">{still(f["rows"], pal, w, h, 5, change_map(base["rows"], f["rows"], w, h, 5))}'
                   f'<div>#{i} · red = differs from base</div></div>')
    out.append("</div>")
    css_all = []
    out.append('<div class="row">')
    drop = (base["h"] - base.get("ledge", base["h"])) * 4
    for dark in (True, False):
        theme = "dk" if dark else "lt"
        css, svg = player(a, base, 4, dark, f"{uid}{theme}")
        css_all.append(css)
        out.append(f'<div class="cell ctx {theme}"><div style="margin-bottom:-{drop}px">{svg}</div><div class="box"></div>playing</div>')
    out.append("</div>")
    return "\n".join(css_all), "".join(out)


def page(blocks):
    css = "\n".join(b[0] for b in blocks)
    body = "".join(b[1] for b in blocks)
    return f"<!doctype html><html><head><meta charset='utf-8'><style>{PAGE_CSS}\n{css}</style></head><body>{body}</body></html>"


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "grid":
        b = load_base(sys.argv[2])
        ruler = "".join(str(i % 10) for i in range(b["w"]))
        tens = "".join(str(i // 10) if i % 10 == 0 else " " for i in range(b["w"]))
        print("    " + tens + "\n    " + ruler)
        for i, r in enumerate(b["rows"]):
            print(f"{i:3d} {r}")
        print("palette:", b["palette"], "ledge row:", b.get("ledge"))
        sys.exit(0)
    if mode == "check":
        a, base, problems = load_anim(sys.argv[2])
        print("\n".join(problems) if problems else report(a, base))
        sys.exit(1 if problems else 0)
    if mode == "preview":
        a, base, problems = load_anim(sys.argv[2])
        open(sys.argv[3], "w", encoding="utf-8").write(page([block(a, base, problems, "p")]))
        print("\n".join(problems) if problems else report(a, base))
    if mode == "sheet":
        blocks = []
        for n, p in enumerate(sorted(glob.glob(os.path.join(sys.argv[2], "anim-*.json")))):
            a, base, problems = load_anim(p)
            blocks.append(block(a, base, problems, f"s{n}"))
        open(sys.argv[3], "w", encoding="utf-8").write(page(blocks))
        print(len(blocks), "animations")
