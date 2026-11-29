"""Render pixel-art sprites written as character grids.

  python3 -I render_roo.py one   <sprite.json> <out.html>   preview of one sprite
  python3 -I render_roo.py sheet <dir> <out.html>           all roo-*.json in a folder
  python3 -I render_roo.py check <sprite.json>              validate only

Sprite JSON:
  {"name": "...", "w": 48, "h": 40, "ledge": 34,
   "palette": {"#": "#1a1410", "a": "#c9a27a"},     one character per colour; "." is transparent
   "paletteDark": {"#": "#0d0b0a"},                 optional overrides for the dark theme
   "rows": ["....", "....", ...]}                   exactly h strings of exactly w characters
"""
import glob
import html
import json
import os
import sys


def load(path):
    s = json.load(open(path, encoding="utf-8"))
    problems = []
    w, h = s.get("w"), s.get("h")
    rows = s.get("rows", [])
    if len(rows) != h:
        problems.append(f"expected {h} rows, found {len(rows)}")
    for i, r in enumerate(rows):
        if len(r) != w:
            problems.append(f"row {i} has {len(r)} characters, expected {w}")
        for ch in set(r):
            if ch != "." and ch not in s.get("palette", {}):
                problems.append(f"row {i} uses '{ch}', which is not in the palette")
    return s, problems


def svg(s, scale, dark=False, cls=""):
    pal = dict(s["palette"])
    if dark:
        pal.update(s.get("paletteDark", {}))
    out = [f'<svg class="{cls}" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {s["w"]} {s["h"]}" '
           f'width="{s["w"] * scale}" height="{s["h"] * scale}" shape-rendering="crispEdges">']
    for y, row in enumerate(s["rows"]):
        x = 0
        while x < len(row):
            ch = row[x]
            run = 1
            while x + run < len(row) and row[x + run] == ch:
                run += 1
            if ch != "." and ch in pal:
                out.append(f'<rect x="{x}" y="{y}" width="{run}" height="1" fill="{pal[ch]}"></rect>')
            x += run
    out.append("</svg>")
    return "".join(out)


CSS = """
body{margin:0;padding:24px;font:14px system-ui;background:#888;color:#111}
h2{margin:24px 0 8px;font-size:15px}
.row{display:flex;gap:24px;flex-wrap:wrap;align-items:flex-start}
.tile{padding:24px;border-radius:12px}
.light{background:#f8f5ef;color:#5c5347}.dark{background:#161412;color:#aba193}
.ctx{position:relative;width:420px;padding:24px}
.ctx .box{height:90px;border-radius:6px 6px 14px 14px;border:1px solid rgba(45,36,26,.13);background:#fdfbf7}
.dark .box{background:#221f1b;border-color:rgba(238,228,212,.1)}
.ctx svg{position:relative;display:block;margin-left:auto;margin-right:40px;z-index:2}
"""


def block(s, problems):
    name = html.escape(s.get("name", "?"))
    parts = [f"<h2>{name} — {s['w']}×{s['h']}, {len(s['palette'])} colours</h2>"]
    if problems:
        parts.append("<pre style='color:#b00;background:#fff;padding:8px'>" + html.escape("\n".join(problems)) + "</pre>")
        return "".join(parts)
    ledge = s.get("ledge", s["h"])
    scale = 4
    drop = (s["h"] - ledge) * scale
    parts.append('<div class="row">')
    for dark in (False, True):
        theme = "dark" if dark else "light"
        parts.append(f'<div class="tile {theme}">{svg(s, 12, dark)}</div>')
    parts.append("</div><div class='row' style='margin-top:16px'>")
    for dark in (False, True):
        theme = "dark" if dark else "light"
        parts.append(f'<div class="tile ctx {theme}">'
                     f'<div style="margin-bottom:-{drop}px">{svg(s, scale, dark)}</div>'
                     f'<div class="box"></div></div>')
    parts.append("</div>")
    return "".join(parts)


def page(blocks):
    return f"<!doctype html><html><head><meta charset='utf-8'><style>{CSS}</style></head><body>{''.join(blocks)}</body></html>"


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "check":
        s, problems = load(sys.argv[2])
        print("\n".join(problems) if problems else "ok")
        sys.exit(1 if problems else 0)
    if mode == "one":
        s, problems = load(sys.argv[2])
        open(sys.argv[3], "w", encoding="utf-8").write(page([block(s, problems)]))
        print("\n".join(problems) if problems else "ok")
    if mode == "sheet":
        blocks = []
        for p in sorted(glob.glob(os.path.join(sys.argv[2], "roo-*.json"))):
            s, problems = load(p)
            blocks.append(block(s, problems))
        open(sys.argv[3], "w", encoding="utf-8").write(page(blocks))
        print(len(blocks), "sprites")
