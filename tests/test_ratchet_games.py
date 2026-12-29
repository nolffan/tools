"""Tests for the table of ratchet.py: the column *Game* and the rows of
binaries that are not scored.

    python3 -m unittest tests.test_ratchet_games          (from tools/)

No compiler and no retail file is necessary.
"""
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))


def ratchet(targets, unscored=None):
    """ratchet.py, loaded with a progress/targets.py that has `targets`."""
    cfg = types.ModuleType("targets")
    cfg.TARGETS, cfg.LIBS, cfg.SHIPPED_ENV = targets, [], None
    if unscored is not None:
        cfg.UNSCORED = unscored
    path = os.path.join(os.path.dirname(HERE), "ratchet.py")
    mod = {"__file__": path, "__name__": "ratchet"}
    old = {n: sys.modules.get(n) for n in ("targets", "layout")}
    sys.modules["targets"] = cfg
    sys.modules["layout"] = types.SimpleNamespace(PROJECT=HERE)
    try:
        with open(path, encoding="utf-8") as f:
            exec(compile(f.read(), path, "exec"), mod)
    finally:
        for n, m in old.items():
            if m is None:
                del sys.modules[n]
            else:
                sys.modules[n] = m
    return mod


def target(label, **more):
    return dict(label=label, what="the " + label, kind="image", **more)


def counts(identical, funcs):
    return dict(identical=identical, funcs=funcs, bytes_identical=identical * 10,
                bytes_total=funcs * 10, unwritten=funcs - identical, unplaced=0)


SUMMARY = {"targets": {"a.exe": counts(1, 4), "b.exe": counts(2, 6)}}


def rows(mod):
    return [l for l in mod["render"](SUMMARY).split("\n") if l.startswith("|")]


class Table(unittest.TestCase):
    def test_no_game_no_column(self):
        r = rows(ratchet([target("a.exe"), target("b.exe")]))
        self.assertTrue(r[0].startswith("| Binary | |"))
        self.assertTrue(r[2].startswith("| `a.exe` | the a.exe | 1 / 4 |"))
        self.assertTrue(r[-1].startswith("| **All** | | **3 / 10** |"))

    def test_game_column(self):
        r = rows(ratchet([target("a.exe", game="First"),
                          target("b.exe", game="Second")]))
        self.assertTrue(r[0].startswith("| Game | Binary | |"))
        self.assertTrue(r[2].startswith("| First | `a.exe` |"))
        self.assertTrue(r[3].startswith("| Second | `b.exe` |"))
        self.assertTrue(r[-1].startswith("| **All** | | | **3 / 10** |"))
        self.assertEqual({l.count("|") for l in r}, {9})

    def test_unscored_is_not_in_the_total(self):
        r = rows(ratchet([target("a.exe", game="First"),
                          target("b.exe", game="Second")],
                         [dict(label="c.exe", what="the c.exe", game="Third",
                               funcs=5525, bytes=1821851)]))
        self.assertTrue(r[4].startswith("| Third | `c.exe` | the c.exe, not scored yet"))
        self.assertIn("-- / 5,525 | -- / 1,821,851 bytes", r[4])
        self.assertTrue(r[-1].startswith("| **All** | | | **3 / 10** |"))
        self.assertEqual({l.count("|") for l in r}, {9})


if __name__ == "__main__":
    unittest.main()
