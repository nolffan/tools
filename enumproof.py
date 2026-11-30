#!/usr/bin/env python3
"""Prove enumeration errors next to the unwritten and near rows, and propose
the progress/ rows that fix them.

enumcheck.py and extentcheck.py REPORT suspects; every one still has to be
read by hand before it becomes a row of <stem>-screen-exclude.csv or
extent-splits.csv. This does the reading for the shapes whose proof is
mechanical, on the enumeration the scorer actually uses (progress.py's
_enum_with_sizes: the enumerator, plus extent-splits.csv, minus the rows
already excluded), and only next to rows that are unwritten (todo,
attempted) or near -- the rows an enumeration error can be keeping from
pairing.

Each row P is decoded by RECURSIVE DESCENT from its start (both arms of a
conditional branch, a jmp's target, a `jmp [reg*4+table]`'s table entries;
stopping at ret/jmp/int3), so bytes that are never executed (padding, jump
tables) are not taken for instructions. For the row N after it:

  (a) jumped-to  a conditional branch reached from P's start targets N's
                 start (an unconditional jmp may be a tail call, so it counts
                 only when N's own code branches back into P's interior)
  (b) mid-insn   an instruction reached from P's start straddles N's start,
                 so N's start is an operand byte
  (c/d) falls in the instruction reached from P's start that ends exactly at
                 N's start is not ret/jmp/int3/call: P runs straight into N
                 with no padding and no return (a call is excluded because
                 the callee may not return)

In each case N is not a function but P's interior block, provided N's start
is referenced by nothing else: no 4-byte copy of its address anywhere in the
file, and no call/jmp to it from the decode of any other row. N is then
proposed as `NOT A FUNCTION: interior block of 0xP: ...`, which (through
_names_container) also gives N's bytes back to P. P itself must be trusted:
a call in the decode of some row reaches it, a copy of its address is in
the file, or it is a proven start (extent-splits.csv), and it decodes
without an opcode this decoder does not know. Chains are followed: once N is P's, the
row after N is tested against P's whole extent, and is named P too.

  (s) split      a row X whose descent ends (ret/jmp), followed by padding,
                 followed by code at Y < X's end that nothing reached from
                 X's start branches to, and X does not touch fs:[0] (SEH or
                 C++ EH, whose handler blocks are reached only from tables):
                 Y is proposed as a start for extent-splits.csv.

With --aligned N, for an image whose compiler starts every function on an
N-byte boundary (VC6 with 0x90 padding: N = 16), the rows are proven against
the nearest aligned function in front of them (an anchor), not against the
row just before them, which can itself be false: a run of text in .data that
the enumeration took for pointers to code ("BAT" 0x544142, "ESC" 0x435345)
gives several false rows in one function. See aligned_pass and data_copy.
This replaces the (a)-(c/d) pass; the (s) pass then runs without the rows
that it proved.

Usage:
  enumproof.py [--csv out/progress/functions.csv] [--target LABEL]...
               [--aligned N] [--write]

--csv     statuses (default out/progress/functions.csv, from build/progress.sh)
--aligned N  prove against the nearest N-aligned function (see above)
--write   append the proposals to progress/<stem>-screen-exclude.csv and
          progress/extent-splits.csv (otherwise they are only printed)
"""
import csv
import os
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import progress  # noqa: E402
from enumfuncs import enumerate_functions  # noqa: E402
from x86len import decode  # noqa: E402

UNWRITTEN = {"todo", "attempted"}
CHECK = UNWRITTEN | {"near"}
TRUSTED_SRC = {"init", "export"}


def is_jcc(op):
    return 0x70 <= op <= 0x7F or 0x0F80 <= op <= 0x0F8F or 0xE0 <= op <= 0xE3


