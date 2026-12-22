"""hashcheck.Layout: an icl helper named after a compiler address
(`__1c64d78`) is recorded by its place among its module's helpers."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import hashcheck  # noqa: E402


class IclHelper(unittest.TestCase):
    def lay(self, names):
        return hashcheck.Layout({("a.obj", n): v for n, v in names.items()}
                                | {("a.obj", "?f@@YAXXZ"): 0x900})

    def test_record_and_resolve_in_another_build(self):
        one = self.lay({"__1c50170": 0x100, "__1c50528": 0x200})
        self.assertEqual(one.locator(0x200), "a.obj:__icl#1")
        self.assertEqual(one.locator(0x204), "a.obj:__icl#1+0x4")
        other = self.lay({"__1c501d0": 0x110, "__1c50588": 0x210})
        self.assertEqual(other.resolve("a.obj:__icl#1"), 0x210)
        self.assertEqual(other.resolve("a.obj:__icl#0+0x4"), 0x114)
        self.assertIsNone(other.resolve("a.obj:__icl#2"))

    def test_old_record_with_one_helper(self):
        lay = self.lay({"__1c64d78": 0x300})
        self.assertEqual(lay.resolve("a.obj:__1c64d18"), 0x300)

    def test_other_names_unchanged(self):
        lay = self.lay({"__1c64d78": 0x300})
        self.assertEqual(lay.locator(0x900), "a.obj:?f@@YAXXZ")
        self.assertFalse(hashcheck.icl_helper("__chkstk"))


if __name__ == "__main__":
    unittest.main()
