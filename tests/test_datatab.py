"""Fixtures for datatabcheck.py and pairverify.py: small synthetic objects,
our linked image and the "shipped" one, each built to show one fault the
masked comparison of code cannot see.

    python3 -m unittest discover -s tests        (from tools/ itself)

Covered: a table entry that names another function (the self-test: one
entry flipped in a copy of our image); a pointer that is NULL where the
shipped one points; a table one entry too long and one entry too short;
a function address that code stores; two look-alike functions paired the
wrong way round, found by what they call (a callee nothing pairs, judged
by its body) and by their callers, and a three-way cycle; the table
found by a search when no code names it; the known list and its pruning;
the hashes of `ci`; progress.py's `pair_swaps` key (off: the placement
stays; on: it is put right).
"""
import os
import struct
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)
sys.path.insert(0, HERE)

stub = types.ModuleType("targets")
stub.REFERENCE, stub.OUT, stub.DATA = "out/reference", "out/progress", "progress"
stub.TARGETS, stub.LIBS, stub.DRIVER_OBJS, stub.SHIPPED_ENV = [], [], set(), None
sys.modules.setdefault("targets", stub)

import datatabcheck as dt  # noqa: E402
import pairverify as pv  # noqa: E402

DIR32, REL32 = 6, 0x14
TMPS = []


def tearDownModule():
    import shutil
    for d in TMPS:
        shutil.rmtree(d, ignore_errors=True)
TEXT_VA, DATA_VA = 0x401000, 0x403000


def body(seed, n=40):
    """n bytes of straight-line code, different for each seed, ending in
    `ret` (`mov eax, imm32` runs; no byte pattern of a pointer)."""
    out = bytearray()
    while len(out) < n - 6:
        out += b"\xb8" + struct.pack("<I", (seed * 2654435761 + len(out)) & 0x00FFFFFF
                                     | 0x7F000000)
    return bytes(out[:n - 1]).ljust(n - 1, b"\x90") + b"\xc3"