def rel_target(code, ins, base):
    """The target of a relative branch/call, or None."""
    op = ins.op
    if not (is_jcc(op) or op in (0xE8, 0xE9, 0xEB)):
        return None
    if ins.imm_len == 1:
        d = struct.unpack_from("<b", code, ins.imm_off)[0]
    elif ins.imm_len == 4:
        d = struct.unpack_from("<i", code, ins.imm_off)[0]
    else:
        return None
    return base + ins.off + ins.length + d


class Descent:
    """Recursive descent from `entry`, never leaving [lo, hi)."""

    def __init__(self, img, entry, lo, hi):
        self.insns = {}       # addr -> (length, op, reg, how): how it was reached
        self.branches = []    # (from, to, kind)  kind: jcc / jmp / call
        self.unknown = False  # an opcode decode() does not know was reached
        self.indirect = False  # an indirect jmp that is not a jump table
        self.tables = []      # (lo, hi) of jump tables read
        self.fs = False       # touches fs: (SEH / C++ EH frames)
        text, tlo = img.text, img.tlo
        work = [(entry, "entry")]
        while work:
            a, how = work.pop()
            while lo <= a < hi and a not in self.insns:
                ins = decode(text, a - tlo)
                if ins is None:
                    self.unknown = True
                    break
                self.insns[a] = (ins.length, ins.op, ins.reg, how)
                if 0x64 in ins.prefixes:
                    self.fs = True
                op = ins.op
                t = rel_target(text, ins, tlo)
                if op in (0xC3, 0xC2, 0xCC, 0xCB, 0xCA, 0xCF, 0xF4):
                    break
                if is_jcc(op):
                    self.branches.append((a, t, "jcc"))
                    work.append((t, "jcc"))
                elif op in (0xE9, 0xEB):
                    self.branches.append((a, t, "jmp"))
                    work.append((t, "jmp"))
                    break
                elif op == 0xE8:
                    self.branches.append((a, t, "call"))
                elif op == 0xFF and ins.reg in (4, 5):
                    # jmp dword ptr [reg*4 + table]: ff 24 x5 disp32 with a
                    # scale of 4 and no base
                    o = a - tlo
                    if ins.reg == 4 and ins.mod == 0 and ins.rm == 4 and \
                            (text[o + 2 + len(ins.prefixes)] & 0xC7) == 0x85:
                        tab = struct.unpack_from("<I", text, ins.disp_off)[0]
                        k = tab
                        while lo <= k < hi and k + 4 <= tlo + len(text):
                            e = struct.unpack_from("<I", text, k - tlo)[0]
                            if not (lo <= e < hi):
                                break
                            work.append((e, "table"))
                            k += 4
                        if k > tab:
                            self.tables.append((tab, k))
                        else:
                            self.indirect = True
                    else:
                        self.indirect = True
                    break
                a += ins.length
                how = "call-fall" if op == 0xE8 else "fall"

    def straddle(self, x):
        for a, (n, _op, _r, how) in self.insns.items():
            if a < x < a + n:
                return a, how
        return None

    def ending_at(self, x):
        for a, (n, op, reg, how) in self.insns.items():
            if a + n == x:
                return a, op, reg, how
        return None

    def end(self):
        return max((a + v[0] for a, v in self.insns.items()), default=0)


_DIS = {}


def intel(img, a):
    """One instruction at `a`, Intel syntax, as the existing rows quote it."""
    key = (img.path, a)
    if key in _DIS:
        return _DIS[key]
    b = img.text[a - img.tlo:a - img.tlo + 16]
    with tempfile.NamedTemporaryFile(suffix=".bin") as f:
        f.write(b)
        f.flush()
        out = subprocess.run(
            ["objdump", "-D", "-b", "binary", "-mi386", "-M", "intel",
             f"--adjust-vma={a:#x}", f.name], capture_output=True,
            text=True).stdout
    s = "?"
    for line in out.splitlines():
        p = line.split("\t")
        if len(p) >= 3 and p[0].strip().rstrip(":") == f"{a:x}":
            s = " ".join(p[2].split())
            s = s.replace(" PTR ", " ptr ").replace("DWORD", "dword") \
                 .replace("WORD", "word").replace("BYTE", "byte")
            hexb = p[1].strip()
            s = f"{s}` ({hexb})"
            break
    s = "`" + s if s != "?" else "?"
    _DIS[key] = s
    return s


