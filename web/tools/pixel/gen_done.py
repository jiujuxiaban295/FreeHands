"""Write the "done" animation (the kangaroo simply closes the laptop) and the "rest" loop that follows it.

usage: python3 -I gen_done.py <roo3 dir>
- anim-done.json : one-shot — paws lift off the keys, the screen swings shut, paws settle on the lid
- anim-rest.json : loop — the closed-laptop pose with the idle loop's small motions (breathing, foot, tail, blink)
"""
import json
import os
import sys

d = sys.argv[1]
base = json.load(open(os.path.join(d, "roo-base.json"), encoding="utf-8"))
BASE = [list(r) for r in base["rows"]]


def grid():
    return [row[:] for row in BASE]


def put(g, x, y, ch):
    g[y][x] = ch


def span(g, x0, x1, y, ch):
    for x in range(x0, x1 + 1):
        g[y][x] = ch


# the open screen as drawn in the base: outline on the far side, cyan lit face toward the kangaroo
OPEN_SCREEN = [(5, 17), (6, 17)] + [(x, y) for y in (18, 19, 20) for x in (5, 6)] + \
              [(x, y) for y in (21, 22, 23) for x in (6, 7)] + [(x, y) for y in (24, 25, 26) for x in (7, 8)]


def clear_screen(g):
    for x, y in OPEN_SCREEN:
        put(g, x, y, ".")


def paws_up(g, lit):
    """Paws lifted two pixels off the keyboard, wrist level with the forearm."""
    span(g, 12, 14, 22, "#")          # top edge of the paw
    put(g, 11, 23, "#")
    span(g, 12, 14, 23, "f")
    put(g, 11, 24, "#")
    span(g, 12, 14, 24, "f")
    span(g, 11, 14, 25, "#")          # underside of the paw
    span(g, 11, 13, 26, ".")          # air between the paw and the keys
    put(g, 14, 26, "#")               # closes the hoodie hem where the paw used to cover it
    put(g, 12, 23, "c" if lit else "f")


def lights_off(g):
    span(g, 13, 14, 17, "l")          # chin
    put(g, 20, 21, "h")               # chest
    put(g, 20, 22, "h")
    span(g, 16, 18, 24, "h")          # top of the forearm


def screen_upright(g):
    clear_screen(g)
    span(g, 7, 8, 17, "#")
    for y in range(18, 27):
        put(g, 7, y, "#")
        put(g, 8, y, "c")


def screen_half(g):
    clear_screen(g)
    for i in range(5):                # a 45-degree stair from the hinge toward the chin
        put(g, 8 + i, 25 - i, "c")
        put(g, 7 + i, 25 - i, "#")
    put(g, 12, 20, "#")
    put(g, 13, 20, "#")
    put(g, 13, 21, "#")
    put(g, 7, 26, "#")
    put(g, 8, 26, "k")


def closed(g):
    clear_screen(g)
    paws_up(g, lit=False)
    lights_off(g)
    span(g, 7, 10, 25, "#")           # top edge of the lid, running into the paw's underside
    put(g, 7, 26, "#")
    span(g, 8, 14, 26, "k")           # the lid itself, under the resting paw
    put(g, 18, 27, "c")               # one power light


def rows(g):
    return ["".join(r) for r in g]


f0 = grid(); paws_up(f0, lit=True)
f1 = grid(); paws_up(f1, lit=True); screen_upright(f1)
f2 = grid(); paws_up(f2, lit=False); lights_off(f2); screen_half(f2)
f3 = grid(); closed(f3)
CLOSED = rows(f3)

done = {"name": "done", "base": "roo-base.json", "loop": False, "frames": [
    {"ms": 150, "rows": rows(f0)},
    {"ms": 90, "rows": rows(f1)},
    {"ms": 90, "rows": rows(f2)},
    {"ms": 400, "rows": CLOSED},
]}
json.dump(done, open(os.path.join(d, "anim-done.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)

# rest = the closed pose, plus whatever the idle loop changes relative to the base
idle = json.load(open(os.path.join(d, "anim-idle.json"), encoding="utf-8"))
frames, clashes = [], 0
done_rows = []
for i, f in enumerate(idle["frames"]):
    src = [list(r) for r in (done_rows[f["like"]] if f.get("like") is not None else base["rows"])]
    for key, row in f.get("set", {}).items():
        src[int(key)] = list(row)
    done_rows.append(["".join(r) for r in src])
    g = [list(r) for r in CLOSED]
    for y in range(base["h"]):
        for x in range(base["w"]):
            if src[y][x] != BASE[y][x]:
                if CLOSED[y][x] != BASE[y][x]:
                    clashes += 1
                g[y][x] = src[y][x]
    frames.append({"ms": f["ms"], "rows": rows(g)})
json.dump({"name": "rest", "base": "roo-base.json", "loop": True, "frames": frames},
          open(os.path.join(d, "anim-rest.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("done: 4 frames; rest:", len(frames), "frames; pixels where the idle motion and the closed pose both differ from the base:", clashes)
