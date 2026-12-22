"""retailextract.Retail: a game-directory file follows the retail file when
the disc changes, also when the size stays the same."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import retailextract  # noqa: E402


class SameSizeChange(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.retail = base / "retail"
        (self.retail / "Music").mkdir(parents=True)
        (self.retail / ".retail-files").write_text(
            "F\tMusic/a.dat\nF\tMusic/b.ini\n")
        (self.retail / "Music" / "a.dat").write_bytes(b"AAAA")
        (self.retail / "Music" / "b.ini").write_bytes(b"x=1\n")
        self.game = base / "game"
        self.r = retailextract.Retail(self.retail)

    def tearDown(self):
        self.tmp.cleanup()

    def swap(self, name, data):
        # Another disc: a new file of the same size (a new inode, as an
        # install writes it).
        p = self.retail / "Music" / name
        p.unlink()
        p.write_bytes(data)

    def test_link_follows_same_size_change(self):
        dest = self.game / "Music" / "a.dat"
        self.r.link_if_changed("Music/a.dat", dest)
        self.assertTrue(os.path.samefile(self.retail / "Music" / "a.dat", dest))
        self.swap("a.dat", b"BBBB")
        self.r.link_if_changed("Music/a.dat", dest)
        self.assertEqual(dest.read_bytes(), b"BBBB")

    def test_copy_own_follows_same_size_change(self):
        dest = self.game / "Music" / "b.ini"
        self.r.copy_own("Music/b.ini", dest)
        self.assertFalse(os.path.samefile(self.retail / "Music" / "b.ini", dest))
        self.swap("b.ini", b"x=2\n")
        self.r.copy_own("Music/b.ini", dest)
        self.assertEqual(dest.read_bytes(), b"x=2\n")

    def test_copy_own_keeps_unchanged_copy(self):
        dest = self.game / "Music" / "b.ini"
        self.r.copy_own("Music/b.ini", dest)
        ino = dest.stat().st_ino
        self.r.copy_own("Music/b.ini", dest)
        self.assertEqual(dest.stat().st_ino, ino)

    def test_copy_if_changed_follows_same_size_change(self):
        dest = self.game / "copy.dat"
        self.r.copy_if_changed("Music/a.dat", dest)
        self.swap("a.dat", b"CCCC")
        self.r.copy_if_changed("Music/a.dat", dest)
        self.assertEqual(dest.read_bytes(), b"CCCC")


if __name__ == "__main__":
    unittest.main()
