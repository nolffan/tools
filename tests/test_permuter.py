"""Tests for permuter.py.

    python3 -m unittest tests.test_permuter          (from tools/)

The first tests need no compiler: they parse a small C++ function, apply
each mutation and examine the result. The last test (End2End) runs the
permuter on a tiny example with the real compiler. It needs Docker and a
game repository with its build image and ext/toolchains/msvc-6.00-8168:
set PERMUTER_TEST_REPO to that repository (for example ~/src/tron20src).
Without it, the test is skipped. The test does not write into that
repository: it mounts its toolchains read-only.
"""
import os
import random
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import permuter  # noqa: E402

SAMPLE = """\
#include "x.h"

// a comment with GetFoo::Bar in it
int Other::Bar(int a) { return a; }

float CThing::Update(const int *p, int n)
{
	int i;
	float fSum = 0.0f, fMax = 1.0f;
	m_nCount = n * 2;
	DoA(p);
	DoB(n);
	for (i = 0; i < n; i++)
	{
		fSum += p[i] + m_fBias;
	}
	if (!m_pOwner)
	{
		return fSum;
	}
	else
	{
		fMax = (float)n;
	}
	return fSum * fMax;
}
"""

OPTS = types.SimpleNamespace(loose=False, strict=False, loose_calls=False)
LOOSE_CALLS = types.SimpleNamespace(loose=False, strict=False, loose_calls=True)


def balanced(src):
    stack = []
    for t in permuter.tokenize(src):
        if t.text in "([{":
            stack.append(t.text)
        elif t.text in ")]}":
            if not stack or "([{"[")]}".index(t.text)] != stack.pop():
                return False
    return not stack


class Parse(unittest.TestCase):
    def setUp(self):
        self.f = permuter.Func(SAMPLE, "CThing::Update")

    def test_finds_definition(self):
        src = self.f.source()
        self.assertTrue(src.startswith("CThing::Update("))
        self.assertTrue(src.endswith("}"))
        self.assertEqual(self.f.ret, "float")
        self.assertEqual(self.f.with_source(src), SAMPLE)

    def test_statements(self):
        v = permuter.View(self.f.source(), self.f)
        kinds = [s.kind for s in v.body.body]
        self.assertEqual(kinds, ["simple"] * 5 + ["for", "if", "simple"])
        d = permuter.decl_info(v, v.body.body[1])
        self.assertEqual(d[1], ["fSum", "fMax"])
        self.assertIsNone(permuter.decl_info(v, v.body.body[2]))

    def test_overloads_need_line(self):
        text = SAMPLE + "\nfloat CThing::Update(int n)\n{\n\treturn 0;\n}\n"
        with self.assertRaises(SystemExit):
            permuter.Func(text, "CThing::Update")
        f = permuter.Func(text, "CThing::Update", line=text.count("\n", 0, text.rindex("float CThing")) + 1)
        self.assertIn("int n)", f.source())

    def test_symbol_names(self):
        self.assertEqual(permuter.func_from_symbol("?Fire@TronTurret@@AAE?AW4WeaponState@@XZ"),
                         "TronTurret::Fire")
        self.assertEqual(permuter.func_from_symbol("??0CFoo@@QAE@XZ"), "CFoo::CFoo")
        self.assertEqual(permuter.func_from_symbol("?Get@Inner@Outer@@QAEHXZ"), "Outer::Inner::Get")