PADB = (0x90, 0xCC)
LEANOPS = (b"\x8d\xa4\x24\x00\x00\x00\x00", b"\x8d\x9b\x00\x00\x00\x00",
           b"\x8d\x64\x24\x00", b"\x8d\x49\x00", b"\x8b\xff", b"\x8b\xc0",
           b"\x8d\xa4\x20\x00\x00\x00\x00", b"\x8d\x76\x00", b"\x8d\x7f\x00",
           b"\x8d\xb6\x00\x00\x00\x00", b"\x8d\xbf\x00\x00\x00\x00",
           b"\x8d\x74\x26\x00", b"\x89\xf6")


def skip_pad(img, a, hi):
    t, tlo = img.text, img.tlo
    while a < hi:
        if t[a - tlo] in PADB:
            a += 1
            continue
        for p in LEANOPS:
            if t[a - tlo:a - tlo + len(p)] == p:
                a += len(p)
                break
        else:
            return a
    return a


def statuses(path):
    out = {}
    for r in csv.DictReader(open(path)):
        f = r["function"]
        if f.startswith("sub_"):
            try:
                out.setdefault(r["target"], {})[int(f[4:], 16)] = r["status"]
            except ValueError:
                pass
    return out


def all_descents(img, starts):
    """Every call/jmp in the decode of every row (each from its own start,
    within its own extent): the "real" references, as against an e8 byte
    that merely happens to sit in an operand."""
    desc = {}
    refs = {}
    for i, a in enumerate(starts):
        hi = starts[i + 1] if i + 1 < len(starts) else img.thi
        d = Descent(img, a, a, hi)
        desc[a] = d
        for f, to, k in d.branches:
            refs.setdefault(to, []).append((f, k))
    return desc, refs


def is_text(c):
    return 0x20 <= c < 0x7F


def texty(q):
    """Four bytes of text: printable bytes and NULs, one printable at least."""
    return len(q) == 4 and any(is_text(c) for c in q) and \
        all(is_text(c) or c == 0 for c in q)


def data_copy(img, o, align=16):
    """(va, what) if the dword at file offset `o` is data that cannot be a
    pointer to code, else None. Only these shapes are accepted:

      text    the dword starts inside a string of printable characters (the
              byte in front of it and its first byte are printable): it is
              part of that string
      short   its three low bytes are printable and its high byte is NUL (a
              string of three characters), and a dword 4 or 8 bytes in front
              of it or after it is text too (printable bytes and NULs, and
              not an `align`-aligned address in .text, which a table of
              function pointers holds), or it is in a zero-filled field (a
              NUL in front of it, four NULs after it): a short string in a
              table of strings, or a field of characters
      words   it, and the dwords on each side of it, read as 16-bit values,
              are all below 0x200, and the dwords on each side of it are not
              `align`-aligned addresses in .text: a table of 16-bit values
      rsrc    it is in a section that holds no pointers (the resources)
    """
    d = img.d
    for name, va, vs, rs, rp in img.secs:
        if rp <= o < rp + rs:
            break
    else:
        return None
    at = img.base + va + (o - rp)

    def fnptr(q):
        v = struct.unpack("<I", q)[0]
        return img.tlo <= v < img.thi and v % align == 0
    if name == ".text":
        return None
    if name in img.nopointers:
        return at, f"in {name}, which holds no pointers"
    if o < rp + 8 or o + 12 > rp + rs:
        return None
    if is_text(d[o]) and is_text(d[o - 1]):
        s = o
        while s > rp and is_text(d[s - 1]):
            s -= 1
        e = o
        while e < rp + rs and is_text(d[e]):
            e += 1
        return at, f'part of the string "{d[s:e].decode("latin-1")}"'
    if d[o + 3] == 0 and all(is_text(c) for c in d[o:o + 3]):
        near = (d[o - 4:o], d[o - 8:o - 4], d[o + 4:o + 8], d[o + 8:o + 12])
        if any(texty(q) and not fnptr(q) for q in near) or \
                (d[o - 1] == 0 and d[o + 4:o + 8] == b"\0\0\0\0"):
            return at, f'the string "{d[o:o + 3].decode("latin-1")}"'
    w = struct.unpack_from("<6H", d, o - 4)
    if all(x < 0x200 for x in w) and \
            not any(fnptr(d[q:q + 4]) for q in (o - 4, o + 4)):
        return at, f"two 16-bit values in a table of them ({d[o:o + 4].hex(' ')})"
    return None


