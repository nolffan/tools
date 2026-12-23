"""Tests for flagrank.py.

    python3 -m unittest tests.test_flagrank          (from tools/)

The first tests need no compiler. The last test (End2End) compiles a tiny
file with VC5 SP3 under two flag sets in the build container and expects
the set that made the target object to rank first. It needs Docker and a
game repository with its build image and ext/toolchains/msvc-5.00-7303:
set FLAGRANK_TEST_REPO to that repository (for example ~/src/blood2src).
Without it, the test is skipped. The test does not write into that
repository: it mounts its toolchains read-only.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import flagrank  # noqa: E402
import permuter  # noqa: E402

CMD = ("cd src/engine/shared && WINEPREFIX=/repo/out/release-tree/.wine/drives "
       "INCLUDE='t:\\msvc-5.00-7303\\INCLUDE' wine /repo/out/release-tree/ext/toolchains/"
       "msvc-5.00-7303/BIN/cl.exe '/nologo' '/MT' '/W3' '/O1' '/G5' '/Ob1' '/GX' "
       "'/D' 'NDEBUG' '/FoRelease\\' '/c' '..\\shared\\thing.cpp'")


class Parse(unittest.TestCase):
    def test_variants(self):
        v = flagrank.parse_variants("/O1; /O2 /Oy- ;=")
        self.assertEqual(v, [("/O1", ["/O1"]), ("/O2 /Oy-", ["/O2", "/Oy-"]), ("(build)", None)])

    def test_func(self):
        self.assertEqual(flagrank.parse_func("?f@@YAHH@Z@0x10001000"),
                         ("?f@@YAHH@Z", "0x10001000", None))
        self.assertEqual(flagrank.parse_func("?f@@YAHH@Z@0x10001000:0x10001040"),
                         ("?f@@YAHH@Z", "0x10001000", "0x10001040"))
        self.assertEqual(flagrank.parse_func("?f@@YAHH@Z@0x10001000+0x40"),
                         ("?f@@YAHH@Z", "0x10001000", "+0x40"))
        self.assertEqual(flagrank.parse_func("_g 0x401000 0x401020"),
                         ("_g", "0x401000", "0x401020"))
        with self.assertRaises(SystemExit):
            flagrank.parse_func("no-address")

    def test_variant_command(self):
        c = permuter.Command(CMD)
        v = flagrank.variant_command(c, ["/O2", "/Oy-"])
        self.assertNotIn("/O1", v.args)
        self.assertNotIn("/G5", v.args)
        self.assertNotIn("/Ob1", v.args)
        for keep in ("/GX", "/MT", "/W3", "/nologo", "NDEBUG"):
            self.assertIn(keep, v.args)
        i = v.args.index(c.source)
        self.assertEqual(v.args[i - 2:i], ["/O2", "/Oy-"])
        self.assertEqual(c.args.count("/O1"), 1)          # the original is unchanged
        self.assertEqual(flagrank.variant_command(c, None).args, c.args)
        sh = v.shell("z:\\scratch\\out\\t.obj", zd=False)
        self.assertIn("/Foz:\\scratch\\out\\t.obj", sh)
        self.assertNotIn("/Zd", sh)

    def test_variant_command_icl(self):
        c = permuter.Command(CMD.replace("'/O1' '/G5'", "'-O1' '-Qip'"))
        v = flagrank.variant_command(c, ["-O2", "-Qip"])
        self.assertEqual(v.args.count("-Qip"), 1)
        self.assertNotIn("-O1", v.args)


class Rank(unittest.TestCase):
    def test_order(self):
        results = {
            "/O1": {"a": 0, "b": 0, "c": 9},
            "/O2": {"a": 0, "b": 4, "c": 0},
            "/O2 /Oy-": {"a": 3, "b": 4, "c": 1},
            "bad": None,
        }
        sizes = {"a": 10, "b": 20, "c": 50}
        rows = flagrank.rank(results, sizes)
        self.assertEqual([r[0] for r in rows], ["/O2", "/O1", "/O2 /Oy-"])
        self.assertEqual(rows[0][1:4], (2, 60, 4))
        self.assertEqual(flagrank.only_one(results), {"/O1": ["b"], "/O2": ["c"]})

    def test_missing_ranks_lower(self):
        rows = flagrank.rank({"x": {"a": None, "b": 0}, "y": {"a": 5, "b": 0}}, {"a": 1, "b": 1})
        self.assertEqual([r[0] for r in rows], ["y", "x"])


TINY = """\
int ext_a(int); int ext_b(int); int ext_c(int);
int Tiny(int v)
{
	int w = v * 3;
	if (!ext_a(v)) return 0;
	if (!ext_b(w)) return 0;
	return ext_c(w);
}
"""


@unittest.skipUnless(os.environ.get("FLAGRANK_TEST_REPO"), "set FLAGRANK_TEST_REPO to a game repository")
class End2End(unittest.TestCase):
    def test_tiny(self):
        game = os.path.abspath(os.path.expanduser(os.environ["FLAGRANK_TEST_REPO"]))
        tc = os.path.join(game, "ext", "toolchains")
        image = os.path.basename(game) + "-build"
        tmp = tempfile.mkdtemp(prefix="flagrank-test-")
        try:
            repo = os.path.join(tmp, "repo")
            os.makedirs(os.path.join(repo, "src"))
            with open(os.path.join(repo, "src", "tiny.cpp"), "w") as f:
                f.write(TINY)
            cmd = ("cd src && INCLUDE='z:\\tc\\msvc-5.00-7303\\INCLUDE' "
                   "wine /tc/msvc-5.00-7303/BIN/cl.exe /nologo /O1 /c /Fotiny.obj tiny.cpp")
            with open(os.path.join(repo, "src", "tiny.obj.cmd"), "w") as f:
                f.write(cmd + "\n")
            # the target: the build's own command (/O1)
            args = types.SimpleNamespace(repo=repo, docker_image=image,
                                         mount=[f"{tc}:/tc"], compile_timeout=120)
            c = permuter.Command(cmd)
            base = os.path.join(tmp, "target")
            os.makedirs(base)
            try:
                permuter.make_prefix(args, c, base)
                w = permuter.Worker(0, args, c, base, TINY)
                obj, out = w.compile(TINY)
                self.assertIsNotNone(obj, out)
                target = os.path.join(tmp, "target.obj")
                shutil.copy(obj, target)
            finally:
                permuter.cleanup_containers()
            subprocess.run(["rm", "-rf", base])
            out = os.path.join(tmp, "out")
            res = os.path.join(tmp, "res.json")
            rc = flagrank.main(["--repo", repo, "--obj", "src/tiny.obj", "--variants", "/O2;/O1",
                                "--target-obj", target, "--mount", f"{tc}:/tc",
                                "--docker-image", image, "--out", out, "--json", res])
            self.assertEqual(rc, 0)
            import json
            with open(res) as f:
                r = json.load(f)["results"]
            self.assertEqual(r["/O1"]["?Tiny@@YAHH@Z"], 0)
            self.assertGreater(r["/O2"]["?Tiny@@YAHH@Z"], 0)
        finally:
            permuter.cleanup_containers()
            subprocess.run(["rm", "-rf", tmp])


if __name__ == "__main__":
    unittest.main()