class Mutations(unittest.TestCase):
    def setUp(self):
        self.f = permuter.Func(SAMPLE, "CThing::Update")
        self.src = self.f.source()

    def apply(self, m, seed=1, n=40, opts=OPTS, src=None, f=None):
        rng = random.Random(seed)
        outs = set()
        for _ in range(n):
            r = m(permuter.View(src or self.src, f or self.f), rng, opts)
            if r is not None:
                outs.add(r)
        return outs

    def test_every_mutation_keeps_brackets(self):
        for m, _ in permuter.MUTATIONS:
            for r in self.apply(m):
                self.assertNotEqual(r, self.src, m.__name__)
                self.assertTrue(balanced(r), m.__name__ + ":\n" + r)
                permuter.View(r, self.f)          # still parses

    def test_swap(self):
        outs = self.apply(permuter.m_swap, opts=LOOSE_CALLS)
        self.assertTrue(any("DoB(n);\n\tDoA(p);" in r for r in outs))

    def test_no_call_swap_by_default(self):
        # the score masks call targets: two swapped calls could match
        # retail and call the wrong functions
        for r in self.apply(permuter.m_swap, n=80):
            self.assertNotIn("DoB(n);\n\tDoA(p);", r)

    def _one(self, text, name):
        f = permuter.Func(text, name)
        return f.source(), f

    def test_return_temp_braces_a_bare_body(self):
        src, f = self._one("int F(int a, int b)\n{\n\tif (a)\n\t\treturn a + b;\n\treturn 0;\n}\n", "F")
        outs = self.apply(permuter.m_return_temp, src=src, f=f, n=60)
        self.assertTrue(outs)
        for r in outs:
            if "permRet" in r and "return a + b" not in r:
                self.assertRegex(r, r"if \(a\)\s*\{")

    def test_cast_adds_no_pointer_cast(self):
        src, f = self._one("int F(char *p, int c)\n{\n\treturn (int)(char *)p + c;\n}\n", "F")
        for r in self.apply(permuter.m_cast, src=src, f=f, n=200):
            self.assertNotIn("(char *)c", r)

    def test_type(self):
        src, f = self._one("int F(int n)\n{\n\tint i;\n\tfor (i = 0; i < n; i++)\n\t\tG(i);\n\treturn 0;\n}\n", "F")
        outs = self.apply(permuter.m_type, src=src, f=f)
        self.assertTrue(any("unsigned int i;" in r for r in outs))

    def test_shift(self):
        src, f = self._one("int F(int a, int b)\n{\n\tint x;\n\tx = a + b << 16;\n\treturn x;\n}\n", "F")
        outs = self.apply(permuter.m_shift, src=src, f=f)
        self.assertIn("((a + b) * 0x10000)", "".join(outs))

    def test_fzero(self):
        src, f = self._one("void F(T *p)\n{\n\tp->x = 0;\n\tp->y = 0.0f;\n}\n", "F")
        outs = "".join(self.apply(permuter.m_fzero, src=src, f=f))
        self.assertIn("p->x = 0.0f;", outs)
        self.assertIn("p->y = 0;", outs)

    def test_ternary(self):
        src, f = self._one("int F(int c, int a, int b)\n{\n\tint x;\n\tx = c ? a : b;\n\treturn x;\n}\n", "F")
        outs = "".join(self.apply(permuter.m_ternary, src=src, f=f))
        self.assertRegex(outs, r"if \(c\)\s*x = a;\s*else\s*x = b;")

    def test_pad(self):
        src, f = self._one("int F(int n)\n{\n\tint x;\n\tx = G(n);\n\treturn x;\n}\n", "F")
        outs = self.apply(permuter.m_pad, src=src, f=f, n=60)
        self.assertTrue(any("int permPad0 = n * 2;" in r for r in outs))
        # a pad that the permuter added can be removed again
        padded = next(r for r in outs if "permPad0" in r)
        f2 = permuter.Func(f.with_source(padded), "F")
        back = self.apply(permuter.m_pad, src=f2.source(), f=f2, n=60)
        self.assertTrue(any("permPad" not in r for r in back))

    def test_trace(self):
        src, f = self._one("int F(char *msg)\n{\n\tchar *p = msg;\n\tint a;\n\tp += 4;\n\ta = *(int *)(p - 4);\n\treturn a;\n}\n", "F")
        outs = self.apply(permuter.m_trace, src=src, f=f, n=60)
        self.assertTrue(any("if (permTrace0) PermTraceSink(p); }" in r for r in outs))
        traced = next(r for r in outs if "PermTraceSink" in r)
        self.assertTrue(balanced(traced))
        f2 = permuter.Func(f.with_source(traced), "F")
        back = self.apply(permuter.m_trace, src=f2.source(), f=f2, n=60)
        self.assertTrue(any("PermTraceSink" not in r for r in back))

    def test_compound(self):
        src, f = self._one("int F(int a, int b)\n{\n\ta += b;\n\treturn a;\n}\n", "F")
        outs = "".join(self.apply(permuter.m_compound, src=src, f=f))
        self.assertIn("a = a + (b);", outs)

    def test_commute(self):
        outs = self.apply(permuter.m_commute, n=200)
        self.assertTrue(any("2 * n" in r for r in outs))
        self.assertTrue(any("n > i" in r for r in outs))
        self.assertTrue(any("fMax * fSum" in r for r in outs))

    def test_incdec(self):
        outs = self.apply(permuter.m_incdec)
        self.assertEqual(outs, {self.src.replace("i++)", "++i)")})

    def test_not(self):
        outs = self.apply(permuter.m_not)
        self.assertIn(self.src.replace("!m_pOwner", "(m_pOwner == 0)"), outs)

    def test_loop(self):
        outs = self.apply(permuter.m_loop)
        self.assertEqual(len(outs), 1)
        r = outs.pop()
        self.assertIn("while (i < n)", r)
        self.assertIn("i++;", r)
        self.assertNotIn("for", r)

    def test_if(self):
        outs = self.apply(permuter.m_if)
        self.assertTrue(any("if (!(!m_pOwner))" in r for r in outs))
        # the else after a return goes
        self.assertTrue(any("else" not in r for r in outs))

    def test_cast(self):
        outs = self.apply(permuter.m_cast, n=80)
        self.assertIn(self.src.replace("(float)n", "n"), outs)

    def test_return_temp(self):
        outs = self.apply(permuter.m_return_temp)
        self.assertTrue(any("float permRet0 = fSum * fMax;\n\treturn permRet0;" in r for r in outs))

    def test_decl_order(self):
        outs = self.apply(permuter.m_decl_order)
        self.assertTrue(any("float fMax = 1.0f, fSum = 0.0f;" in r for r in outs))
        self.assertTrue(any("float fSum = 0.0f;\n\tfloat fMax = 1.0f;" in r for r in outs))

    def test_hoist(self):
        self.assertEqual(self.f.param_types, ["const int*", "int"])
        text = "void CA::F(HOBJECT hUser)\n{\n\tg_pMgr->Process(m_s.c_str(), m_hObject, hUser);\n}\n"
        f = permuter.Func(text, "CA::F")
        rng = random.Random(1)
        outs = {permuter.m_hoist(permuter.View(f.source(), f), rng, OPTS) for _ in range(40)}
        self.assertIn("CA::F(HOBJECT hUser)\n{\n\tHOBJECT permTmp0 = m_hObject;\n"
                      "\tg_pMgr->Process(m_s.c_str(), permTmp0, hUser);\n}", outs)

    def test_split_expr(self):
        outs = self.apply(permuter.m_split_expr)
        self.assertIn(self.src.replace("m_nCount = n * 2;", "m_nCount = n;\n\tm_nCount *= 2;"), outs)