def copies(data, x):
    out = []
    pat = struct.pack("<I", x)
    o = data.find(pat)
    while o >= 0:
        out.append(o)
        o = data.find(pat, o + 1)
    return out


def file_off(img, va):
    for name, sva, vs, rs, rp in img.secs:
        if img.base + sva <= va < img.base + sva + rs:
            return rp + va - img.base - sva
    return None


def aligned_pass(img, starts, src, st, trusted, align):
    """--aligned N: for an image whose functions all start on N-byte
    boundaries, prove each row R between two anchors against the anchor P in
    front of it, not against the row just before it (which can be a false
    row too). An anchor is an N-aligned row after padding, a `ret` or the
    end of a jump table (and not an entry of one), that a call reaches, that
    is a proven start or an export or an initializer, or whose address is
    in the file; and the code of the anchor in front of it does not run
    into it or over it. P is decoded by recursive descent over [P, the next
    anchor). The rows are taken in order, and the chain stops at the first
    row that fails.

    R is P's interior when nothing outside [P, the next anchor) calls or
    jumps to it, and the descent from P
      - has an instruction that straddles R's start (code does not overlap,
        so any copy of R's address in the file cannot be a pointer to it),
        reached other than by the return from a call that is followed by
        padding or an aligned address;
      - or reaches R's start with a conditional branch, an entry of its own
        jump table, a fall-through from an instruction that is not
        ret/jmp/int3, or the return from a call (an address that is not
        aligned and is not padding: no function starts there);
    and, in the second case, every copy of R's address in the file is an
    entry of P's own jump tables or data (data_copy)."""
    _desc, refs = all_descents(img, starts)
    want = {a for a, s in st.items() if s in CHECK}

    def anchor(a):
        """A row that starts a function: aligned, referenced, and after the
        end of the code in front of it (padding, a `ret`, or the last entry
        of a jump table)."""
        if a % align:
            return False
        t, o = img.text, a - img.tlo
        v = struct.unpack_from("<I", t, o - 4)[0]
        if not (t[o - 1] in (0x90, 0xCC, 0xC3) or t[o - 3] == 0xC2 or
                img.tlo <= v < img.thi):   # or the end of a jump table
            return False
        # but not an entry of that table
        if img.tlo <= struct.unpack_from("<I", t, o)[0] < img.thi:
            return False
        if any(k == "call" for _f, k in refs.get(a, ())) or \
                src.get(a) in TRUSTED_SRC:
            return True
        return trusted(a)

    props, taken = [], set()
    anchors = []
    for i, a in enumerate(starts):
        if not anchor(a):
            continue
        if anchors:
            # not an anchor when the code of the anchor in front of it runs
            # into it or over it
            q = starts[anchors[-1]]
            dq = Descent(img, q, q, a + 16)
            r = dq.insns.get(a)
            if dq.straddle(a) or (r and r[3] != "jmp"):
                continue
        anchors.append(i)
    for k, i in enumerate(anchors):
        p = starts[i]
        j = anchors[k + 1] if k + 1 < len(anchors) else len(starts)
        run = starts[i + 1:j]
        hi = starts[j] if j < len(starts) else img.thi
        if not run or not (want & set(run)):
            continue
        d = Descent(img, p, p, hi)
        if d.unknown:
            continue
        tabs = set()
        for lo_t, hi_t in d.tables:
            o = file_off(img, lo_t)
            if o is not None:
                tabs.update(range(o, o + hi_t - lo_t, 4))
        for n in run:
            outside = [f for f, kk in refs.get(n, ()) if not (p <= f < hi)]
            if outside:
                break
            cp = copies(img.d, n)
            ntab = sum(1 for o in cp if o in tabs)
            data = [data_copy(img, o, align) for o in cp if o not in tabs]
            why = None
            sd = d.straddle(n)
            ins = d.insns.get(n)
            e = d.ending_at(n)

            def after_call(a0):
                """Why a0, the return address of a call, is in P: it is not
                aligned and not padding (no function starts there), or a
                conditional branch of P before it jumps past it (P's code
                goes on after it). None if neither."""
                if a0 % align and img.text[a0 - img.tlo] not in PADB:
                    return (f"0x{a0:08x} is not {align}-aligned and not "
                            f"padding, so no function starts there")
                for f, to, kk in d.branches:
                    if kk == "jcc" and f < a0 < to < hi:
                        return (f"0x{f:08x} {intel(img, f)} of that function "
                                f"jumps past 0x{a0:08x}")
                return None

            if sd:
                a0, how = sd
                if how == "call-fall" and not after_call(a0):
                    break
                why = (f"decoded from that start, 0x{a0:08x} is "
                       f"{intel(img, a0)}, so 0x{n:08x} is inside it")
                if how == "call-fall":
                    why += f" (it follows a call: {after_call(a0)})"
                if cp:
                    why += (f" (the {len(cp)} dword(s) in the file equal to "
                            f"0x{n:08x} cannot be pointers to it)")
            elif ins:
                if any(x is None for x in data):
                    break
                jcc = [f for f, to, kk in d.branches
                       if to == n and kk == "jcc"]
                if jcc:
                    why = (f"0x{jcc[0]:08x} {intel(img, jcc[0])} in that "
                           f"function branches to it")
                elif ins[3] == "table" and ntab:
                    why = "an entry of the jump table of that function"
                elif e and (e[1] == 0xE8 or (e[1] == 0xFF and
                                             e[2] in (2, 3))) and \
                        after_call(n):
                    why = (f"0x{e[0]:08x} {intel(img, e[0])} in that function "
                           f"returns to it ({after_call(n)})")
                elif e and (e[3] != "call-fall" or after_call(e[0])) and \
                        not (e[1] in (0xC3, 0xC2, 0xCC, 0xCB, 0xCA, 0xCF,
                                      0xF4, 0xE9, 0xEB, 0xE8) or
                             (e[1] == 0xFF and e[2] in (2, 3, 4, 5))):
                    why = (f"0x{e[0]:08x} {intel(img, e[0])} falls through "
                           f"into 0x{n:08x}")
                    if e[3] == "call-fall":
                        why += (f" (it follows a call: "
                                f"{after_call(e[0])})")
                if why is None:
                    break
                if data:
                    shown = "; ".join(f"at 0x{va:08x}, {w}"
                                      for va, w in data[:3])
                    more = "; ..." if len(data) > 3 else ""
                    why += (f" (the {len(data)} dword(s) in the file equal "
                            f"to 0x{n:08x} are data, not pointers: "
                            f"{shown}{more})")
                if ntab:
                    why += (f" (its {ntab} other copy(ies) are entries of "
                            f"that function's jump tables)"
                            if ins[3] != "table" else
                            f" ({ntab} entry(ies) of that table)")
            else:
                break
            tail = "" if cp else " and no copy of the address is in the file"
            why = (f"NOT A FUNCTION: interior block of 0x{p:08x}: {why}; "
                   f"nothing calls or jumps to 0x{n:08x} from outside "
                   f"it{tail}")
            props.append(("x", (f"0x{n:08x}", why), p, n,
                          st.get(p, "?"), st.get(n, "?")))
            taken.add(n)
    return props, taken