def coff(funcs, data):
    """One object: .text with funcs [(name, code, [(off, target, type)])]
    at 16-aligned offsets, .data with data [(name, bytes, [(off, target)],
    static)] at 4-aligned offsets. A target no one defines is an
    external."""
    text, tat = bytearray(), {}
    for n, c, _r in funcs:
        text += b"\xcc" * (-len(text) % 16)
        tat[n] = len(text)
        text += c
    dat, dat_at = bytearray(), {}
    for n, b, _r, _s in data:
        dat += b"\0" * (-len(dat) % 4)
        dat_at[n] = len(dat)
        dat += b
    names = [n for n, _c, _r in funcs] + [n for n, _b, _r, _s in data]
    for _n, _c, rel in funcs:
        for _o, t, _k in rel:
            if t not in names:
                names.append(t)
    for _n, _b, rel, _s in data:
        for _o, t in rel:
            if t not in names:
                names.append(t)
    statics = {n for n, _b, _r, s in data if s}
    strtab = bytearray(b"\0\0\0\0")
    syms = bytearray()
    for n in names:
        b = n.encode()
        raw = b.ljust(8, b"\0") if len(b) <= 8 else struct.pack("<II", 0, len(strtab))
        if len(b) > 8:
            strtab += b + b"\0"
        if n in tat:
            syms += raw + struct.pack("<IhHBB", tat[n], 1, 0x20, 2, 0)
        elif n in dat_at:
            syms += raw + struct.pack("<IhHBB", dat_at[n], 2, 0, 3 if n in statics else 2, 0)
        else:
            syms += raw + struct.pack("<IhHBB", 0, 0, 0, 2, 0)
    struct.pack_into("<I", strtab, 0, len(strtab))
    trel, drel = bytearray(), bytearray()
    for n, _c, rel in funcs:
        for o, t, k in rel:
            trel += struct.pack("<IIH", tat[n] + o, names.index(t), k)
    for n, _b, rel, _s in data:
        for o, t in rel:
            drel += struct.pack("<IIH", dat_at[n] + o, names.index(t), DIR32)
    hdr = 20 + 40 * 2
    text_p = hdr
    trel_p = text_p + len(text)
    data_p = trel_p + len(trel)
    drel_p = data_p + len(dat)
    sym_p = drel_p + len(drel)
    out = bytearray(struct.pack("<HHIIIHH", 0x14C, 2, 0, sym_p, len(names), 0, 0))
    out += struct.pack("<8sIIIIIIHHI", b".text", 0, 0, len(text), text_p, trel_p, 0,
                       len(trel) // 10, 0, 0x60500020)
    out += struct.pack("<8sIIIIIIHHI", b".data", 0, 0, len(dat), data_p, drel_p, 0,
                       len(drel) // 10, 0, 0xC0300040)
    out += text + trel + dat + drel + syms + strtab
    return bytes(out), tat, dat_at


def link(funcs, data, fat, dat, dsize=0x200):
    """(text, data, {name: address}): funcs and data placed at the given
    offsets (fat, dat) of .text and .data, relocations applied."""
    at = {n: TEXT_VA + o for n, o in fat.items()}
    at.update({n: DATA_VA + o for n, o in dat.items()})
    text = bytearray(b"\xcc" * 0x400)
    for n, c, rel in funcs:
        if n not in fat:
            continue
        o = fat[n]
        text[o:o + len(c)] = c
        for ro, t, k in rel:
            if k == DIR32:
                struct.pack_into("<I", text, o + ro, at[t])
            else:
                struct.pack_into("<i", text, o + ro, at[t] - (at[n] + ro + 4))
    d = bytearray(dsize)
    for n, b, rel, _s in data:
        if n not in dat:
            continue
        o = dat[n]
        d[o:o + len(b)] = b
        for ro, t in rel:
            struct.pack_into("<I", d, o + ro, at[t])
    return bytes(text), bytes(d), at


def pe(text, data, base=0x400000):
    """A PE image: .text at base+0x1000, .data (writable) at base+0x3000."""
    out = bytearray(0x200)
    out[0:2] = b"MZ"
    struct.pack_into("<I", out, 0x3C, 0x40)
    out[0x40:0x44] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", out, 0x44, 0x14C, 2, 0, 0, 0, 0xE0, 0x102)
    o = 0x58
    struct.pack_into("<H", out, o, 0x10B)
    struct.pack_into("<I", out, o + 28, base)
    struct.pack_into("<II", out, o + 32, 0x1000, 0x200)
    struct.pack_into("<I", out, o + 56, 0x4000)
    struct.pack_into("<I", out, o + 92, 16)
    s = o + 0xE0
    tsz = (len(text) + 0x1FF) & ~0x1FF
    dsz = (len(data) + 0x1FF) & ~0x1FF
    struct.pack_into("<8sIIIIIIHHI", out, s, b".text", len(text), 0x1000, tsz,
                     0x200, 0, 0, 0, 0, 0x60000020)
    struct.pack_into("<8sIIIIIIHHI", out, s + 40, b".data", len(data), 0x3000, dsz,
                     0x200 + tsz, 0, 0, 0, 0, 0xC0000040)
    out += text.ljust(tsz, b"\xcc") + data.ljust(dsz, b"\0")
    return bytes(out)


def mapfile(at, funcs, statics=()):
    lines = []
    for n, a in sorted(at.items(), key=lambda kv: kv[1]):
        if n in statics:
            continue
        sec = 1 if a < DATA_VA else 3
        lines.append(" %04x:%08x       %s %08x %s  x.obj" % (
            sec, a - (TEXT_VA if sec == 1 else DATA_VA), n, a,
            "f " if n in funcs else "  "))
    return "\n".join(lines) + "\n"


class Fixture:
    """Our build and the shipped image of the same small program:

      _fa, _fb, _fc   three functions of different bodies
      _use            reads _g_Fns and _g_Other (the votes for their
                      shipped addresses)
      _store          `mov [_g_Hook], offset _fb` (a function address
                      code stores)
      _g_Fns          {_fa, _fb, _fc}
      _g_Other        {_fc, 0x55}

    The shipped image has the functions in another order and the data 0x20
    higher. `ours`/`ship` change one thing each (keyword arguments)."""

    def __init__(self, fns=None, ship_fns=None, ship_store="_fb",
                 ours_store="_fb", extra=(), ship_extra=(), pairs_swap=False):
        self.tmp = tempfile.mkdtemp(prefix="dtab-test-")
        TMPS.append(self.tmp)
        fa, fb, fc = body(1), body(2), body(3)
        use = b"\xa1\0\0\0\0" + b"\xa1\0\0\0\0" + body(4, 24)
        store = b"\xc7\x05\0\0\0\0\0\0\0\0" + body(5, 20)
        fns = fns or [("_fa", 0), ("_fb", 0), ("_fc", 0)]
        ship_fns = ship_fns or fns

        def tab(entries):
            b = bytearray()
            rel = []
            for i, (e, v) in enumerate(entries):
                if e:
                    rel.append((4 * i, e))
                    b += b"\0\0\0\0"
                else:
                    b += struct.pack("<I", v)
            return bytes(b), rel

        def program(entries, store_fn, more):
            tb, trel = tab(entries)
            funcs = [("_fa", fa, []), ("_fb", fb, []), ("_fc", fc, []),
                     ("_use", use, [(1, "_g_Fns", DIR32), (6, "_g_Other", DIR32)]),
                     ("_store", store, [(2, "_g_Hook", DIR32), (6, store_fn, DIR32)])]
            funcs += list(more)
            data = [("_g_Fns", tb, trel, False),
                    ("_g_Other", b"\0\0\0\0" + struct.pack("<I", 0x55), [(0, "_fc")], False),
                    ("_g_Hook", b"\0\0\0\0", [], False)]
            return funcs, data

        self.funcs, self.data = program(fns, ours_store, extra)
        sfuncs, sdata = program(ship_fns, ship_store, ship_extra)
        obj, tat, dat = coff(self.funcs, self.data)
        self.obj = self.write("x.obj", obj)
        # ours: as the object has them
        self.text, self.dbytes, self.at = link(self.funcs, self.data, tat, dat)
        # shipped: functions in reverse order, data 0x20 higher, the
        # _g_Other right after _g_Fns (whatever length ours has)
        names = [f[0] for f in sfuncs]
        sfat, o = {}, 0
        for n in reversed(names):
            c = next(f[1] for f in sfuncs if f[0] == n)
            sfat[n] = o
            o += (len(c) + 15) & ~15
        sdat = {"_g_Fns": 0x20}
        sdat["_g_Other"] = 0x20 + len(sdata[0][1])
        sdat["_g_Hook"] = sdat["_g_Other"] + 8
        # (a .data of another size: no "same layout" shortcut)
        st, sd, self.sat = link(sfuncs, sdata, sfat, sdat, 0x240)
        self.ship = self.write("ship.exe", pe(st, sd))
        self.ours = self.write("ours.exe", pe(self.text, self.dbytes))
        self.map = self.write("ours.map", mapfile(
            self.at, {f[0] for f in self.funcs}).encode())
        self.pairs = [(self.sat[f[0]], "identical", "x.obj", f[0]) for f in self.funcs
                      if f[0] in self.sat]
        if pairs_swap:
            a, b = pairs_swap
            pa = {p[3]: p for p in self.pairs}
            self.pairs = [p for p in self.pairs if p[3] not in (a, b)] + [
                (pa[b][0], "identical", "x.obj", a), (pa[a][0], "identical", "x.obj", b)]

    def write(self, name, data):
        p = os.path.join(self.tmp, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def check(self, ours=None):
        return dt.Check("T.exe", self.ship, ours or self.ours, self.map, [self.obj],
                        self.pairs).run()

    def flipped(self, table, entry, fn):
        """A copy of our image with one entry of a table set to fn."""
        with open(self.ours, "rb") as f:
            d = bytearray(f.read())
        img = pv.Image(self.ours)
        va = self.at[table] + 4 * entry
        s = img.sec(va)
        struct.pack_into("<I", d, s[4] + va - s[1], self.at[fn])
        return self.write("flipped.exe", bytes(d))


class Tables(unittest.TestCase):
    def test_the_same_tables_pass(self):
        c = Fixture().check()
        self.assertEqual(dict(c.problems), {})
        self.assertEqual(c.stats["tables"], 2)
        self.assertEqual(c.stats["tables agree"], 2)

    def test_self_test_one_entry_flipped(self):
        # the self-test: one entry of a checked table set to another
        # function in a copy of our image
        f = Fixture()
        c = f.check(f.flipped("_g_Fns", 1, "_fc"))
        self.assertIn("_g_Fns", c.problems)
        self.assertTrue(any("+0x4 FUNC ours _fc" in l for l in c.problems["_g_Fns"]))

    def test_another_function_in_the_source(self):
        # g_ObjectTypeFns: our source names another function in one entry
        c = Fixture(fns=[("_fa", 0), ("_fc", 0), ("_fc", 0)],
                    ship_fns=[("_fa", 0), ("_fb", 0), ("_fc", 0)]).check()
        self.assertIn("_g_Fns", c.problems)

    def test_null_where_retail_points(self):
        # g_ModelRefType.m_pNext: NULL in ours, a pointer in retail
        c = Fixture(fns=[("_fa", 0), ("_fb", 0), (None, 0)],
                    ship_fns=[("_fa", 0), ("_fb", 0), ("_fc", 0)]).check()
        self.assertTrue(any("+0x8 VALUE" in l for l in c.problems.get("_g_Fns", ())))

    def test_one_entry_too_long(self):
        # d3d.ren g_ObjectHandlers: ours has a NULL entry more (8-byte
        # entries); the next retail object starts where ours goes on
        e = [("_fa", 0), (None, 1), ("_fb", 0), (None, 2), (None, 0), (None, 0)]
        c = Fixture(fns=e, ship_fns=e[:4]).check()
        self.assertTrue(any(l.startswith("LONG _g_Fns") for l in c.problems.get("_g_Fns", ())),
                        c.problems)

    def test_one_entry_too_short(self):
        # (8-byte entries: one entry of pointers more in retail is proof;
        # a table of single pointers needs two)
        c = Fixture(fns=[("_fa", 0), ("_fb", 0), ("_fb", 0), ("_fa", 0)],
                    ship_fns=[("_fa", 0), ("_fb", 0), ("_fb", 0), ("_fa", 0),
                              ("_fc", 0), ("_fc", 0)]).check()
        self.assertTrue(any(l.startswith("SHORT _g_Fns") for l in c.problems.get("_g_Fns", ())),
                        c.problems)

    def test_a_stored_function_address(self):
        c = Fixture(ours_store="_fb", ship_store="_fc").check()
        self.assertIn("imm:_store+0x6", c.problems)
        self.assertEqual(dict(Fixture().check().problems), {})

    def test_a_table_no_code_names_is_found_by_its_entries(self):
        # no _use: the shipped _g_Fns is found by its sequence of paired
        # functions, and a wrong entry still shows
        f = Fixture()
        f.pairs = [p for p in f.pairs if p[3] != "_use"]
        c = f.check()
        self.assertEqual(dict(c.problems), {})
        self.assertEqual(c.tables[0].method if c.tables[0].name == "_g_Fns" else
                         c.tables[1].method, "search")
        c = f.check(f.flipped("_g_Fns", 0, "_fc"))
        self.assertIn("_g_Fns", c.problems)

    def test_hashes_follow_the_symbols(self):
        f = Fixture()
        img, m = pv.Image(f.ours), pv.Map(f.map)
        a = dt.table_sha(img, m, f.at["_g_Fns"], 12)
        self.assertEqual(a, dt.table_sha(img, m, f.at["_g_Fns"], 12))
        img2 = pv.Image(f.flipped("_g_Fns", 1, "_fc"))
        self.assertNotEqual(a, dt.table_sha(img2, m, f.at["_g_Fns"], 12))


class Pairs(unittest.TestCase):
    """Look-alikes: _cx calls _x and _cy calls _y, the same bytes with the
    call masked. _x and _y are not paired (a C runtime function progress.py
    does not place): they are judged by their bodies."""

    def fixture(self, swap):
        x, y = body(11), body(12)
        cmp_ = b"\xe8\0\0\0\0" + body(13, 30)
        extra = [("_cx", cmp_, [(1, "_x", REL32)]), ("_cy", cmp_, [(1, "_y", REL32)]),
                 ("_x", x, []), ("_y", y, [])]
        f = Fixture(extra=extra, ship_extra=extra,
                    pairs_swap=("_cx", "_cy") if swap else False)
        f.pairs = [p for p in f.pairs if p[3] not in ("_x", "_y")]
        return f

    def test_a_swapped_pair_is_found(self):
        c = self.fixture(True).check()
        self.assertIn("pair:_cx", c.problems)
        self.assertIn("pair:_cy", c.problems)
        self.assertTrue(c.problems["pair:_cx"][0].startswith("SWAP"))

    def test_the_right_pairing_passes(self):
        self.assertEqual(dict(self.fixture(False).check().problems), {})

    def test_a_cycle_of_three_by_the_callers(self):
        # three look-alikes whose own operands say nothing; the identical
        # callers say which is which
        def J_cost(oa, sa, rl, oas):
            return (0, 0, 0)
        g = [("a", 1, 10, []), ("b", 2, 20, []), ("c", 3, 30, [])]
        refs = {1: {20: 1}, 2: {30: 1}, 3: {10: 2}}
        swaps, contra = pv.find_swaps([g], J_cost, refs)
        self.assertEqual(swaps[0][1], {"a": 20, "b": 30, "c": 10})
        self.assertEqual(contra, [])

    def test_no_clean_assignment_is_contradicted(self):
        g = [("a", 1, 10, []), ("b", 2, 20, [])]
        swaps, contra = pv.find_swaps([g], lambda *a: (1, 0, 0))
        self.assertEqual(swaps, [])
        self.assertEqual({c[0] for c in contra}, {"a", "b"})


class Known(unittest.TestCase):
    def test_load_and_prune(self):
        d = tempfile.mkdtemp(prefix="dtab-known-")
        os.makedirs(os.path.join(d, "progress"))
        p = os.path.join(d, dt.KNOWN)
        with open(p, "w") as f:
            f.write("## header\n\n# reason one\nT.exe\t_g_A\treason one\n"
                    "T.exe\tpair:_f\treason one\n\n# reason two\nT.exe\t_g_B\treason two\n")
        k = dt.load_known(d)
        self.assertEqual(set(k), {("T.exe", "_g_A"), ("T.exe", "pair:_f"), ("T.exe", "_g_B")})
        dt.write_known(d, {("T.exe", "_g_B")})
        text = open(p).read()
        self.assertNotIn("_g_B", text)
        self.assertNotIn("reason two", text)
        self.assertIn("_g_A", text)


class ProgressKey(unittest.TestCase):
    """progress.py with and without a target's `pair_swaps`: look-alikes
    whose callees nothing places (two C runtime functions) are placed by
    name order without the key, by what they call with it."""

    def score(self, keys):
        import test_scoring as ts
        import progress
        x, y = body(21), body(22)
        f = b"\xe8\0\0\0\0" + body(23, 48)
        root, calls = ts.Rows.caller(["_fx", "_fy"])
        # shipped: the copy that calls Y first, then the one calling X
        shipped = ts.Image([(0x000, "_x", x, []), (0x040, "_y", y, []),
                            (0x080, "_fy", f, [(1, "_y")]),
                            (0x0c0, "_fx", f, [(1, "_x")]),
                            (0x100, "_root", root, calls)])
        ours = ts.Image([(0x000, "_x", x, []), (0x040, "_y", y, []),
                         (0x080, "_fx", f, [(1, "_x")]),
                         (0x0c0, "_fy", f, [(1, "_y")])])
        obj = ts.coff_funcs([("_fx", f, [(1, "_x", REL32)]),
                             ("_fy", f, [(1, "_y", REL32)])])
        t = ts.Tmp()
        sp = t.write("ship.exe", ts.pe(shipped.text, shipped.rdata))
        op = t.write("ours.exe", ts.pe(ours.text, ours.rdata))
        objp = t.write("x.obj", obj)
        mp = t.write("ours.map", "".join(
            " 0001:%08x       %s %08x f   %s\n" % (
                a - ts.Image.BASE, n, a, "x.obj" if n in ("_fx", "_fy") else "LIBC:crt.obj")
            for n, a in sorted(ours.at.items(), key=lambda kv: kv[1])).encode())
        tgt = dict(label="T.exe", kind="image", shipped=sp, built=op, stem="T",
                   app=[(0x401000, 0x402000)], **keys)
        progress.BY_LABEL["T.exe"] = tgt
        for dct in (progress.PLACED_SYMS, progress.SMALL_SYMS):
            for k in [k for k in dct if k[0] == "T.exe"]:
                del dct[k]
        progress.NEAR_PAIRS[:] = [r for r in progress.NEAR_PAIRS if r[0] != "T.exe"]
        progress._rows_for_image(tgt, [objp], mp, None)
        return {n.split(":", 1)[1]: a for (l, a), n in progress.PLACED_SYMS.items()
                if l == "T.exe"}, shipped

    def test_without_the_key_nothing_moves(self):
        placed, shipped = self.score({})
        # (name order: the placement this key exists to correct)
        self.assertEqual(placed.get("_fx"), shipped.at["_fy"])

    def test_with_the_key_the_look_alikes_are_put_right(self):
        placed, shipped = self.score({"pair_swaps": True})
        self.assertEqual(placed.get("_fx"), shipped.at["_fx"])
        self.assertEqual(placed.get("_fy"), shipped.at["_fy"])


if __name__ == "__main__":
    unittest.main()