class SourceFiles(unittest.TestCase):
    """The permuter finds a destructor, and keeps the raw bytes of a file."""

    def test_destructor(self):
        text = "struct A { ~A(); };\nA::~A()\n{\n    g = 0;\n}\n"
        f = permuter.Func(text, "A::~A")
        self.assertEqual(text.count("\n", 0, f.hs) + 1, 2)

    def test_raw_bytes(self):
        raw = b'char k[] = "\xed\xf2\x1e\xfc";\nint f(void)\n{\n    return 1;\n}\n'
        text = raw.decode(permuter.SRC_ENCODING)
        f = permuter.Func(text, "f")
        self.assertEqual(f.with_source(f.source()).encode(permuter.SRC_ENCODING), raw)


class FarmIndex(unittest.TestCase):
    """permfarm finds the definition after an address comment, not a
    declaration with a trailing comment above it."""

    def test_skip_declaration(self):
        import permfarm
        d = tempfile.mkdtemp()
        try:
            with open(os.path.join(d, "a.cpp"), "w") as f:
                f.write("// 0x4ec4a0: saves it.\n"
                        "extern \"C\" int Save(char *n);   // (b.cpp: void)\n"
                        "int Save(char *n)\n{\n    return 0;\n}\n")
            self.assertEqual(permfarm.source_index([d])[0x4ec4a0][1:], ("Save", 3))
        finally:
            shutil.rmtree(d)


class Warnings(unittest.TestCase):
    """A candidate with a new 'no return value' or 'uninitialised' warning
    is refused: its code can score 0 by chance (the value is in eax)."""

    def test_count(self):
        out = ("file.c(327) : warning C4715: 'f' : not all control paths return a value\n"
               "file.c(400) : warning C4715: 'g' : not all control paths return a value\n"
               "file.c(12) : warning C4700: local variable 'x' used without having been initialized\n"
               "file.c(13) : warning C4244: '=' : conversion from 'int' to 'char'\n")
        self.assertEqual(permuter.Worker.bad_warnings(out), {"C4715": 2, "C4700": 1})

    def test_none(self):
        self.assertEqual(permuter.Worker.bad_warnings("t.c\n"), {})