def check_target(t, st, align=None):
    label = t["label"]
    img, starts, sizes = progress._enum_with_sizes(t["shipped"], label)
    _s, src = enumerate_functions(img)
    splits = progress._extent_splits().get(label, set())
    rem = progress._REMAINDER_STARTS.get(label, set())
    phantom = progress._phantom_index(label)
    data = img.d
    tlo, thi = img.tlo, img.thi
    abs_cache = {}
    refs = {}

    def nabs(x):
        if x not in abs_cache:
            abs_cache[x] = data.count(struct.pack("<I", x))
        return abs_cache[x]

    def trusted(a):
        if a in splits or a in rem:
            return True
        if nabs(a) or any(k == "call" for _f, k in refs.get(a, ())):
            return True
        return src.get(a) in TRUSTED_SRC

    props = []          # (kind, file-row tuple)
    taken = set()
    if align:
        _d, refs = all_descents(img, starts)
        props, taken = aligned_pass(img, starts, src, st, trusted, align)
        starts = [a for a in starts if a not in taken]
    idx = {a: i for i, a in enumerate(starts)}

    def ext(i):
        return starts[i + 1] if i + 1 < len(starts) else thi

    desc, refs = all_descents(img, starts)

    want = {a for a, s in st.items() if s in CHECK}
    for i, p in enumerate(starts):
        # --aligned replaces this pass: it proves the same shapes against
        # an anchor, never against a row that can be false itself
        if align or i + 1 >= len(starts) or p in taken:
            continue
        n = starts[i + 1]
        if p not in want and n not in want:
            continue
        if not trusted(p):
            continue
        j = i + 1
        hi = ext(j)
        while j < len(starts):
            n = starts[j]
            if n in phantom:
                break
            if not (p in want or n in want or j > i + 1):
                break
            d = Descent(img, p, p, hi)
            if d.unknown:
                break
            # references from N's own descent back to N (a loop to its own
            # head) are not references from outside either
            outside = [f for f, k in refs.get(n, ())
                       if not (p <= f < n) and not (n <= f < hi)]
            if outside:
                break
            why = None
            jcc = [f for f, to, k in d.branches if to == n and k == "jcc"]
            jmp = [f for f, to, k in d.branches if to == n and k == "jmp"]
            sd = d.straddle(n)
            if sd and sd[1] not in ("call-fall",):
                # An instruction reached from P's start overlaps N's start:
                # no compiler emits overlapping code, so this holds even if
                # a dword somewhere happens to equal N's address.
                a0, _h = sd
                why = (f"decoded from that start, 0x{a0:08x} is "
                       f"{intel(img, a0)}, so 0x{n:08x} is inside it")
                if nabs(n):
                    why += (f" (the {nabs(n)} dword(s) in the file equal to "
                            f"0x{n:08x} cannot be pointers to it)")
            elif nabs(n):
                break
            elif jcc:
                why = (f"0x{jcc[0]:08x} {intel(img, jcc[0])} in that "
                       f"function branches to it")
            elif jmp:
                back = [f for f, to, k in desc[n].branches
                        if k in ("jcc", "jmp") and p < to < n]
                if back:
                    to = [to for f, to, k in desc[n].branches if f == back[0]][0]
                    why = (f"0x{jmp[0]:08x} {intel(img, jmp[0])} in that "
                           f"function jumps to it, and its own 0x{back[0]:08x} "
                           f"{intel(img, back[0])} branches back to 0x{to:08x} "
                           f"inside that function")
            if why is None:
                e = d.ending_at(n)
                if e and e[3] != "call-fall":
                    a0, op, reg, _h = e
                    stop = op in (0xC3, 0xC2, 0xCC, 0xCB, 0xCA, 0xCF, 0xF4,
                                  0xE9, 0xEB, 0xE8) or \
                        (op == 0xFF and reg in (2, 3, 4, 5))
                    if not stop:
                        why = (f"0x{a0:08x} {intel(img, a0)} falls through "
                               f"into 0x{n:08x}")
            if why is None:
                break
            tail = ("" if nabs(n) else " and no copy of the address is in "
                    "the file")
            why = (f"NOT A FUNCTION: interior block of 0x{p:08x}: {why}; "
                   f"nothing calls or jumps to 0x{n:08x} from outside "
                   f"it{tail}")
            props.append(("x", (f"0x{n:08x}", why), p, n,
                          st.get(p, "?"), st.get(n, "?")))
            taken.add(n)
            j += 1
            hi = ext(j) if j < len(starts) else thi

    # (s) merged rows
    for i, x in enumerate(starts):
        if st.get(x) not in CHECK or x in taken:
            continue
        hi = ext(i)
        d = desc[x]
        if d.unknown or d.indirect or d.fs or not d.insns:
            continue
        e = d.end()
        for lo_t, hi_t in d.tables:
            if lo_t <= e:
                e = max(e, hi_t)
        last = max(d.insns)
        if d.insns[last][1] not in (0xC3, 0xC2, 0xE9, 0xEB):
            continue
        y = skip_pad(img, e, hi)
        if y >= hi or y == e:
            continue
        if any(lo_t <= y < hi_t for lo_t, hi_t in d.tables):
            continue
        if any(to == y for _f, to, _k in d.branches):
            continue
        dy = Descent(img, y, y, hi)
        if dy.unknown or not dy.insns:
            continue
        r = refs.get(y, [])
        ref = (f"{len([1 for f, k in r if k == 'call'])} call(s) and "
               f"{nabs(y)} copy(ies) of the address elsewhere")
        why = (f"a function start the enumeration merged into 0x{x:08x}: "
               f"decoded from that start, its code ends at 0x{e:08x} "
               f"(0x{last:08x} {intel(img, last)}), then padding to "
               f"0x{y:08x}, which nothing in that function branches to; "
               f"{ref}")
        props.append(("s", (label, f"0x{y:08x}", why), x, y,
                      st.get(x, "?"), "-"))
    return props


