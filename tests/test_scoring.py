"""Adversarial fixtures for the scoring tools: small synthetic objects and
images, each built to catch one way the oracle has been, or could be,
fooled.

    python3 -m unittest discover -s tools/tests     (from a project), or
    python3 -m unittest discover -s tests           (from tools/ itself)

Covered: a wrong float literal behind a masked relocation (fpconst.py); the
literal a relocation names (progress.py's _verify_literals); a
relocated `mov reg, imm32` after an `fstp st(0)` not taken for an x87
operand (fpconst.py, x86len.py); instruction lengths (x86len.py); an
interior match, a shared tail and a non-start hit (progress.py's
_resolve_overlaps); split tails merged into a near row only on proof
(progress.py's _merge_split_tails); whole-image identity through the time stamps but not
through a changed byte (progress.py, buildcmp.py); known and new data
differences (datacheck.py); a switch's jump table matched by the case
labels its entries name, not by its masked bytes (exematch.py), and a
start inside a near function's switch tables merged into it
(_merge_split_tails); end to end through _rows_for_image: a function
our link leaves out pairs only where nothing of our link does, long
look-alikes chosen by what they call and by their vtables' slots, or
identical nowhere, and a second run that starts from nothing; an
identical row that reads the wrong global, calls the wrong function or
passes another string near, a pooled literal compared by content, and a
global only one row names unproven (_verify_datarefs); and
enumfuncs' rule 4h (a start reached only by a tail jump or a loaded
address). Not covered here, by their nature: vtabcheck.py
and the region rules need a linked image and a map (tested against the
games' builds: see tools/README.md).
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

# progress.py reads a project's progress/targets.py at import: a stub
stub = types.ModuleType("targets")
stub.REFERENCE, stub.OUT, stub.DATA = "out/reference", "out/progress", "progress"
stub.TARGETS, stub.LIBS, stub.DRIVER_OBJS, stub.SHIPPED_ENV = [], [], set(), None
sys.modules.setdefault("targets", stub)

import fpconst  # noqa: E402
import progress  # noqa: E402
import x86len  # noqa: E402
import datacheck  # noqa: E402

DIR32 = 6


def coff(code, relocs, rdata):
    """A COFF object: .text holding one function `_f` (code), .rdata holding
    `_lit` (rdata), and DIR32 relocations at the given .text offsets, all to
    `_lit`."""
    nsec = 2
    hdr = 20
    sh = hdr + 40 * nsec
    text_p = sh
    rel_p = text_p + len(code)
    rdata_p = rel_p + 10 * len(relocs)
    sym_p = rdata_p + len(rdata)
    syms = [(b"_f", 0, 1, 0x20, 2), (b"_lit", 0, 2, 0, 2)]
    out = bytearray(struct.pack("<HHIIIHH", 0x14C, nsec, 0, sym_p, len(syms), 0, 0))
    out += struct.pack("<8sIIIIIIHHI", b".text", 0, 0, len(code), text_p, rel_p, 0,
                       len(relocs), 0, 0x60000020)
    out += struct.pack("<8sIIIIIIHHI", b".rdata", 0, 0, len(rdata), rdata_p, 0, 0,
                       0, 0, 0x40000040)
    out += code
    for off in relocs:
        out += struct.pack("<IIH", off, 1, DIR32)
    out += rdata
    for name, val, sec, typ, st in syms:
        out += struct.pack("<8sIhHBB", name, val, sec, typ, st, 0)
    out += struct.pack("<I", 4)          # an empty string table
    return bytes(out)


def pe(text, rdata, base=0x400000, stamp=0):
    """A minimal PE image: .text at base+0x1000, .rdata at base+0x2000."""
    out = bytearray(0x200)
    out[0:2] = b"MZ"
    struct.pack_into("<I", out, 0x3C, 0x40)
    out[0x40:0x44] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", out, 0x44, 0x14C, 2, stamp, 0, 0, 0xE0, 0x102)
    o = 0x58
    struct.pack_into("<H", out, o, 0x10B)
    struct.pack_into("<I", out, o + 16, 0x1000)
    struct.pack_into("<I", out, o + 28, base)
    struct.pack_into("<II", out, o + 32, 0x1000, 0x200)
    struct.pack_into("<I", out, o + 56, 0x3000)
    struct.pack_into("<I", out, o + 60, 0x200)
    struct.pack_into("<I", out, o + 92, 16)
    s = o + 0xE0
    tsz = (len(text) + 0x1FF) & ~0x1FF
    rsz = (len(rdata) + 0x1FF) & ~0x1FF
    struct.pack_into("<8sIIIIIIHHI", out, s, b".text", len(text), 0x1000, tsz,
                     0x200, 0, 0, 0, 0, 0x60000020)
    struct.pack_into("<8sIIIIIIHHI", out, s + 40, b".rdata", len(rdata), 0x2000,
                     rsz, 0x200 + tsz, 0, 0, 0, 0, 0x40000040)
    out += text.ljust(tsz, b"\xcc") + rdata.ljust(rsz, b"\0")
    return bytes(out)


class Tmp:
    def __init__(self):
        self.d = tempfile.mkdtemp()

    def write(self, name, data):
        p = os.path.join(self.d, name)
        with open(p, "wb") as f:
            f.write(data)
        return p


FILLER = bytes.fromhex("d9c0d9c0d9c0d9c0ddd8ddd8ddd8ddd8") + b"\xc3"


class FloatConstants(unittest.TestCase):
    def run_case(self, obj_lit, img_lit, prefix=b"\xd9\x05"):
        # fld dword [lit] ; filler ; ret
        code = prefix + b"\0\0\0\0" + FILLER
        t = Tmp()
        o = t.write("f.obj", coff(code, [len(prefix)], struct.pack("<f", obj_lit)))
        img_code = prefix + struct.pack("<I", 0x402000) + FILLER
        p = t.write("img.exe", pe(img_code, struct.pack("<f", img_lit)))
        import io
        return fpconst.check(p, [o], out=io.StringIO())

    def test_wrong_literal_is_caught(self):
        checked, bad, _u = self.run_case(1.0, 0.001)
        self.assertEqual((checked, bad), (1, 1))

    def test_right_literal_passes(self):
        checked, bad, _u = self.run_case(0.001, 0.001)
        self.assertEqual((checked, bad), (1, 0))

    def test_mov_after_fstp_is_not_an_x87_operand(self):
        # `fstp st(0)` (dd d8) then `mov esi, imm32`: the byte before the
        # field is d8, which the old checker took for an x87 opcode
        checked, bad, _u = self.run_case(1.0, 0.001, prefix=b"\xdd\xd8\xbe")
        self.assertEqual((checked, bad), (0, 0))


class Literals(unittest.TestCase):
    """What _verify_literals reads: the length of the literal a symbol
    names, and the symbol and addend of each relocation."""

    def test_literal_sizes(self):
        size = progress._literal_size
        self.assertEqual(size("??_C@_0L@KLLA@CPlayerObj?$AA@"), 11)
        self.assertEqual(size("??_C@_04JFPK@Body?$AA@"), 5)
        self.assertEqual(size("??_C@_0BI@BCAA@AISpatialRepresentation?$AA@"),
                         24)
        self.assertEqual(size("__real@4@3ff9a3d70a0000000000"), 4)
        self.assertEqual(size("__real@8@3fffc90fdb0000000000"), 8)
        self.assertEqual(size("__real@3f800000"), 4)
        self.assertEqual(size("__real@3ff0000000000000"), 8)
        self.assertIsNone(size("?_M_list@?$_Stl_prime@_N@_STL@@2QBKB"))

    def test_relocation_targets(self):
        # push lit ; push lit+4 ; ret: the second is not the literal
        code = b"\x68\0\0\0\0\x68\x04\0\0\0\xc3"
        from exematch import parse_obj_masked
        targets = {}
        parse_obj_masked(coff(code, [1, 6], b"Body\0\0\0\0"), {}, targets)
        self.assertEqual(targets["_f"], {1: ("_lit", 0), 6: ("_lit", 4)})


class Lengths(unittest.TestCase):
    def test_lengths(self):
        cases = [
            ("d905" + "00" * 4, 6, 2),        # fld dword [abs32]
            ("ddd8", 2, None),                # fstp st(0)
            ("be" + "00" * 4, 5, None),       # mov esi, imm32
            ("8b442404", 4, 3),               # mov eax, [esp+4] (disp8)
            ("c7058c000000" + "00" * 4, 10, 2),  # mov dword [abs], imm32
            ("0fb6c0", 3, None),              # movzx eax, al
            ("66c7050000000001 00".replace(" ", ""), 9, 3),  # mov word [abs], imm16
            ("e8" + "00" * 4, 5, None),       # call rel32
            ("0f84" + "00" * 4, 6, None),     # je rel32
        ]
        for hexs, n, disp in cases:
            ins = x86len.decode(bytes.fromhex(hexs), 0)
            self.assertIsNotNone(ins, hexs)
            self.assertEqual(ins.length, n, hexs)
            self.assertEqual(ins.disp_off, disp, hexs)


class Overlaps(unittest.TestCase):
    def resolve(self, matched, starts, names=None, placed=()):
        progress.PLACED_SYMS.clear()
        for a, n in (names or {}).items():
            progress.PLACED_SYMS[("T", a)] = n
        progress._resolve_overlaps("T", matched, set(placed), set(starts), {},
                                   {}, {}, lambda *a: iter(()), b"", 0)
        return matched

    def test_interior_match_is_dropped(self):
        m = self.resolve({0x1000: 91, 0x1014: 71, 0x101e: 61}, starts={0x1000})
        self.assertEqual(m, {0x1000: 91})

    def test_shared_tail_is_clipped_not_dropped(self):
        m = self.resolve({0x1000: 21, 0x100c: 247}, starts={0x1000, 0x100c})
        self.assertEqual(m, {0x1000: 12, 0x100c: 247})

    def test_start_beats_a_longer_non_start(self):
        m = self.resolve({0x0ff8: 40, 0x1000: 16}, starts={0x1000})
        self.assertEqual(m, {0x1000: 16})

    def test_no_byte_counted_twice(self):
        m = self.resolve({0x1000: 30, 0x1008: 8, 0x1010: 40, 0x1030: 4},
                         starts={0x1000, 0x1010, 0x1030})
        spans = sorted((a, a + n) for a, n in m.items())
        for (a0, e0), (a1, _e1) in zip(spans, spans[1:]):
            self.assertLessEqual(e0, a1)


class SplitTails(unittest.TestCase):
    """progress.py's _merge_split_tails: a start the flow from the row in
    front of it reaches is merged only into a near row whose function of
    ours is long enough to reach it."""
    TVA = 0x1000
    TGT = {"label": "T", "app": [(0x1000, 0x2000)]}

    def merge(self, text, starts, sizes, paired, funcs):
        progress.SPLIT_TAILS.clear()
        sizes = dict(sizes)
        out = progress._merge_split_tails(self.TGT, "T", text, self.TVA,
                                          list(starts), sizes, {}, paired,
                                          set(), funcs, False)
        return out, sizes

    def test_conditional_jump_target_is_a_tail(self):
        # 0: test eax,eax; jne +3; xor eax,eax; ret | 7: mov eax,1; ret
        text = bytes.fromhex("85c0750331c0c3" "b801000000c3")
        out, sizes = self.merge(text, [0x1000, 0x1007], {0x1000: 7,
                                0x1007: 6}, {0x1000: "f"},
                                {"f": (text, set())})
        self.assertEqual(out, [0x1000])
        self.assertEqual(sizes[0x1000], 13)

    def test_inside_an_instruction_is_a_tail(self):
        # 0: mov eax,0x0000c3c3 (b8 c3 c3 00 00): a start at 2 is inside it
        text = bytes.fromhex("b8c3c30000c3")
        out, _s = self.merge(text, [0x1000, 0x1002], {0x1000: 2, 0x1002: 4},
                             {0x1000: "f"}, {"f": (text, set())})
        self.assertEqual(out, [0x1000])

    def test_unconditional_jump_is_no_proof(self):
        # 0: jmp +0 (a tail call to the next function) | 2: ret
        text = bytes.fromhex("eb00c3")
        out, _s = self.merge(text, [0x1000, 0x1002], {0x1000: 2, 0x1002: 1},
                             {0x1000: "f"}, {"f": (text, set())})
        self.assertEqual(out, [0x1000, 0x1002])

    def test_after_a_call_is_no_proof(self):
        # 0: call (may not return) | 5: ret
        text = bytes.fromhex("e800000000c3")
        out, _s = self.merge(text, [0x1000, 0x1005], {0x1000: 5, 0x1005: 1},
                             {0x1000: "f"}, {"f": (text, set())})
        self.assertEqual(out, [0x1000, 0x1005])

    def test_ours_too_short_keeps_the_tail(self):
        text = bytes.fromhex("85c0750331c0c3" "b801000000c3")
        out, _s = self.merge(text, [0x1000, 0x1007], {0x1000: 7, 0x1007: 6},
                             {0x1000: "f"}, {"f": (text[:7], set())})
        self.assertEqual(out, [0x1000, 0x1007])

    def test_not_near_keeps_the_tail(self):
        text = bytes.fromhex("85c0750331c0c3" "b801000000c3")
        out, _s = self.merge(text, [0x1000, 0x1007], {0x1000: 7, 0x1007: 6},
                             {}, {"f": (text, set())})
        self.assertEqual(out, [0x1000, 0x1007])


    def switch(self):
        """A switch whose byte index table the enumeration cut: 0: the
        code, 0x24: the jump table (cases 0x18, 0x1e), 0x2c: its byte
        index table (6 bytes), 0x32: the next function."""
        tva = self.TVA
        code = bytes.fromhex("8b442404" "83f805" "7715" "33c9" "8a88") + \
            struct.pack("<I", tva + 0x2C) + bytes.fromhex("ff248d") + \
            struct.pack("<I", tva + 0x24) + \
            bytes.fromhex("b801000000c3" "33c0c3" "909090") + \
            struct.pack("<II", tva + 0x18, tva + 0x1E) + \
            bytes.fromhex("000101000100")
        return code, code + bytes.fromhex("33c0c3")

    def test_inside_the_switch_tables_is_a_tail(self):
        code, text = self.switch()
        out, sizes = self.merge(text, [0x1000, 0x102f, 0x1032],
                                {0x1000: 0x2f, 0x102f: 3, 0x1032: 3},
                                {0x1000: "f"}, {"f": (code, set())})
        self.assertEqual(out, [0x1000, 0x1032])
        self.assertEqual(sizes[0x1000], 0x32)
        self.assertEqual(progress.SPLIT_TAILS[-1][4], "table")

    def test_a_row_past_the_switch_tables_keeps_the_tail(self):
        # the row runs on into the next function: not only the tables
        code, text = self.switch()
        out, _s = self.merge(text, [0x1000, 0x102f],
                             {0x1000: 0x2f, 0x102f: 6},
                             {0x1000: "f"}, {"f": (code, set())})
        self.assertEqual(out, [0x1000, 0x102f])


class JumpTables(unittest.TestCase):
    """exematch's self-references: a switch's jump table matches where
    each entry names the matching case label of the function at that
    address, not by its masked bytes."""
    BASE = 0x401000

    def obj(self):
        # 0: mov eax,[esp+4]; cmp eax,1; ja 0x16; jmp [eax*4+$Ltab]
        # 0x10: case 0: mov eax,1; ret   0x16: case 1: xor eax,eax; ret
        # 0x1c: $Ltab: dd $L0, $L1
        code = bytes.fromhex("8b442404" "83f801" "770d" "ff2485") + \
            b"\0" * 4 + bytes.fromhex("b801000000c3" "33c0c3" "909090") + \
            b"\0" * 8
        syms = [(b"_f", 0, 0x20, 2), (b"$Ltab", 0x1C, 0, 6),
                (b"$L0", 0x10, 0, 6), (b"$L1", 0x16, 0, 6)]
        relocs = [(0x0C, 1), (0x1C, 2), (0x20, 3)]
        sym_p = 20 + 40 + len(code) + 10 * len(relocs)
        out = bytearray(struct.pack("<HHIIIHH", 0x14C, 1, 0, sym_p, len(syms),
                                    0, 0))
        out += struct.pack("<8sIIIIIIHHI", b".text", 0, 0, len(code), 60,
                           60 + len(code), 0, len(relocs), 0, 0x60000020)
        out += code
        for off, sym in relocs:
            out += struct.pack("<IIH", off, sym, DIR32)
        for name, val, typ, st in syms:
            out += struct.pack("<8sIhHBB", name, val, 1, typ, st, 0)
        out += struct.pack("<I", 4)
        from exematch import parse_obj_masked
        return parse_obj_masked(bytes(out))["_f"]

    def linked(self, at, tab, cases):
        code = bytearray(bytes.fromhex("8b442404" "83f801" "770d" "ff2485") +
                         struct.pack("<I", tab) +
                         bytes.fromhex("b801000000c3" "33c0c3" "909090") +
                         struct.pack("<II", *cases))
        return bytes(code)

    def hits(self, text):
        from exematch import find
        code, mask = self.obj()
        return list(find(text, self.BASE, code, mask))

    def test_self_references(self):
        _code, mask = self.obj()
        self.assertEqual(mask.selfrefs, {0x0C: (True, 0x1C),
                                         0x1C: (True, 0x10),
                                         0x20: (True, 0x16)})

    def test_another_builds_copy_is_off_by_one_amount(self):
        # a target's `readable` pages: another build's bytes copied to the
        # shipped address; its table names its cases at that build's
        # address, all of them 0x30 lower
        b = self.BASE
        text = self.linked(b, b - 0x30 + 0x1C, (b - 0x30 + 0x10,
                                                b - 0x30 + 0x16))
        from exematch import find
        code, mask = self.obj()
        self.assertEqual(self.hits(text), [])
        self.assertEqual(list(find(text, b, code, mask, lambda a: True)), [b])
        text = self.linked(b, b - 0x30 + 0x1C, (b - 0x30 + 0x16,
                                                b - 0x30 + 0x10))
        self.assertEqual(list(find(text, b, code, mask, lambda a: True)), [])

    def test_recursive_call_through_a_thunk(self):
        # an incremental link's recursive call: to the function's own
        # `jmp rel32` thunk, which is the same place; to another, it is not
        from exematch import Mask, find
        b = self.BASE
        # 0: a thunk, jmp 0x10 | 0x10: f: call f; xor eax,eax; ret ...
        code = bytes.fromhex("e8fbffffff") + bytes.fromhex("33c0c3d9c0d9c0d9c0c3")
        mask = Mask(range(1, 5), {1: (False, 0)})
        thunk = bytes.fromhex("e90b000000") + b"\xcc" * 11      # jmp +0x0b -> 0x10
        direct = bytes.fromhex("e8fbffffff") + code[5:]
        via = bytes.fromhex("e8ebffffff") + code[5:]           # call 0x0
        self.assertEqual(list(find(thunk + direct, b, code, mask)), [b + 0x10])
        self.assertEqual(list(find(thunk + via, b, code, mask)), [b + 0x10])
        other = bytes.fromhex("e90b010000") + b"\xcc" * 11      # elsewhere
        self.assertEqual(list(find(other + via, b, code, mask)), [])

    def test_entries_naming_its_cases_match(self):
        b = self.BASE
        text = self.linked(b, b + 0x1C, (b + 0x10, b + 0x16))
        self.assertEqual(self.hits(text), [b])

    def test_entries_naming_other_cases_do_not(self):
        b = self.BASE
        text = self.linked(b, b + 0x1C, (b + 0x16, b + 0x10))
        self.assertEqual(self.hits(text), [])

    def test_a_copy_naming_another_function_does_not(self):
        # the same bytes at 0x40, so its table names the first copy's cases
        b = self.BASE
        one = self.linked(b, b + 0x1C, (b + 0x10, b + 0x16))
        text = one.ljust(0x40, b"\xcc") + one
        self.assertEqual(self.hits(text), [b])


class WholeImage(unittest.TestCase):
    def test_time_stamps_only(self):
        t = Tmp()
        text = b"\x55\x8b\xec\x5d\xc3"
        a = t.write("a.exe", pe(text, b"x" * 8, stamp=1))
        b = t.write("b.exe", pe(text, b"x" * 8, stamp=2))
        c = t.write("c.exe", pe(text, b"y" * 8, stamp=1))
        old = progress.REPO
        progress.REPO = "/"
        try:
            self.assertTrue(progress.whole_image_identical({"shipped": a}, b))
            self.assertFalse(progress.whole_image_identical({"shipped": a}, c))
        finally:
            progress.REPO = old


class DataCheck(unittest.TestCase):
    def test_known_and_new(self):
        import collections
        diff = {("x.dll", "retail"): collections.Counter({"a": 1, "b": 2}),
                ("x.dll", "ours"): collections.Counter()}
        known = [("x.dll", "retail", "a", "#"), ("x.dll", "retail", "b", "#"),
                 ("x.dll", "retail", "gone", "#")]
        new, fixed = datacheck.compare(diff, known)
        self.assertEqual(dict(new), {("x.dll", "retail", "b"): 1})
        self.assertEqual(dict(fixed), {("x.dll", "retail", "gone"): 1})

    def test_wildcard(self):
        import collections
        diff = {("x.dll", "retail"): collections.Counter({"a": 3})}
        new, _f = datacheck.compare(diff, [("x.dll", "retail", "*", "#")])
        self.assertFalse(new)


if __name__ == "__main__":
    unittest.main()


REL32 = 0x14


def coff_funcs(funcs, packed=(), statics=()):
    """A COFF object: one .text section that holds each function of
    `funcs`, [(name, code, [(offset, symbol, relocation type)])], at a
    16-aligned offset (0xCC between them). A function named in `packed`
    starts directly after the function in front of it (an icl register
    entry `X.` after its stack entry `X`). A symbol a relocation names
    that no function defines is an external, or a static of `statics`,
    [(name, size)], which a .bss section holds in this order."""
    text, at = bytearray(), {}
    for name, code, _r in funcs:
        if name not in packed:
            text += b"\xcc" * (-len(text) % 16)
        at[name] = len(text)
        text += code
    bss, bss_size = {}, 0
    for n, size in statics:
        bss[n] = bss_size
        bss_size += size
    names = [n for n, _c, _r in funcs] + list(bss)
    for _n, _c, rel in funcs:
        for _o, s, _k in rel:
            if s not in names:
                names.append(s)
    strtab = bytearray(b"\0\0\0\0")
    syms = bytearray()
    for n in names:
        b = n.encode()
        if len(b) <= 8:
            raw = b.ljust(8, b"\0")
        else:
            raw = struct.pack("<II", 0, len(strtab))
            strtab += b + b"\0"
        if n in bss:
            syms += raw + struct.pack("<IhHBB", bss[n], 2, 0, 3, 0)
            continue
        sec = 1 if n in at else 0
        syms += raw + struct.pack("<IhHBB", at.get(n, 0), sec, 0x20, 2, 0)
    struct.pack_into("<I", strtab, 0, len(strtab))
    relocs = bytearray()
    nrel = 0
    for n, _c, rel in funcs:
        for o, s, k in rel:
            relocs += struct.pack("<IIH", at[n] + o, names.index(s), k)
            nrel += 1
    nsec = 2 if bss else 1
    text_p = 20 + 40 * nsec
    rel_p = text_p + len(text)
    sym_p = rel_p + len(relocs)
    out = bytearray(struct.pack("<HHIIIHH", 0x14C, nsec, 0, sym_p, len(names),
                                0, 0))
    out += struct.pack("<8sIIIIIIHHI", b".text", 0, 0, len(text), text_p,
                       rel_p, 0, nrel, 0, 0x60000020)
    if bss:
        out += struct.pack("<8sIIIIIIHHI", b".bss", 0, 0, bss_size, 0, 0, 0,
                           0, 0, 0xC0000080)
    out += text + relocs + syms + strtab
    return bytes(out)


def body(seed, n=40):
    """`n` bytes of straight-line code, different for each seed (x87
    register moves and `mov eax, imm32`), ending in `ret`."""
    out = bytearray()
    while len(out) < n - 6:
        out += bytes([0xB8]) + struct.pack("<I", (seed * 2654435761 +
                                                  len(out)) & 0x7FFFFFFF)
    return bytes(out[:n - 1]).ljust(n - 1, b"\x90").replace(
        b"\x90", b"\xd9") + b"\xc3"


class Image:
    """A shipped image or our link of one: functions placed at fixed
    offsets in .text (base 0x400000, .text at 0x401000), each call a
    `call rel32` to another of them."""
    BASE = 0x401000

    def __init__(self, layout, size=0x400):
        # layout: [(offset, name, code, [(offset in code, callee)])]
        self.at = {n: self.BASE + o for o, n, _c, _r in layout}
        text = bytearray(b"\xcc" * size)
        for o, n, code, calls in layout:
            text[o:o + len(code)] = code
            for co, callee in calls:
                struct.pack_into("<i", text, o + co,
                                 self.at[callee] - (self.BASE + o + co + 4))
        self.text = bytes(text)
        self.rdata = b"\0" * 16
        self.data_syms = {}          # name -> address, for the map


class Rows(unittest.TestCase):
    """_rows_for_image end to end: a shipped image, our objects, our
    linked image and its map."""

    def score(self, shipped, ours, objs, keys=None):
        """shipped, ours: Image. objs: {file name: coff bytes}. The map
        lists what `ours` places, under the object that defines it.
        `keys`: more target keys (e.g. icl_stack_entries)."""
        t = Tmp()
        sp = t.write("ship.exe", pe(shipped.text, shipped.rdata))
        op = t.write("ours.exe", pe(ours.text, ours.rdata))
        paths = [t.write(n, d) for n, d in objs.items()]
        owner = {}
        from exematch import parse_obj_masked
        for n, d in objs.items():
            for f in parse_obj_masked(d):
                owner.setdefault(f, n)
        mp = t.write("ours.map", "".join(
            " 0001:%08x       %s %08x f   %s\n" % (a - Image.BASE, n, a,
                                                   owner[n])
            for n, a in sorted(ours.at.items(), key=lambda kv: kv[1])
            if n in owner).encode() + "".join(
            " 0002:%08x       %s %08x     x.obj\n" % (a - 0x402000, n, a)
            for n, a in sorted(ours.data_syms.items())).encode())
        tgt = dict(label="T.exe", kind="image", shipped=sp, built=op,
                   stem="T", app=[(0x401000, 0x402000)], **(keys or {}))
        progress.BY_LABEL["T.exe"] = tgt
        for d in (progress.PLACED_SYMS, progress.SMALL_SYMS):
            for k in [k for k in d if k[0] == "T.exe"]:
                del d[k]
        progress.NEAR_PAIRS[:] = [r for r in progress.NEAR_PAIRS
                                  if r[0] != "T.exe"]
        self.last = (paths, mp, None)
        rows = progress._rows_for_image(tgt, paths, mp, None)
        status = {int(n[4:], 16): st for _l, n, _s, st in rows
                  if n.startswith("sub_")}
        near = {r[1]: r[3].split(":", 1)[1] for r in progress.NEAR_PAIRS
                if r[0] == "T.exe"}
        ident = {a: n.split(":", 1)[1]
                 for (l, a), n in progress.PLACED_SYMS.items()
                 if l == "T.exe" and status.get(a) == "identical"}
        return status, near, ident, rows

    @staticmethod
    def caller(names):
        """A function that calls each of `names` (so each is a start)."""
        code = bytearray()
        for i, _n in enumerate(names):
            code += b"\xe8\0\0\0\0"
        code += b"\xc3"
        return bytes(code), [(1 + 5 * i, n) for i, n in enumerate(names)]

    def test_inlined_is_its_own_status_and_needs_the_size(self):
        # P has no counterpart in our image. inlined.csv says that our
        # compiler expands it; a row with another size proves nothing.
        a, b, p = body(1), body(2), body(3, 64)
        root, calls = self.caller(["_a", "_p", "_b"])
        shipped = Image([(0x000, "_a", a, []), (0x040, "_p", p, []),
                         (0x080, "_b", b, []), (0x100, "_root", root, calls)])
        ours = Image([(0x000, "_a", a, []), (0x080, "_b", b, [])])
        objs = {"x.obj": coff_funcs([("_a", a, []), ("_b", b, [])])}
        t = Tmp()
        old = progress.DATA
        try:
            for size, want in ((64, "inlined"), (60, "todo")):
                progress.DATA = os.path.dirname(t.write(
                    "inlined.csv", ("image,addr,size,ours\n"
                                    "T.exe,0x00401040,%d,x.obj:_p\n"
                                    "U.exe,0x00401000,64,x.obj:_a\n"
                                    % size).encode()))
                status = self.score(shipped, ours, objs)[0]
                self.assertEqual(status[0x401040], want)
                self.assertEqual(status[0x401000], "identical")
        finally:
            progress.DATA = old

    def test_unlinked_code_takes_no_address_from_linked_code(self):
        # A, B: identical in both images (the anchors). P: the shipped
        # function between them. L: ours of it, in our link between A and
        # B, too different to pair by content. U: a function our link
        # leaves out, whose bytes agree with P's on more than half: by
        # content it would take P, and L would stay unplaced.
        a, b = body(1), body(2)
        p = body(3, 64)
        u = bytearray(p)
        for i in range(0, 64, 7):
            u[i] ^= 0x01             # agrees on most bytes, matches nowhere
        u[-1] = 0xC3
        l = body(4, 56)
        root, calls = self.caller(["_a", "_p", "_b"])
        shipped = Image([(0x000, "_a", a, []), (0x040, "_p", p, []),
                         (0x080, "_b", b, []), (0x100, "_root", root, calls)])
        ours = Image([(0x000, "_a", a, []), (0x040, "_l", l, []),
                      (0x080, "_b", b, [])])
        objs = {"x.obj": coff_funcs([("_a", a, []), ("_l", l, []),
                                     ("_b", b, [])]),
                "y.obj": coff_funcs([("_u", bytes(u), [])])}
        status, near, ident, rows = self.score(shipped, ours, objs)
        p_at = shipped.at["_p"]
        self.assertEqual(ident.get(shipped.at["_a"]), "_a")
        self.assertEqual(status.get(p_at), "near")
        self.assertEqual(near.get(p_at), "_l")
        self.assertNotIn(("T.exe", "y.obj:_u", len(u), "near"), rows)
        self.assertFalse(any(n.endswith(":_l") and st == "unplaced"
                             for _l, n, _s, st in rows))

    def test_unlinked_code_pairs_where_nothing_linked_does(self):
        # the same U, with nothing of our link for P: it pairs there
        a, b = body(1), body(2)
        p = body(3, 64)
        u = bytearray(p)
        for i in range(0, 64, 7):
            u[i] ^= 0x01
        u[-1] = 0xC3
        root, calls = self.caller(["_a", "_p", "_b"])
        shipped = Image([(0x000, "_a", a, []), (0x040, "_p", p, []),
                         (0x080, "_b", b, []), (0x100, "_root", root, calls)])
        ours = Image([(0x000, "_a", a, []), (0x080, "_b", b, [])])
        objs = {"x.obj": coff_funcs([("_a", a, []), ("_b", b, [])]),
                "y.obj": coff_funcs([("_u", bytes(u), [])])}
        status, near, _ident, _rows = self.score(shipped, ours, objs)
        self.assertEqual(near.get(shipped.at["_p"]), "_u")

    def look_alikes(self, ours_calls):
        """Two shipped copies of one shape, F1 calling X and F2 calling Y
        (X and Y unique). Ours: X, Y and one copy calling `ours_calls`."""
        x, y = body(5), body(6)
        f = b"\xe8\0\0\0\0" + body(7, 48)
        root, calls = self.caller(["_f1", "_f2"])
        shipped = Image([(0x000, "_x", x, []), (0x040, "_y", y, []),
                         (0x080, "_f1", f, [(1, "_x")]),
                         (0x0c0, "_f2", f, [(1, "_y")]),
                         (0x100, "_root", root, calls)])
        ours = Image([(0x000, "_x", x, []), (0x040, "_y", y, []),
                      (0x080, "_f", f, [(1, ours_calls)])])
        objs = {"x.obj": coff_funcs([("_x", x, []), ("_y", y, []),
                                     ("_f", f, [(1, ours_calls, REL32)])])}
        return shipped, self.score(shipped, ours, objs)

    def test_look_alikes_are_chosen_by_what_they_call(self):
        # name order and the object's anchors put ours at F1, which
        # calls X; ours calls Y, so it is F2
        shipped, (status, _near, ident, _rows) = self.look_alikes("_y")
        self.assertEqual(ident.get(shipped.at["_f2"]), "_f")
        self.assertNotEqual(status.get(shipped.at["_f1"]), "identical")
        shipped, (status, _near, ident, _rows) = self.look_alikes("_x")
        self.assertEqual(ident.get(shipped.at["_f1"]), "_f")
        self.assertNotEqual(status.get(shipped.at["_f2"]), "identical")

    def test_a_second_run_starts_from_nothing(self):
        # three shipped copies (calling X, Y and Z), two of ours (calling Y
        # and X), scored twice as an image with remainders is: the second
        # run must not keep the first run's names at the addresses
        x, y, z = body(5), body(6), body(8)
        f = b"\xe8\0\0\0\0" + body(7, 48)
        root, calls = self.caller(["_h1", "_h2", "_h3", "_z"])
        shipped = Image([(0x000, "_x", x, []), (0x040, "_y", y, []),
                         (0x080, "_h1", f, [(1, "_y")]),
                         (0x0c0, "_h2", f, [(1, "_x")]),
                         (0x100, "_h3", f, [(1, "_z")]),
                         (0x140, "_root", root, calls),
                         (0x180, "_z", z, [])])
        ours = Image([(0x000, "_x", x, []), (0x040, "_y", y, []),
                      (0x080, "_g1", f, [(1, "_x")]),
                      (0x0c0, "_g2", f, [(1, "_y")]),
                      (0x100, "_z", z, [])])
        objs = {"x.obj": coff_funcs([("_x", x, []), ("_y", y, []),
                                     ("_g1", f, [(1, "_x", REL32)]),
                                     ("_g2", f, [(1, "_y", REL32)]),
                                     ("_z", z, [])])}
        first = self.score(shipped, ours, objs)
        tgt = progress.BY_LABEL["T.exe"]
        rows = progress._rows_for_image(tgt, *self.last)
        self.assertEqual(sorted(rows), sorted(first[3]))
        self.assertEqual(first[2].get(shipped.at["_h1"]), "_g2")
        self.assertEqual(first[2].get(shipped.at["_h2"]), "_g1")
        self.assertNotEqual(first[0].get(shipped.at["_h3"]), "identical")

    def test_look_alikes_are_chosen_by_their_vtables(self):
        # two shipped copies of a constructor shape, each storing its own
        # class's vtable; the vtables are different in one slot, `mov
        # eax, 4; ret` against `mov eax, 8; ret` (a GetType). Ours stores
        # the vtable whose slot is ours of the second: it is the second
        # copy, though nothing maps either vtable
        g4, g8 = bytes.fromhex("b804000000c3"), bytes.fromhex("b808000000c3")
        f = bytes.fromhex("c701") + b"\0" * 4 + body(7, 48)
        root, calls = self.caller(["_c1", "_c2"])
        shipped = Image([(0x000, "_g4", g4, []), (0x010, "_g8", g8, []),
                         (0x080, "_c1", f, []), (0x0c0, "_c2", f, []),
                         (0x100, "_root", root, calls)])
        text = bytearray(shipped.text)
        struct.pack_into("<I", text, 0x082, 0x402000)
        struct.pack_into("<I", text, 0x0c2, 0x402010)
        shipped.text = bytes(text)
        shipped.rdata = struct.pack("<IIII", shipped.at["_g4"], 0, 0, 0) + \
            struct.pack("<IIII", shipped.at["_g8"], 0, 0, 0)
        ours = Image([(0x010, "_g8", g8, []), (0x080, "_c", f, [])])
        text = bytearray(ours.text)
        struct.pack_into("<I", text, 0x082, 0x402000)
        ours.text = bytes(text)
        ours.rdata = struct.pack("<IIII", ours.at["_g8"], 0, 0, 0)
        ours.data_syms = {"??_7B@@6B@": 0x402000}
        objs = {"x.obj": coff_funcs([("_g8", g8, []),
                                     ("_c", f, [(2, "??_7B@@6B@", DIR32)])])}
        status, _near, ident, _rows = self.score(shipped, ours, objs)
        self.assertEqual(ident.get(shipped.at["_c2"]), "_c")
        self.assertNotEqual(status.get(shipped.at["_c1"]), "identical")

    def test_functions_the_shipped_link_folds_are_one(self):
        # two functions of ours with the same bytes, both calling X: the
        # shipped link's /OPT:ICF keeps one copy (F1). F2 calls Y. One of
        # ours is identical at F1, the other is the same function (not
        # unplaced, nor paired near at F2, which is a function we lack)
        x, y = body(5), body(6)
        f = b"\xe8\0\0\0\0" + body(7, 48)
        root, calls = self.caller(["_f1", "_f2"])
        shipped = Image([(0x000, "_x", x, []), (0x040, "_y", y, []),
                         (0x080, "_f1", f, [(1, "_x")]),
                         (0x0c0, "_f2", f, [(1, "_y")]),
                         (0x100, "_root", root, calls)])
        ours = Image([(0x000, "_x", x, []), (0x040, "_y", y, []),
                      (0x080, "_a", f, [(1, "_x")]),
                      (0x0c0, "_b", f, [(1, "_x")])])
        objs = {"x.obj": coff_funcs([("_x", x, []), ("_y", y, []),
                                     ("_a", f, [(1, "_x", REL32)]),
                                     ("_b", f, [(1, "_x", REL32)])])}
        status, _near, ident, rows = self.score(shipped, ours, objs)
        self.assertIn(ident.get(shipped.at["_f1"]), ("_a", "_b"))
        self.assertEqual(status.get(shipped.at["_f2"]), "todo")
        self.assertFalse([r for r in rows if r[3] == "unplaced"])

    def folded(self, target):
        """Our link's /OPT:ICF folds A and B (the same bytes, each calling
        X): one address in our image. The shipped link keeps them apart,
        at F1 and F2. S, a stub too short to anchor, calls B in our build
        and `target` in the shipped one."""
        x = body(5)
        f = b"\xe8\0\0\0\0" + body(7, 48)
        stub = b"\x6a\x00\xe8\0\0\0\0\x59\xc3"
        root, calls = self.caller(["_f1", "_f2", "_s"])
        shipped = Image([(0x000, "_x", x, []),
                         (0x080, "_f1", f, [(1, "_x")]),
                         (0x0c0, "_f2", f, [(1, "_x")]),
                         (0x100, "_root", root, calls),
                         (0x140, "_s", stub, [(3, target)])])
        ours = Image([(0x000, "_x", x, []),
                      (0x080, "_a", f, [(1, "_x")]),
                      (0x080, "_b", f, [(1, "_x")]),
                      (0x140, "_s", stub, [(3, "_b")])])
        objs = {"x.obj": coff_funcs([("_x", x, []),
                                     ("_a", f, [(1, "_x", REL32)]),
                                     ("_b", f, [(1, "_x", REL32)]),
                                     ("_s", stub, [(3, "_b", REL32)])])}
        return shipped, self.score(shipped, ours, objs)

    def test_a_stub_calling_a_folded_function_verifies(self):
        # S calls our A/B address, which both F1 and F2 map from: no
        # address evidence, and S was only small. Its relocation names B:
        # where B is placed, the shipped S calls
        shipped, (_s, _n, ident, _r) = self.folded("_f1")
        where = {v: k for k, v in ident.items()}["_b"]
        target = "_f1" if where == shipped.at["_f1"] else "_f2"
        shipped, (status, _n, _i, _r) = self.folded(target)
        self.assertEqual(status.get(shipped.at["_s"]), "identical")

    def test_a_stub_calling_the_other_folded_copy_is_refuted(self):
        # the same, but the shipped S calls where A is placed: B's place
        # refutes it
        shipped, (_s, _n, ident, _r) = self.folded("_f1")
        where = {v: k for k, v in ident.items()}["_a"]
        target = "_f1" if where == shipped.at["_f1"] else "_f2"
        shipped, (status, _n, _i, _r) = self.folded(target)
        self.assertNotEqual(status.get(shipped.at["_s"]), "identical")

    def test_chosen_hits_do_not_overlap(self):
        # A (0x50 bytes) ends with B's bytes. Shipped: A1 at 0x080 calls
        # X and Y, so B's shape is also at 0x0b0, an enumerated start
        # (something calls it) inside A1; A2 at 0x100 calls Z and W; B
        # alone at 0x180 (no start: nothing calls it) calls Y. Ours: A
        # calls X and Y, B calls Y. B's operands agree at 0x0b0 and at
        # 0x180, and 0x0b0 is a start, but A has it: B keeps 0x180
        x, y = body(5), body(6)
        z, w, v = body(10), body(11), body(12)
        b = b"\xe8\0\0\0\0" + body(7, 0x1b)
        a = b"\xe8\0\0\0\0" + body(8, 0x2b) + b
        root, calls = self.caller(["_a1", "_b0", "_a2"])
        shipped = Image([(0x000, "_x", x, []), (0x040, "_y", y, []),
                         (0x080, "_a1", a, [(1, "_x"), (0x31, "_y")]),
                         (0x0b0, "_b0", b"", []),
                         (0x100, "_a2", a, [(1, "_z"), (0x31, "_w")]),
                         (0x180, "_b2", b, [(1, "_y")]),
                         (0x1c0, "_root", root, calls),
                         (0x200, "_z", z, []), (0x240, "_w", w, []),
                         (0x280, "_v", v, [])], size=0x300)
        ours = Image([(0x000, "_x", x, []), (0x040, "_y", y, []),
                      (0x080, "_a", a, [(1, "_x"), (0x31, "_y")]),
                      (0x100, "_b", b, [(1, "_y")])])
        objs = {"x.obj": coff_funcs([
            ("_x", x, []), ("_y", y, []),
            ("_a", a, [(1, "_x", REL32), (0x31, "_y", REL32)]),
            ("_b", b, [(1, "_y", REL32)])])}
        status, _near, ident, _rows = self.score(shipped, ours, objs)
        self.assertEqual(ident.get(shipped.at["_a1"]), "_a")
        self.assertEqual(ident.get(shipped.at["_b2"]), "_b")

    def test_a_proof_whose_choice_moved_proves_nothing(self):
        # Four shapes, two shipped copies of each; the second copy of P,
        # R and X calls Z, which we do not have. X calls W, and W is at
        # one address: X is X1. P1 calls K and W, ours calls K and U: K
        # proves P at P1, and its second operand then maps U to W's
        # address, so nothing maps W, and X goes back to X2 (the
        # nearest). R1 calls A and K, ours A and V: R's proof takes K
        # from the mapping the same way, and P goes back to P2. S calls
        # R (a proof in the round in which P and X move, so one more
        # round runs). P is proven no more: its operands leave the
        # mapping, W maps again, and X is proven at X1
        k, w, a, z = body(1), body(2), body(3), body(4)
        u, v = body(5), body(6)
        one, two = b"\xe8\0\0\0\0", b"\xe8\0\0\0\0" * 2
        p, r = two + body(7, 48), two + body(8, 48)
        s, x = one + body(9, 48), one + body(10, 48)
        root, calls = self.caller(["_p1", "_p2", "_r1", "_r2", "_s1",
                                   "_s2", "_x1", "_x2"])
        shipped = Image([
            (0x000, "_k", k, []), (0x040, "_w", w, []),
            (0x080, "_a", a, []), (0x0c0, "_z", z, []),
            (0x100, "_p2", p, [(1, "_z"), (6, "_z")]),
            (0x140, "_p1", p, [(1, "_k"), (6, "_w")]),
            (0x180, "_r1", r, [(1, "_a"), (6, "_k")]),
            (0x1c0, "_r2", r, [(1, "_z"), (6, "_z")]),
            (0x200, "_s1", s, [(1, "_r1")]),
            (0x240, "_s2", s, [(1, "_r2")]),
            (0x280, "_x2", x, [(1, "_z")]),
            (0x2c0, "_x1", x, [(1, "_w")]),
            (0x300, "_root", root, calls)], size=0x400)
        ours = Image([
            (0x000, "_k", k, []), (0x040, "_w", w, []),
            (0x080, "_a", a, []), (0x0c0, "_u", u, []),
            (0x100, "_v", v, []),
            (0x140, "_p", p, [(1, "_k"), (6, "_u")]),
            (0x180, "_r", r, [(1, "_a"), (6, "_v")]),
            (0x1c0, "_s", s, [(1, "_r")]),
            (0x200, "_x", x, [(1, "_w")])])
        objs = {"x.obj": coff_funcs([
            ("_k", k, []), ("_w", w, []), ("_a", a, []), ("_u", u, []),
            ("_v", v, []),
            ("_p", p, [(1, "_k", REL32), (6, "_u", REL32)]),
            ("_r", r, [(1, "_a", REL32), (6, "_v", REL32)]),
            ("_s", s, [(1, "_r", REL32)]),
            ("_x", x, [(1, "_w", REL32)])])}
        status, _near, ident, _rows = self.score(shipped, ours, objs)
        self.assertEqual(ident.get(shipped.at["_w"]), "_w")
        self.assertEqual(ident.get(shipped.at["_x1"]), "_x")
        self.assertNotEqual(status.get(shipped.at["_x2"]), "identical")
        self.assertNotEqual(status.get(shipped.at["_p2"]), "identical")

    def test_look_alikes_that_name_other_things_are_identical_nowhere(self):
        # ours calls Z, which is placed (identical) at neither callee
        x, y, z = body(5), body(6), body(8)
        f = b"\xe8\0\0\0\0" + body(7, 48)
        root, calls = self.caller(["_f1", "_f2", "_z"])
        shipped = Image([(0x000, "_x", x, []), (0x040, "_y", y, []),
                         (0x080, "_f1", f, [(1, "_x")]),
                         (0x0c0, "_f2", f, [(1, "_y")]),
                         (0x100, "_root", root, calls),
                         (0x140, "_z", z, [])])
        ours = Image([(0x000, "_x", x, []), (0x040, "_y", y, []),
                      (0x080, "_f", f, [(1, "_z")]), (0x0c0, "_z", z, [])])
        objs = {"x.obj": coff_funcs([("_x", x, []), ("_y", y, []),
                                     ("_f", f, [(1, "_z", REL32)]),
                                     ("_z", z, [])])}
        status, _near, ident, _rows = self.score(shipped, ours, objs)
        self.assertEqual(ident.get(shipped.at["_z"]), "_z")
        self.assertNotEqual(status.get(shipped.at["_f1"]), "identical")
        self.assertNotEqual(status.get(shipped.at["_f2"]), "identical")

    def test_an_arrays_end_is_no_evidence_against_a_look_alike(self):
        # F reads _list and _list + 28, the end of the list. In our link
        # the end is where _c starts, which C and D prove is 0x402030 in
        # the shipped image; the shipped list is followed by other data.
        # F's shape is at F1 (reads 0x402000 and 0x40201c) and at F2
        # (another list). The end refutes neither: F1, which A and B
        # prove by the list's start, holds F (STLport's
        # `__stl_prime_list + 28`)
        rd = lambda sd: b"\xa1\0\0\0\0" + body(sd, 40)
        f = b"\xa1\0\0\0\0\xa1\x1c\0\0\0" + body(7, 40)
        fs = [("_a", 21), ("_b", 22), ("_c1", 23), ("_c2", 24)]
        root, calls = self.caller([n for n, _s in fs] + ["_f1", "_f2"])
        lay = [(0x40 * i, n, rd(sd), []) for i, (n, sd) in enumerate(fs)]
        shipped = Image(lay + [(0x100, "_f1", f, []), (0x140, "_f2", f, []),
                               (0x180, "_root", root, calls)])
        ours = Image(lay + [(0x100, "_f", f, [])])
        for img, reads in (
                (shipped, [(0x00, 0x402000), (0x40, 0x402000),
                           (0x80, 0x402030), (0xc0, 0x402030),
                           (0x100, 0x402000), (0x105, 0x40201c),
                           (0x140, 0x402040), (0x145, 0x40205c)]),
                (ours, [(0x00, 0x402000), (0x40, 0x402000),
                        (0x80, 0x40201c), (0xc0, 0x40201c),
                        (0x100, 0x402000), (0x105, 0x40201c)])):
            text = bytearray(img.text)
            for o, v in reads:
                struct.pack_into("<I", text, o + 1, v)
            img.text = bytes(text)
            img.rdata = bytes(range(1, 0x81))
        ours.data_syms = {"_list": 0x402000, "_c": 0x40201c}
        objs = {"x.obj": coff_funcs(
            [("_a", rd(21), [(1, "_list", DIR32)]),
             ("_b", rd(22), [(1, "_list", DIR32)]),
             ("_c1", rd(23), [(1, "_c", DIR32)]),
             ("_c2", rd(24), [(1, "_c", DIR32)]),
             ("_f", f, [(1, "_list", DIR32), (6, "_list", DIR32)])])}
        status, _near, ident, _rows = self.score(shipped, ours, objs)
        self.assertEqual(ident.get(shipped.at["_f1"]), "_f")
        self.assertNotEqual(status.get(shipped.at["_f2"]), "identical")

    def test_a_call_of_a_function_our_link_folded_chooses_a_look_alike(self):
        # our link folds A and B (one address); the shipped image keeps
        # them apart. P and Q call A, at SA in the shipped image. G1 and
        # G2 have one shape; G1 calls X, G2 calls SA. Ours, G, calls A:
        # the address is no one function, but the call names A, which P
        # and Q prove: G is G2
        x = body(5)
        f = b"\xe8\0\0\0\0" + body(7, 48)
        d = body(9, 24)
        p, q = b"\xe8\0\0\0\0" + body(11, 40), b"\xe8\0\0\0\0" + body(12, 40)
        root, calls = self.caller(["_g1", "_g2", "_p", "_q", "_sa", "_sb"])
        shipped = Image([(0x000, "_x", x, []), (0x040, "_sa", d, []),
                         (0x080, "_sb", d, []),
                         (0x0c0, "_p", p, [(1, "_sa")]),
                         (0x100, "_q", q, [(1, "_sa")]),
                         (0x140, "_g1", f, [(1, "_x")]),
                         (0x180, "_g2", f, [(1, "_sa")]),
                         (0x200, "_root", root, calls)], size=0x300)
        ours = Image([(0x000, "_x", x, []), (0x040, "_a", d, []),
                      (0x040, "_b", d, []),
                      (0x0c0, "_p", p, [(1, "_a")]),
                      (0x100, "_q", q, [(1, "_a")]),
                      (0x140, "_g", f, [(1, "_a")])])
        objs = {"x.obj": coff_funcs([("_x", x, []), ("_a", d, []),
                                     ("_b", d, []),
                                     ("_p", p, [(1, "_a", REL32)]),
                                     ("_q", q, [(1, "_a", REL32)]),
                                     ("_g", f, [(1, "_a", REL32)])])}
        status, _near, ident, _rows = self.score(shipped, ours, objs)
        self.assertEqual(ident.get(shipped.at["_p"]), "_p")
        self.assertEqual(ident.get(shipped.at["_g2"]), "_g")
        self.assertNotEqual(status.get(shipped.at["_g1"]), "identical")

    def shipped_fold(self, stub_calls):
        """Ours has A and B, the same bytes, each calling X, at two
        addresses (our link does not fold them). The shipped link folds
        them: one copy, F. S, a stub, calls `stub_calls` in our build and
        F in the shipped one."""
        x = body(5)
        f = b"\xe8\0\0\0\0" + body(7, 48)
        stub = b"\x6a\x00\xe8\0\0\0\0\x59\xc3"
        root, calls = self.caller(["_f", "_s"])
        shipped = Image([(0x000, "_x", x, []),
                         (0x080, "_f", f, [(1, "_x")]),
                         (0x100, "_root", root, calls),
                         (0x140, "_s", stub, [(3, "_f")])])
        ours = Image([(0x000, "_x", x, []),
                      (0x080, "_a", f, [(1, "_x")]),
                      (0x0c0, "_b", f, [(1, "_x")]),
                      (0x140, "_s", stub, [(3, stub_calls)])])
        objs = {"x.obj": coff_funcs([("_x", x, []),
                                     ("_a", f, [(1, "_x", REL32)]),
                                     ("_b", f, [(1, "_x", REL32)]),
                                     ("_s", stub, [(3, stub_calls,
                                                    REL32)])])}
        return shipped, self.score(shipped, ours, objs)

    def test_a_stub_calling_the_copy_the_shipped_link_folded_verifies(self):
        # one of A and B is identical at F; S calls the other: by the
        # rule of /OPT:ICF they are one function, so S verifies at F
        # (Tron 2.0 CShell.dll 0x1010ff90, one trivial destructor of
        # several FX classes, which SFXMgr's _$E103 calls)
        shipped, (_s, _n, ident, _r) = self.shipped_fold("_a")
        other = "_b" if ident.get(shipped.at["_f"]) == "_a" else "_a"
        shipped, (status, _n, ident, _r) = self.shipped_fold(other)
        self.assertNotEqual(ident.get(shipped.at["_f"]), other)
        self.assertEqual(status.get(shipped.at["_s"]), "identical")


class DataRefs(unittest.TestCase):
    """_verify_datarefs: an identical row whose operand names another
    thing than the shipped operand is near. The masked bytes match."""

    score = Rows.score
    caller = staticmethod(Rows.caller)

    G1, G2, G3 = 0x402000, 0x402010, 0x402020

    @staticmethod
    def reader(seed):
        """`mov eax, [global]` and then code unique to the seed."""
        return b"\xa1\0\0\0\0" + body(seed, 40)

    def images(self, close_ours, close_ship=None, ours_extra=()):
        """A and B read G1, C and D read G2 in both images. Close reads
        close_ship (G2) in the shipped image and close_ours in ours."""
        close_ship = close_ship or self.G2
        fs = [("_a", 21, self.G1), ("_b", 22, self.G1), ("_c", 23, self.G2),
              ("_d", 24, self.G2), ("_close", 25, None)]
        root, calls = self.caller([n for n, _s, _g in fs])
        lay = [(0x40 * i, n, self.reader(s), []) for i, (n, s, _g)
               in enumerate(fs)]
        shipped = Image(lay + [(0x180, "_root", root, calls)])
        ours = Image(lay)
        for img, close in ((shipped, close_ship), (ours, close_ours)):
            text = bytearray(img.text)
            for i, (_n, _s, g) in enumerate(fs):
                struct.pack_into("<I", text, 0x40 * i + 1, g or close)
            img.text = bytes(text)
            # (each global its own bytes: not one constant)
            img.rdata = bytes(range(1, 0x41))
        ours.data_syms = {"_g1": self.G1, "_g2": self.G2, "_g3": self.G3}
        name = {self.G1: "_g1", self.G2: "_g2", self.G3: "_g3"}
        objs = {"x.obj": coff_funcs(
            [(n, self.reader(s), [(1, name[g or close_ours], DIR32)])
             for n, s, g in fs])}
        return shipped, ours, objs

    def close_status(self, close_ours, close_ship=None):
        shipped, ours, objs = self.images(close_ours, close_ship)
        status, _near, ident, _rows = self.score(shipped, ours, objs)
        return shipped, status, ident

    def test_the_wrong_global_is_near(self):
        # CTronWeaponChooser::Close: retail reads g_pWeaponItem (G2),
        # ours g_pHUDWeapon (G1), which A and B prove is 0x402000
        shipped, status, ident = self.close_status(self.G1)
        self.assertEqual(status.get(shipped.at["_close"]), "near")
        self.assertEqual(ident.get(shipped.at["_a"]), "_a")
        self.assertEqual(ident.get(shipped.at["_c"]), "_c")
        why = [r for r in progress.DATAREF_ROWS if r[0] == "T.exe" and
               r[4] == "contradiction"]
        self.assertEqual([(r[2], r[6], r[7], r[8]) for r in why],
                         [("x.obj:_close", self.G1, self.G1, self.G2)])
        self.assertEqual(progress.DATAREF_COUNTS["T.exe"]["contradicted"], 1)

    def test_the_right_global_is_identical(self):
        shipped, status, ident = self.close_status(self.G2)
        self.assertEqual(ident.get(shipped.at["_close"]), "_close")
        self.assertEqual(progress.DATAREF_COUNTS["T.exe"]["contradicted"], 0)
        self.assertEqual(progress.DATAREF_COUNTS["T.exe"]["unproven"], 0)

    def test_a_global_only_one_row_names_is_unproven(self):
        # ours G3, shipped 0x402030: nothing else names either
        shipped, status, ident = self.close_status(self.G3, 0x402030)
        self.assertEqual(ident.get(shipped.at["_close"]), "_close")
        self.assertEqual(progress.DATAREF_COUNTS["T.exe"]["unproven"], 1)

    def test_a_global_whose_shipped_address_is_another_of_ours_is_near(self):
        # ours G3, which only Close names; the shipped operand is G2, which
        # C and D prove is our G2
        shipped, status, _ident = self.close_status(self.G3)
        self.assertEqual(status.get(shipped.at["_close"]), "near")

    def static_end(self, size):
        """A and B read `_t + 4` (0x402004 in ours), Close reads `_s`
        (0x402020): the shipped operand of all three is 0x402010. `_t`
        is a static of `size` bytes, which the map does not list."""
        fs = [("_a", 21, "_t"), ("_b", 22, "_t"), ("_close", 25, "_s")]
        root, calls = self.caller([n for n, _s, _g in fs])
        lay = [(0x40 * i, n, self.reader(s), []) for i, (n, s, _g)
               in enumerate(fs)]
        shipped = Image(lay + [(0x180, "_root", root, calls)])
        ours = Image(lay)
        where = {"_t": 0x402004, "_s": 0x402020}
        for img in (shipped, ours):
            text = bytearray(img.text)
            for i, (_n, _s, g) in enumerate(fs):
                struct.pack_into("<I", text, 0x40 * i + 1, 0x402010
                                 if img is shipped else where[g])
            img.text = bytes(text)
            img.rdata = bytes(range(1, 0x41))
        funcs = []
        for n, s, g in fs:
            code = bytearray(self.reader(s))
            struct.pack_into("<I", code, 1, 4 if g == "_t" else 0)
            funcs.append((n, bytes(code), [(1, g, DIR32)]))
        objs = {"x.obj": coff_funcs(funcs, statics=[("_t", size),
                                                    ("_s", 4)])}
        status, _near, _ident, _rows = self.score(shipped, ours, objs)
        return status.get(shipped.at["_close"])

    def test_the_end_of_a_static_array_is_no_evidence(self):
        # KISS cshell.dll: each menu's object has a static g_nLists, and
        # its loops stop at &g_nLists[n]. In the shipped image another
        # static starts there, and ours starts somewhere else
        self.assertEqual(self.static_end(4), "identical")

    def test_a_place_inside_a_static_array_is_evidence(self):
        self.assertEqual(self.static_end(8), "near")

    def test_the_wrong_callee_is_near(self):
        # ours calls X, placed at its one hit; the shipped code calls Y
        x, y = body(5), body(6)
        f = b"\xe8\0\0\0\0" + body(7, 48)
        root, calls = self.caller(["_f", "_x", "_y"])
        shipped = Image([(0x000, "_x", x, []), (0x040, "_y", y, []),
                         (0x080, "_f", f, [(1, "_y")]),
                         (0x100, "_root", root, calls)])
        ours = Image([(0x000, "_x", x, []), (0x040, "_y", y, []),
                      (0x080, "_f", f, [(1, "_x")])])
        objs = {"x.obj": coff_funcs([("_x", x, []), ("_y", y, []),
                                     ("_f", f, [(1, "_x", REL32)])])}
        status, _near, ident, _rows = self.score(shipped, ours, objs)
        self.assertEqual(ident.get(shipped.at["_x"]), "_x")
        self.assertEqual(status.get(shipped.at["_f"]), "near")

    def test_a_call_to_another_copy_is_not_a_contradiction(self):
        # the shipped image keeps two copies of X; C1 and C2 call the
        # first, C3 the second. Ours has one X: all three stay identical
        x = body(5)
        cs = [("_c1", 41), ("_c2", 42), ("_c3", 43)]
        code = {n: b"\xe8\0\0\0\0" + body(sd, 40) for n, sd in cs}
        root, calls = self.caller([n for n, _s in cs])
        shipped = Image([(0x000, "_x1", x, []), (0x040, "_x2", x, []),
                         (0x080, "_c1", code["_c1"], [(1, "_x1")]),
                         (0x0c0, "_c2", code["_c2"], [(1, "_x1")]),
                         (0x100, "_c3", code["_c3"], [(1, "_x2")]),
                         (0x140, "_root", root, calls)])
        ours = Image([(0x000, "_x", x, [])] +
                     [(0x80 + 0x40 * i, n, code[n], [(1, "_x")])
                      for i, (n, _s) in enumerate(cs)])
        objs = {"x.obj": coff_funcs([("_x", x, [])] +
                                    [(n, code[n], [(1, "_x", REL32)])
                                     for n, _s in cs])}
        status, _near, ident, _rows = self.score(shipped, ours, objs)
        for n, _s in cs:
            self.assertEqual(ident.get(shipped.at[n]), n)

    def test_a_demoted_look_alike_row_takes_the_look_alike_that_fits(self):
        # F1 calls X, F2 calls Y (each identical at its one address); ours
        # of them, FX and FY, have the same masked bytes. An earlier pass
        # chose each where the other one belongs, as the long pass does
        # when the callees are placed only after it, by the small pass
        # (here: the two placements swapped before the operand check).
        # The operand check finds each contradicted, and gives each row
        # the look-alike whose operand it proves (Tron 2.0 Object.lto
        # 0x1022a510: it held ??_GAINodeView, and calls
        # ??1CAIHumanStateLaunch)
        x, y = body(5), body(6)
        f = b"\xe8\0\0\0\0" + body(7, 48)
        root, calls = self.caller(["_f1", "_f2", "_x", "_y"])
        shipped = Image([(0x000, "_x", x, []), (0x040, "_y", y, []),
                         (0x080, "_f1", f, [(1, "_x")]),
                         (0x0c0, "_f2", f, [(1, "_y")]),
                         (0x100, "_root", root, calls)])
        ours = Image([(0x000, "_x", x, []), (0x040, "_y", y, []),
                      (0x080, "_fx", f, [(1, "_x")]),
                      (0x0c0, "_fy", f, [(1, "_y")])])
        objs = {"x.obj": coff_funcs([("_x", x, []), ("_y", y, []),
                                     ("_fx", f, [(1, "_x", REL32)]),
                                     ("_fy", f, [(1, "_y", REL32)])])}
        a1, a2 = shipped.at["_f1"], shipped.at["_f2"]
        keep = progress._verify_datarefs

        def swapped(tgt, label, *rest, **kw):
            ps = progress.PLACED_SYMS
            ps[(label, a1)], ps[(label, a2)] = ps[(label, a2)], ps[(label, a1)]
            return keep(tgt, label, *rest, **kw)
        progress._verify_datarefs = swapped
        try:
            status, near, ident, _rows = self.score(shipped, ours, objs)
        finally:
            progress._verify_datarefs = keep
        self.assertEqual(progress.DATAREF_COUNTS["T.exe"]["repaired"], 2)
        self.assertEqual(ident.get(a1), "_fx")
        self.assertEqual(ident.get(a2), "_fy")
        self.assertFalse(near)

    def literal_images(self, ship_strings, fence=False):
        """F and G each pass a string; ours pools one literal. The shipped
        image has a copy for each (ship_strings). `fence`: H after G (its
        row then ends where H starts)."""
        lit = "??_C@_05ABCD@hello?$AA@"
        fs = [("_f", 31), ("_g", 32)]
        lay = [(0x40 * i, n, b"\x68\0\0\0\0" + body(s, 40), [])
               for i, (n, s) in enumerate(fs)]
        if fence:
            lay.append((0x80, "_h", body(35), []))
        root, calls = self.caller([n for _o, n, _c, _r in lay])
        shipped = Image(lay + [(0x100, "_root", root, calls)])
        ours = Image(lay)
        for img, addrs in ((shipped, (0x402000, 0x402010)),
                           (ours, (0x402000, 0x402000))):
            text = bytearray(img.text)
            for i, a in enumerate(addrs):
                struct.pack_into("<I", text, 0x40 * i + 1, a)
            img.text = bytes(text)
        shipped.rdata = ship_strings[0].ljust(16, b"\0") + \
            ship_strings[1].ljust(16, b"\0")
        ours.rdata = b"hello\0".ljust(32, b"\0")
        ours.data_syms = {lit: 0x402000, "_after": 0x402006}
        objs = {"x.obj": coff_funcs(
            [(n, b"\x68\0\0\0\0" + body(s, 40), [(1, lit, DIR32)])
             for n, s in fs] + ([("_h", body(35), [])] if fence else []))}
        status, _near, ident, _rows = self.score(shipped, ours, objs)
        return shipped, status, ident

    def test_a_pooled_literal_is_compared_by_content(self):
        shipped, status, ident = self.literal_images((b"hello", b"hello"))
        self.assertEqual(ident.get(shipped.at["_f"]), "_f")
        self.assertEqual(ident.get(shipped.at["_g"]), "_g")

    def test_a_different_literal_is_near(self):
        shipped, status, ident = self.literal_images((b"hello", b"world"))
        self.assertEqual(ident.get(shipped.at["_f"]), "_f")
        self.assertNotEqual(status.get(shipped.at["_g"]), "identical")

    def test_a_function_a_literal_refutes_everywhere_is_near(self):
        # G's only hit passes "world": not identical, but G is written and
        # that is its place (before, it was placed nowhere: todo)
        shipped, status, ident = self.literal_images((b"hello", b"world"),
                                                     fence=True)
        self.assertEqual(status.get(shipped.at["_h"]), "identical")
        self.assertEqual(status.get(shipped.at["_g"]), "near")

    def file_images(self, ship_strings):
        """F and G each pass __FILE__, `.\\a\\x.cpp` in our build (one
        pooled literal). The shipped image has a string for each."""
        lit = "??_C@_09ABCD@?4?2a?2x?4cpp?$AA@"
        fs = [("_f", 33), ("_g", 34)]
        lay = [(0x40 * i, n, b"\x68\0\0\0\0" + body(s, 40), [])
               for i, (n, s) in enumerate(fs)]
        root, calls = self.caller([n for n, _s in fs])
        shipped = Image(lay + [(0x100, "_root", root, calls)])
        ours = Image(lay)
        for img, addrs in ((shipped, (0x402000, 0x402010)),
                           (ours, (0x402000, 0x402000))):
            text = bytearray(img.text)
            for i, a in enumerate(addrs):
                struct.pack_into("<I", text, 0x40 * i + 1, a)
            img.text = bytes(text)
        shipped.rdata = ship_strings[0].ljust(16, b"\0") + \
            ship_strings[1].ljust(16, b"\0")
        ours.rdata = b".\\a\\x.cpp\0".ljust(32, b"\0")
        ours.data_syms = {lit: 0x402000, "_after": 0x40200a}
        objs = {"x.obj": coff_funcs(
            [(n, b"\x68\0\0\0\0" + body(s, 40), [(1, lit, DIR32)])
             for n, s in fs])}
        status, _near, ident, _rows = self.score(shipped, ours, objs)
        return shipped, status, ident

    def test_a_source_path_of_another_build_tree_is_no_difference(self):
        # __FILE__ of one source file in Monolith's tree and in ours (an
        # assert): the code is the same. Before, the literal refuted the
        # only hit, and the function was placed nowhere (todo)
        shipped, status, ident = self.file_images(
            (b"D:\\Proj\\x.cpp", b"d:\\proj\\a\\X.CPP"))
        self.assertEqual(ident.get(shipped.at["_f"]), "_f")
        self.assertEqual(ident.get(shipped.at["_g"]), "_g")

    def test_a_path_of_another_source_file_is_a_difference(self):
        shipped, status, ident = self.file_images(
            (b"D:\\Proj\\x.cpp", b"D:\\Proj\\y.cpp"))
        self.assertEqual(ident.get(shipped.at["_f"]), "_f")
        self.assertNotEqual(status.get(shipped.at["_g"]), "identical")

    def test_build_path(self):
        bp = progress._build_path
        self.assertTrue(bp(b"s:\\lt2\\model.cpp\0", b"d:\\proj\\LT2\\Model.cpp"))
        self.assertTrue(bp(b".\\Exporter.cpp", b"C:\\Jupiter\\Exporter.cpp"))
        self.assertFalse(bp(b"model.cpp", b"d:\\proj\\model.cpp"))
        self.assertFalse(bp(b"s:\\a\\model.cpp", b"d:\\a\\model.h"))
        self.assertFalse(bp(b"s:\\a\\readme.txt", b"d:\\b\\readme.txt"))


class TailJumpStarts(unittest.TestCase):
    """enumfuncs rule 4h: a function after padding that only a `jmp
    rel32` or a `mov r32, imm32` reaches is a start; a jump to a label
    inside a function is not."""

    def starts(self, text):
        from enumfuncs import Image as EImage, enumerate_functions
        t = Tmp()
        p = t.write("t.exe", pe(text, b"\0" * 16))
        return set(enumerate_functions(EImage(p))[0])

    def test_tail_jump_and_loaded_address(self):
        b = 0x401000
        text = bytearray(b"\xcc" * 0x100)
        # 0x00: called; mov ecx,[ecx+0x54]; test ecx,ecx; je +5; jmp 0x30;
        #       xor eax,eax; ret
        text[0x00:0x0c] = bytes.fromhex("8b495485c97405e9") + \
            struct.pack("<i", 0x30 - 0x0c)
        text[0x0c:0x0f] = bytes.fromhex("33c0c3")
        # 0x20: ... ret 4; then padding; 0x30: mov eax,[ecx+0x14]; ret
        text[0x20:0x23] = bytes.fromhex("c20400")
        text[0x30:0x34] = bytes.fromhex("8b4114c3")
        # 0x40: mov eax, 0x401060; ret | 0x60: mov eax,[ecx]; jmp [eax+0x64]
        text[0x3f] = 0xC3
        text[0x40:0x46] = b"\xb8" + struct.pack("<I", b + 0x60) + b"\xc3"
        text[0x60:0x65] = bytes.fromhex("8b01ff6064")
        # 0x80: called: xor eax,eax; jmp 0x88 (a label inside it)
        text[0x80:0x87] = b"\x33\xc0\xe9" + struct.pack("<i", 0x88 - 0x87)
        text[0x87:0x8b] = bytes.fromhex("40" "40" "40" "c3")
        # the calls that make 0x00, 0x20, 0x40 and 0x80 starts
        calls = bytearray()
        for i, t0 in enumerate((0x00, 0x20, 0x40, 0x80)):
            calls += b"\xe8" + struct.pack("<i", t0 - (0xc0 + 5 * i + 5))
        text[0xc0:0xc0 + len(calls)] = calls
        text[0x1f] = 0xC3
        s = self.starts(bytes(text))
        self.assertIn(b + 0x30, s)
        self.assertIn(b + 0x60, s)
        self.assertNotIn(b + 0x88, s)

    def test_no_start_without_padding_after_a_ret(self):
        # the same jump to a 16-aligned address that runs on from the code
        # in front (no ret, no padding): a label, not a start
        b = 0x401000
        text = bytearray(b"\xcc" * 0x100)
        text[0x00:0x07] = b"\x33\xc0\xe9" + struct.pack("<i", 0x30 - 0x07)
        text[0x07:0x30] = b"\x40" * 0x29
        text[0x30:0x32] = bytes.fromhex("33c0")
        text[0x32] = 0xC3
        text[0xc0:0xc5] = b"\xe8" + struct.pack("<i", 0x00 - 0xc5)
        s = self.starts(bytes(text))
        self.assertNotIn(b + 0x30, s)


# icl stack entries: `mov eax,[esp+4]; mov ecx,[esp+8]` (8 bytes) and
# `fld dword [esp+4]` (4 bytes)
STUB8 = bytes.fromhex("8b4424048b4c2408")
STUB4 = bytes.fromhex("d9442404")


class StackEntries(unittest.TestCase):
    """A target's `icl_stack_entries`: icl's stack entry `X` and register
    entry `X.` are one function (_join_stack_entries, _enum_with_sizes).
    Without the key, nothing of it runs."""

    F, FB = "?f@@YAXXZ", "?f.@@YAXXZ"
    G, GB = "?g@@YAXXZ", "?g.@@YAXXZ"

    def obj(self):
        # f.'s body: a DIR32 to an external and a call to itself (a
        # self-reference)
        fb = bytearray(body(5, 40))
        fb[0:5] = b"\xb8\0\0\0\0"                         # mov eax, _ext
        fb[5:10] = b"\xe8\0\0\0\0"                         # call f.
        gb = body(6, 40)
        return fb, gb, coff_funcs(
            [(self.F, STUB8, []), (self.FB, bytes(fb),
                                   [(1, "_ext", DIR32), (6, self.FB, 0x14)]),
             (self.G, STUB4, []), (self.GB, gb, [])],
            packed={self.FB, self.GB})

    def load(self, on):
        t = Tmp()
        _fb, _gb, data = self.obj()
        o = t.write("s.obj", data)
        return progress._load_objs([o], True, None, on)

    def test_is_stack_entry(self):
        self.assertTrue(progress._is_stack_entry(STUB8, ()))
        self.assertTrue(progress._is_stack_entry(STUB4, ()))
        self.assertTrue(progress._is_stack_entry(
            bytes.fromhex("8b7c24048b7424088b542410"), ()))
        self.assertFalse(progress._is_stack_entry(b"", ()))
        self.assertFalse(progress._is_stack_entry(STUB8, {1}))
        self.assertFalse(progress._is_stack_entry(STUB8[:6], ()))
        # mov eax,[ebp+4]: not esp
        self.assertFalse(progress._is_stack_entry(
            bytes.fromhex("8b450490"), ()))
        # a ret after the loads: not only a stack entry
        self.assertFalse(progress._is_stack_entry(STUB4 + b"\xc3\x90\x90\x90",
                                                  ()))

    def test_join_with_the_key(self):
        fb, gb, _d = self.obj()
        funcs, _u, _l, kinds = self.load(True)
        f, g = "s.obj:" + self.F, "s.obj:" + self.G
        self.assertNotIn("s.obj:" + self.FB, funcs)
        self.assertNotIn("s.obj:" + self.GB, funcs)
        code, mask = funcs[f]
        self.assertEqual(bytes(code), STUB8 + bytes(fb))
        self.assertTrue({9, 10, 11, 12, 14, 15, 16, 17} <= set(mask))
        self.assertFalse(set(mask) & set(range(8)))
        # the self-reference moves by the stub's length
        self.assertEqual(sorted(mask.selfrefs), [14])
        self.assertEqual(mask.selfrefs[14][1], 8)
        self.assertEqual(sorted(kinds[f]), [9, 14])
        self.assertEqual(sorted(progress.RELOC_TARGETS[f]), [9, 14])
        self.assertEqual(bytes(funcs[g][0]), STUB4 + bytes(gb))

    def test_no_join_without_the_key(self):
        from exematch import parse_obj_masked
        _fb, _gb, data = self.obj()
        want = parse_obj_masked(data)
        funcs, _u, _l, _k = self.load(False)
        self.assertEqual(sorted(funcs), sorted("s.obj:" + k for k in want))
        for k, (code, mask) in want.items():
            c2, m2 = funcs["s.obj:" + k]
            self.assertEqual((bytes(c2), set(m2), m2.selfrefs),
                             (bytes(code), set(mask), mask.selfrefs))
        self.assertEqual(bytes(funcs["s.obj:" + self.F][0]), STUB8)

    def images(self):
        """The shipped image and our link: f at 0x40 (nothing calls the
        stack entry: only f. at 0x48 is called), g at 0xc0 (both g and g.
        at 0xc4 are called)."""
        fb, gb, data = self.obj()
        fb = bytes(fb)
        # _a fills 0x00-0x3f and ends in a tail jump to _b: no ret and no
        # padding in front of f's stack entry, so only its bytes show the
        # start
        a, b = body(1, 64)[:59] + b"\xe9" + struct.pack("<i", 0x80 - 0x40), \
            body(2)
        root, _c = Rows.caller(["_a", self.FB, self.G, self.GB, "_b"])
        calls = [(1 + 5 * i, n) for i, n in
                 enumerate(["_a", self.FB, self.G, self.GB, "_b"])]
        fb_img = bytearray(fb)
        fb_img[1:5] = struct.pack("<I", 0x401200)            # _ext
        fb_img[6:10] = struct.pack("<i", -10)
        lay = [(0x000, "_a", a, []), (0x040, self.F, STUB8, []),
               (0x048, self.FB, bytes(fb_img), []), (0x080, "_b", b, []),
               (0x0c0, self.G, STUB4, []), (0x0c4, self.GB, gb, []),
               (0x140, "_root", root, calls)]
        shipped, ours = Image(lay), Image(lay)
        objs = {"s.obj": data,
                "x.obj": coff_funcs([("_a", a, []), ("_b", b, []),
                                     ("_root", root,
                                      [(o, n, 0x14) for o, n in calls])])}
        return shipped, ours, objs

    def enum(self, keys):
        shipped, _o, _objs = self.images()
        p = Tmp().write("e.exe", pe(shipped.text, shipped.rdata))
        progress.BY_LABEL["E.exe"] = dict(label="E.exe", stem="E", **keys)
        return set(progress._enum_with_sizes(p, "E.exe")[1])

    def test_starts_with_the_key(self):
        b = Image.BASE
        s = self.enum(dict(icl_stack_entries=True))
        # f: found from its bytes; f. and g.: no starts of their own
        self.assertTrue({b + 0x40, b + 0xc0} <= s)
        self.assertFalse({b + 0x48, b + 0xc4} & s)

    def test_starts_without_the_key(self):
        def never(*_a):
            raise AssertionError("icl_stack_entries code ran without the key")
        saved = progress._is_stack_entry
        progress._is_stack_entry = never
        try:
            s = self.enum({})
        finally:
            progress._is_stack_entry = saved
        b = Image.BASE
        self.assertNotIn(b + 0x40, s)
        self.assertTrue({b + 0x48, b + 0xc0, b + 0xc4} <= s)

    def test_rows_with_the_key(self):
        shipped, ours, objs = self.images()
        r = Rows()
        status, _near, ident, _rows = r.score(
            shipped, ours, objs, dict(icl_stack_entries=True))
        b = Image.BASE
        self.assertEqual(ident.get(b + 0x40), self.F)
        self.assertEqual(ident.get(b + 0x0c0), self.G)
        self.assertNotIn(b + 0x48, status)
        self.assertNotIn(b + 0xc4, status)

    def test_rows_without_the_key_run_no_new_code(self):
        shipped, ours, objs = self.images()

        def never(*_a):
            raise AssertionError("icl_stack_entries code ran without the key")
        saved = progress._join_stack_entries, progress._is_stack_entry
        progress._join_stack_entries = progress._is_stack_entry = never
        try:
            status, _near, _ident, _rows = Rows().score(shipped, ours, objs)
        finally:
            progress._join_stack_entries, progress._is_stack_entry = saved
        b = Image.BASE
        # the register entries are rows of their own, as before
        self.assertIn(b + 0x48, status)
        self.assertIn(b + 0xc4, status)
