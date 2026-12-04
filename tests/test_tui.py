"""The terminal page ships as one built file (freehands/tui/freehands-tui.mjs). Its sources are in tui/; whoever
changes them runs `npm run build` there and commits the result. This checks the committed build was made from
the sources in this checkout, and that the bundle loads nothing from the network or from tui/node_modules."""

from __future__ import annotations

import hashlib
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TUI = os.path.join(ROOT, "tui")
BUILT = os.path.join(ROOT, "freehands", "tui", "freehands-tui.mjs")
SOURCES = ["src", "package.json", "package-lock.json", "build.mjs"]  # as in tui/build.mjs


def files(path: str) -> list[str]:
    if os.path.isfile(path):
        return [path]
    return [f for name in sorted(os.listdir(path)) for f in files(os.path.join(path, name))]


def source_hash() -> str:
    h = hashlib.sha256()
    for entry in SOURCES:
        for f in files(os.path.join(TUI, entry)):
            h.update(os.path.relpath(f, TUI).replace(os.sep, "/").encode())
            h.update(b"\0")
            with open(f, "rb") as fh:
                h.update(fh.read())
            h.update(b"\0")
    return h.hexdigest()


class Build(unittest.TestCase):
    def setUp(self):
        with open(BUILT, encoding="utf-8") as f:
            self.bundle = f.read()

    def test_the_committed_build_was_made_from_the_sources_in_this_checkout(self):
        stamp = re.search(r"^// sources: ([0-9a-f]{64})$", self.bundle, re.M)
        self.assertIsNotNone(stamp, "the build carries no sources stamp")
        self.assertEqual(stamp.group(1), source_hash(),
                         "tui/ changed since the last build: run `npm run build` in tui/ and commit freehands/tui/")

    def test_it_imports_only_node_itself(self):
        imported = set(re.findall(r'^import .*? from "([^"]+)";?$', self.bundle, re.M))
        self.assertTrue(imported)
        self.assertEqual({m for m in imported if not m.startswith("node:") and m != "events"}, set(),
                         "everything else is bundled: nobody who runs FreeHands needs npm")

    def test_the_licences_of_what_it_bundles_ship_with_it(self):
        with open(os.path.join(ROOT, "freehands", "tui", "THIRD_PARTY.txt"), encoding="utf-8") as f:
            notice = f.read()
        for name in ("@earendil-works/pi-tui", "marked", "marked-cjk-friendly", "get-east-asian-width"):
            self.assertIn(f"\n{name} ", notice)
        self.assertEqual(notice.count("Permission is hereby granted"), 4)


if __name__ == "__main__":
    unittest.main()