def main():
    args = sys.argv[1:]
    csvp = os.path.join(progress.OUT, "functions.csv")
    only = []
    write = False
    align = None
    while args:
        a = args.pop(0)
        if a == "--csv":
            csvp = args.pop(0)
        elif a == "--target":
            only.append(args.pop(0))
        elif a == "--write":
            write = True
        elif a == "--aligned":
            align = int(args.pop(0), 0)
        else:
            sys.exit(__doc__)
    st = statuses(csvp)
    for t in progress.TARGETS:
        if t.get("kind") != "image" or not os.path.exists(t["shipped"]):
            continue
        if only and t["label"] not in only and t["stem"] not in only:
            continue
        props = check_target(t, st.get(t["label"], {}), align)
        print(f"== {t['label']}: {len(props)} proposal(s)")
        for kind, row, p, n, sp, sn in props:
            print(f"  [{kind}] 0x{p:08x}({sp}) <- 0x{n:08x}({sn})\n"
                  f"      {row[-1]}")
        if write and props:
            ex = [r for k, r, *_ in props if k == "x"]
            sp = [r for k, r, *_ in props if k == "s"]
            if ex:
                f = os.path.join(progress.DATA,
                                 f"{t['stem']}-screen-exclude.csv")
                new = not os.path.exists(f)
                with open(f, "a", newline="") as fh:
                    w = csv.writer(fh)
                    if new:
                        w.writerow(["addr", "reason"])
                    w.writerows(ex)
            if sp:
                with open(os.path.join(progress.DATA, "extent-splits.csv"),
                          "a", newline="") as fh:
                    csv.writer(fh).writerows(sp)


if __name__ == "__main__":
    main()