class CommandLine(unittest.TestCase):
    CMD = ("cd src/Game/ObjectDLL/TRON && WINEPREFIX=/repo/out/release-tree/.wine/drives "
           "INCLUDE='t:\\msvc\\INCLUDE;s:\\x' wine /repo/out/release-tree/ext/toolchains/"
           "msvc-6.00-8168/BIN/cl.exe '/nologo' '/O2' '/Yustdafx.h' "
           "'/Fp..\\..\\Built\\Final\\ObjectDLL\\TRON\\Object.pch' "
           "'/Fo..\\..\\Built\\Final\\ObjectDLL\\TRON\\' '/c' '.\\TronTurret.cpp'")

    def test_parse(self):
        c = permuter.Command(self.CMD)
        self.assertEqual(c.root, "/repo/out/release-tree")
        self.assertEqual(c.container_source(),
                         "/repo/out/release-tree/src/Game/ObjectDLL/TRON/TronTurret.cpp")
        sh = c.shell("z:\\scratch\\out\\t.obj")
        self.assertIn("/Foz:\\scratch\\out\\t.obj", sh)
        self.assertIn("WINEPREFIX=/scratch/pfx", sh)
        self.assertIn("/Fp..", sh)
        self.assertNotIn("/Fo..", sh)


TINY = """\
int g_a, g_b;
int DoA(int);
int DoB(int);

int Tiny(int n)
{
	int x = DoA(n);
	int y = DoB(n + 1);
	g_a = x;
	g_b = y;
	return x + y;
}
"""
TINY_TARGET = TINY.replace("\tint x = DoA(n);\n\tint y = DoB(n + 1);\n",
                           "\tint y = DoB(n + 1);\n\tint x = DoA(n);\n")


@unittest.skipUnless(os.environ.get("PERMUTER_TEST_REPO"), "set PERMUTER_TEST_REPO to a game repository")
class End2End(unittest.TestCase):
    def test_tiny(self):
        game = os.path.abspath(os.path.expanduser(os.environ["PERMUTER_TEST_REPO"]))
        tc = os.path.join(game, "ext", "toolchains")
        image = os.path.basename(game) + "-build"
        tmp = tempfile.mkdtemp(prefix="permuter-test-")
        try:
            repo = os.path.join(tmp, "repo")
            os.makedirs(os.path.join(repo, "src"))
            with open(os.path.join(repo, "src", "tiny.cpp"), "w") as f:
                f.write(TINY)
            cmd = ("cd src && INCLUDE='z:\\tc\\msvc-6.00-8168\\INCLUDE' "
                   "wine /tc/msvc-6.00-8168/BIN/cl.exe /nologo /O2 /c /Fotiny.obj tiny.cpp")
            with open(os.path.join(repo, "src", "tiny.obj.cmd"), "w") as f:
                f.write(cmd + "\n")
            # the target: the same command on the target source, in a
            # worker of the permuter's own
            args = types.SimpleNamespace(repo=repo, docker_image=image,
                                         mount=[f"{tc}:/tc"], compile_timeout=120)
            c = permuter.Command(cmd)
            base = os.path.join(tmp, "target")
            os.makedirs(base)
            try:
                permuter.make_prefix(args, c, base)
                w = permuter.Worker(0, args, c, base, TINY)
                obj, out = w.compile(TINY_TARGET)
                self.assertIsNotNone(obj, out)
                target = os.path.join(tmp, "target.obj")
                shutil.copy(obj, target)
            finally:
                permuter.cleanup_containers()
            subprocess.run(["rm", "-rf", base])
            out = os.path.join(tmp, "out")
            rc = permuter.main(["--repo", repo, "--obj", "src/tiny.obj", "--symbol", "?Tiny@@YAHH@Z",
                                "--func", "Tiny", "--target-obj", target, "--mount", f"{tc}:/tc",
                                "--docker-image", image, "--workers", "2", "--time", "300",
                                "--loose-calls",
                                "--seed", "1", "--out", out])
            self.assertEqual(rc, 0)
            with open(os.path.join(out, "best.cpp")) as f:
                best = f.read()
            # DoB is called first, as in the target; the simplify step puts
            # back what the score does not need
            body = best[best.index("int Tiny("):]
            self.assertLess(body.index("DoB("), body.index("DoA("))
            self.assertIn("return x + y;", best)
            with open(os.path.join(out, "best.diff")) as f:
                self.assertTrue(f.read().startswith("--- a/src/tiny.cpp"))
        finally:
            permuter.cleanup_containers()
            subprocess.run(["rm", "-rf", tmp])


if __name__ == "__main__":
    unittest.main()
