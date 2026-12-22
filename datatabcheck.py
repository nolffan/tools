#!/usr/bin/env python3
"""Check our initialised data tables against the retail ones, entry by entry.

Why: progress.py compares code with the relocated operands masked, so the
code that reads a table (`call [g_ObjectTypeFns+eax+8]`) is identical
whatever the table holds. datacheck.py reads only text, vtabcheck.py only
C++ vtables (`??_7`), datarefcheck.py only where code points. A C array of
function pointers with one wrong entry (Shogo's g_ObjectTypeFns had
wm_GetCenter where retail has obj_NormalGetCenter), a struct whose pointer
is NULL where retail links it (g_ModelRefType.m_pNext), a table one entry
too long (d3d.ren's g_ObjectHandlers), and two look-alike functions paired
the wrong way round (DosFileStream/RezFileStream::Release,
CompareStrings/CompareStringsUpper) all scored identical.

What, for each target:

  1. PAIRS. Each identical row of out/progress/pairs.csv is checked by what
     its operands name (pairverify.py): the callees through the pairing,
     or by their bodies (a C runtime function is not paired); the data
     through the shipped addresses the identical functions vote for; the
     imports by name; the strings by text. Functions of ours with the same
     masked bytes are a group: an assignment of the group's shipped
     addresses with no contradiction, where the present one has some, is a
     SWAP. A row with a contradiction and no such assignment is
     CONTRADICTED. Later steps use the corrected pairing, without the
     contradicted rows.
  2. TABLES. Every data symbol of our map in an initialised data section of
     one of our objects that has relocations (function-pointer tables,
     structs with pointers, command and variable tables). Vtables (`??_7`)
     are vtabcheck.py's; they are used here only as anchors. Its retail
     address comes from (in this order):
       code     the DIR32 operands of the paired identical functions (a
                vote at the symbol's start wins);
       layout   the same address, when our section and the retail one
                have the same address and size;
       search   the retail data sections, for the sequence of paired
                function addresses the table holds (each entry an anchor),
                or pointers to the same strings;
       pointer  a pointer in a table already placed (propagation).
     (The source's address comments are not read: they are prose.)
     Each entry is compared: a relocated dword (our object's relocations
     say which) through the pairing (a function), the votes (a datum),
     the text (a string), or the name (an import); every other byte as
     raw bytes. The length: our object (to the next symbol in its object)
     must not run past the next retail object (LONG; fewer than 8 zero
     bytes past it are taken for alignment), and the retail bytes after our
     end must not go on with entries of the table's pattern of pointers
     (SHORT; two entries for a table of single pointers).
  3. IMMEDIATES. Each function address that a checked identical function
     stores (a DIR32 operand to code: `mov [g_Handlers+8], offset fn`,
     `pClientDE->X = fn`), through the pairing.

A problem is held to progress/datatab-known.txt like the other gates:
`<target><TAB><key><TAB><reason>`, the key a table's symbol,
`imm:<function>+0x<offset>` or `pair:<function>`. A problem not in the
list fails the check. An entry that no longer differs is reported, and
`update` drops it.

Opt-in: only the targets that progress/targets.py opts in are checked
(DATATAB = True at module level for every image target, or a target's
`datatab=True`; a target's `datatab=False` leaves it out). Without that,
`check` passes and says so.

Usage:
  datatabcheck.py check [--hashes]      every opted-in target (make progress)
  datatabcheck.py update [--hashes]     the same, and drop fixed entries
  datatabcheck.py ci                    without the retail images: the tables
                                        progress/hashes/datatab.tsv records
  datatabcheck.py baseline REASON       list every present problem
  datatabcheck.py show <target> [--image=PATH] [--all] [--pairs=CSV]
                                        one target, every finding (and with
                                        --all every table); --image checks
                                        another image of ours (same map)
  datatabcheck.py selftest <target>     put a wrong function in one entry of
                                        a checked table in a copy of our
                                        image; the check must find it

It reads out/progress/pairs.csv: run progress.py first (make progress
does). --hashes writes out/progress/hashes/datatab.tsv (each checked
table's entries as the symbols they name), which `ci` checks against.
"""
import collections
import csv
import hashlib
import os
import re
import shutil
import struct
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pairverify import (Image, Map, Coff, Judge, check_pairs, data_layout,  # noqa: E402
                        load_objs, masked,
                        obj_key, DIR32, DIR32NB, REL32, SCN_CODE, SCN_IDATA,
                        SCN_UDATA)

KNOWN = "progress/datatab-known.txt"
HASH_FILE = "datatab.tsv"
HASH_HEADER = """\
## Our data tables as ext/tools/datatabcheck.py last verified them against
## the retail images, for the check without them (`datatabcheck.py ci`;
## written by `check --hashes`). Only symbols of ours and lengths.
## T <target> <table> <size> <SHA-256 of its entries> <object>
##   each dword: `s:<text>` for a pointer to a string, `<symbol>+<offset>`
##   for a pointer into our image (the first symbol by name; the statics
##   the map does not list are placed from our objects), else its hex
"""

# data symbols that are not tables of the source's (compiler and linker
# made), and sections that are not data the source initialised
SKIP_SYM = re.compile(r"(\?\?_7|\?\?_R|\?\?_C@|__real@|\$SG|\$T\d|__imp_|"
                      r"__IMPORT_DESCRIPTOR|__NULL_IMPORT|\x7f|___x[cipt][az])")
SKIP_SEC = re.compile(r"\.(xdata|pdata|CRT|idata|debug|drectve|rsrc|tls|edata|sxdata)",
                      re.I)


def anon(sym):
    """A symbol without its anonymous namespace's name (it differs from one
    build to the next)."""
    return re.sub(r"\?%[^@]*@|\?A0x[0-9a-f]+@", "?%@", sym)


class Table:
    """A data symbol of ours: where it is, how long, its relocations."""
    __slots__ = ("name", "obj", "oa", "size", "relocs", "base", "method")

    def __init__(self, name, obj, oa, size, relocs):
        self.name, self.obj, self.oa, self.size = name, obj, oa, size
        self.relocs = relocs            # {offset: (type, target name)}
        self.base, self.method = None, None


def read_pairs(path, label):
    out = []
    for r in csv.DictReader(open(path)):
        if r["target"] != label:
            continue
        mod, _, sym = r["symbol"].partition(":")
        out.append((int(r["shipped"], 16), r["status"], mod, sym))
    return out


class Check:
    """The check of one target. inputs: the label, the shipped image, our
    image and map, our objects and libraries, the pairing [(shipped
    address, status, module, symbol)], and the shipped .text as
    progress.py reads it (a target's `iat_calls`), if it differs."""

    def __init__(self, label, ship_path, our_path, map_path, obj_paths, pairs,
                 text_override=None):
        self.label = label
        self.ship = Image(ship_path, text_override=text_override)
        self.ours = Image(our_path)
        self.map = Map(map_path)
        self.tmp = tempfile.mkdtemp(prefix="datatab-")
        try:
            self.objs = load_objs(obj_paths, self.tmp)
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)
        self.pairs = pairs
        self.problems = collections.OrderedDict()   # key -> [lines]
        self.notes = []
        self.stats = collections.Counter()
        self.tables = []
        self.hash_rows = []
        self.swaps = []
        self.contradicted = []

    # ---- our objects ------------------------------------------------------
    def our_functions(self):
        """{(obj key, name): (code, mask, relocs)}, and {name: [obj key]}."""
        funcs, by_name = {}, collections.defaultdict(list)
        for k, c in self.objs.items():
            for n, f in c.functions().items():
                funcs[(k, n)] = f
                by_name[n].append(k)
        return funcs, by_name

    def our_tables(self):
        """Every data symbol of our objects that our map places, with its
        extent in its object and its relocations."""
        out, extent = [], data_layout(self.objs, self.map, SKIP_SEC)
        for k, c in self.objs.items():
            mod = "%s:%s" % k if k[0] else k[1]
            for si, (sname, flags, raw, rels) in enumerate(c.secs, 1):
                if flags & SCN_CODE or SKIP_SEC.match(sname):
                    continue
                syms = c.defined(si)
                for j, (v, name, st, isf) in enumerate(syms):
                    if isf:
                        continue
                    end = len(raw)
                    for v2, _n2, _s2, _f2 in syms[j + 1:]:
                        if v2 > v:
                            end = v2
                            break
                    oa = self.map.addr(name, mod, strict=st == 3)
                    if oa is None or end <= v:
                        continue
                    if SKIP_SYM.match(name) or not flags & SCN_IDATA or \
                            flags & SCN_UDATA:
                        continue
                    relocs = {}
                    for off, idx, typ in rels:
                        if v <= off < end and off + 4 <= end:
                            tn = c.syms.get(idx, ("?",))[0]
                            relocs[off - v] = (typ, tn)
                    if relocs:
                        out.append(Table(name, k, oa, end - v, relocs))
        return out, extent

    # ---- the check --------------------------------------------------------
    def problem(self, key, line):
        self.problems.setdefault(key, []).append(line)

    def run(self):
        funcs, by_name = self.our_functions()
        tables, extent = self.our_tables()
        omap = self.map

        # the pairing, as our addresses
        fpair = collections.defaultdict(set)
        ident = []          # [name, obj key, our address, shipped, relocs, shape]
        for sa, status, mod, sym in self.pairs:
            k = obj_key(mod)
            oa = omap.addr(sym, mod)
            if oa is None:
                continue
            fpair[oa].add(sa)
            f = funcs.get((k, sym))
            if f is None and len(by_name.get(sym, ())) >= 1:
                f = funcs.get((by_name[sym][0], sym))
            if status == "identical" and f is not None:
                code, mask, rl = f
                ident.append([sym, k, oa, sa, rl, masked(code, mask)])
        J = Judge(self.ours, self.ship, omap, fpair, extent)
        self.judge = J

        # 1. the pairs, checked by what they name
        moved, contra = check_pairs(J, ident, fpair)
        for name, _oa, old, new in moved:
            self.swaps.append((name, old, new))
            self.problem("pair:" + name,
                         "SWAP %s: pairs.csv has it at 0x%08x; what it names fits 0x%08x"
                         % (name, old, new))
        bad_pairs = set()
        for name, sa, (hard, weak, agree) in contra:
            bad_pairs.add((name, sa))
            m = next(m for m in ident if m[0] == name and m[3] == sa)
            why = [x for x in J.at(m[2], sa, m[4]) if x[1] == "hard"]
            types = dict(m[4])
            if why and all(types.get(x[0]) == DIR32 and self.ours.is_code(x[2])
                           for x in why):
                # only function addresses it stores: those are the finding
                for off, _v, ov, sv in why:
                    self.problem("imm:%s+0x%x" % (name, off),
                                 "IMM %s+0x%x (retail 0x%08x): ours %s retail 0x%08x %s"
                                 % (name, off, sa, self.oname(ov), sv, self.sname(sv)))
                continue
            self.contradicted.append((name, sa, why))
            if why:
                self.problem("pair:" + name,
                             "CONTRADICTED %s at 0x%08x: %d operand(s) name something "
                             "else (first: +0x%x ours 0x%08x %s, retail 0x%08x %s)"
                             % (name, sa, len(why), why[0][0], why[0][2],
                                self.oname(why[0][2]), why[0][3], self.sname(why[0][3])))
            else:
                self.problem("pair:" + name,
                             "CONTRADICTED %s at 0x%08x: the shipped code names another "
                             "address of its look-alikes where our code names it"
                             % (name, sa))
        trusted = [m for m in ident if (m[0], m[3]) not in bad_pairs]
        J.base, conflicts = J.vote([(m[2], m[3], m[4]) for m in trusted])
        self.stats["pairs checked"] = len(ident)
        for a, c in conflicts.items():
            if a in J.base:
                self.notes.append("votes disagree for %s: %s" % (
                    self.oname(a), ", ".join("0x%08x x%d" % kv for kv in
                                             sorted(c.items(), key=lambda kv: -kv[1])[:4])))

        # 2. the tables
        method = {a: "code" for a in J.base}
        self.layout_bases(tables, J, method)
        self.search_bases(tables, J, method)
        done = set()
        inferred = {}
        for _pass in range(8):
            progress_ = False
            for t in tables:
                if t.oa in done or t.oa not in J.base:
                    continue
                done.add(t.oa)
                progress_ = True
                t.base, t.method = J.base[t.oa], method.get(t.oa, "pointer")
                self.compare(t, J, inferred, method)
            if not progress_:
                break
        self.tables = tables
        for t in tables:
            if t.base is None:
                self.stats["tables unplaced"] += 1
                if self.verbose_all:
                    self.notes.append("NOBASE %s ours 0x%08x size 0x%x [%s]: no retail "
                                      "address found" % (t.name, t.oa, t.size, t.obj[1]))
        self.length(tables, J)
        # 3. the function addresses code stores
        self.immediates(trusted, J)
        return self

    def oname(self, a):
        n = self.map.name(a)
        if n:
            return n
        s = self.map.containing(a)
        return "%s+0x%x" % (self.map.name(s), a - s) if s is not None else "0x%08x" % a

    def sname(self, a):
        ours = sorted(self.judge.finv.get(a, ()))
        return "(= our %s)" % self.oname(ours[0]) if ours else ""

    def search_bases(self, tables, J, method):
        """A table no identical function names: look for the sequence of
        shipped functions its entries are paired with, or for the strings
        it points to, in the retail data sections."""
        secs = [s for s in self.ship.secs
                if not s[5] & SCN_CODE and s[3] and s[0] not in (".rsrc", ".reloc")]
        blobs = [(s[1], self.ship.d[s[4]:s[4] + s[3]]) for s in secs]
        for t in tables:
            if t.oa in J.base:
                continue
            code, strs = [], []
            for off, (typ, _tn) in sorted(t.relocs.items()):
                if typ != DIR32:
                    continue
                ov = self.ours.dword(t.oa + off)
                if ov is None:
                    continue
                if self.ours.is_code(ov) and J.fpair.get(ov):
                    code.append((off, J.fpair[ov]))
                elif self.ours.is_data(ov):
                    s = self.ours.cstr(ov)
                    if s is not None and len(s) >= 4:
                        strs.append((off, s))
            if len(code) + len(strs) < 2:
                continue
            cands = collections.Counter()
            if code:
                # (every entry is an anchor: one wrong entry must not hide
                # the table)
                for o0, want0 in code[:8]:
                    for w in want0:
                        needle = struct.pack("<I", w)
                        for lo, blob in blobs:
                            i = blob.find(needle)
                            while i >= 0:
                                cands[lo + i - o0] += 0
                                i = blob.find(needle, i + 1)
            else:
                o0, s0 = strs[0]
                for lo, blob in blobs:
                    i = blob.find(s0.encode("latin-1") + b"\0")
                    while i >= 0:
                        sva = lo + i
                        needle = struct.pack("<I", sva)
                        for lo2, blob2 in blobs:
                            j = blob2.find(needle)
                            while j >= 0:
                                cands[lo2 + j - o0] += 0
                                j = blob2.find(needle, j + 1)
                        i = blob.find(s0.encode("latin-1") + b"\0", i + 1)
            scored = []
            for c in cands:
                sc = sum(1 for o, w in code if self.ship.dword(c + o) in w)
                sc += sum(1 for o, s in strs
                          if self.ship.cstr(self.ship.dword(c + o) or 0) == s)
                scored.append((sc, c))
            scored.sort(reverse=True)
            need = max(2, (len(code) + len(strs) + 1) // 2)
            if scored and scored[0][0] >= need and \
                    (len(scored) == 1 or scored[1][0] < scored[0][0]):
                J.base[t.oa] = scored[0][1]
                method[t.oa] = "search"

    def layout_bases(self, tables, J, method):
        """Our data section at the retail one's address with the retail
        size: the table is at its own address."""
        same = []
        for s in self.ours.secs:
            r = self.ship.sec_named(s[0])
            if r and not s[5] & SCN_CODE and r[1] == s[1] and r[2] == s[2] and r[3] == s[3]:
                same.append((s[1], s[1] + s[2]))
        for t in tables:
            if t.oa not in J.base and any(lo <= t.oa < hi for lo, hi in same):
                J.base[t.oa] = t.oa
                method[t.oa] = "layout"

    def compare(self, t, J, inferred, method):
        ob = self.ours.read(t.oa, t.size)
        sb = self.ship.read(t.base, t.size)
        tag = "%s ours 0x%08x retail 0x%08x (%s) size 0x%x" % (
            t.name, t.oa, t.base, t.method, t.size)
        if ob is None or sb is None or len(sb) < len(ob):
            self.problem(t.name, "OUTSIDE %s: the retail address is not in a data "
                         "section for the whole size" % tag)
            return
        bad, nptr, ok, unk = [], 0, 0, 0
        covered = set()
        for off, (typ, tn) in sorted(t.relocs.items()):
            covered.update(range(off, off + 4))
            if typ not in (DIR32, DIR32NB):
                continue
            ov = struct.unpack_from("<I", ob, off)[0]
            sv = struct.unpack_from("<I", sb, off)[0]
            if typ == DIR32NB:
                ov = (ov + self.ours.base) & 0xFFFFFFFF
                sv = (sv + self.ship.base) & 0xFFFFFFFF
            nptr += 1
            if not self.ours.in_image(ov):
                if ov != sv:
                    bad.append("+0x%x VALUE ours 0x%08x (%s) retail 0x%08x" % (off, ov, tn, sv))
                else:
                    ok += 1
                continue
            v = J.operand(ov, sv)
            if v is None and self.ours.is_data(ov) and self.ship.is_data(sv):
                h = J.holder(ov)
                if h is not None:
                    want = (sv - h[1]) & 0xFFFFFFFF
                    if h[0] in inferred and inferred[h[0]] != want:
                        v = "hard"
                    elif h[0] not in J.base:
                        inferred[h[0]] = want
                        J.base[h[0]] = want
                        method[h[0]] = "pointer"
            if v == "agree":
                ok += 1
            elif v == "hard":
                kind = "FUNC" if self.ours.is_code(ov) else "DATA"
                exp = ""
                if kind == "FUNC" and J.fpair.get(ov):
                    exp = " [paired 0x%s]" % ",0x".join("%08x" % x for x in sorted(J.fpair[ov]))
                elif kind == "DATA":
                    h = J.holder(ov)
                    if h is not None and h[0] in J.base:
                        exp = " [expected 0x%08x]" % ((J.base[h[0]] + h[1]) & 0xFFFFFFFF)
                bad.append("+0x%x %s ours %s%s retail 0x%08x %s" % (
                    off, kind, self.oname(ov), exp, sv, self.sname(sv)))
            else:
                unk += 1
        # every other byte: raw
        i = 0
        while i < len(ob):
            if i in covered or ob[i] == sb[i]:
                i += 1
                continue
            j = i - i % 4
            e = min(j + 4, len(ob))
            bad.append("+0x%x VALUE ours %s retail %s" % (
                j, ob[j:e].hex(), sb[j:e].hex()))
            i = e
        self.stats["tables"] += 1
        self.stats["pointers"] += nptr
        self.stats["pointers agree"] += ok
        self.stats["pointers unverified"] += unk
        if bad:
            self.problem(t.name, "BAD %s: %d of %d pointer(s) agree [%s]" % (
                tag, ok, nptr, t.obj[1] if not t.obj[0] else "%s:%s" % t.obj))
            for b in bad[:40]:
                self.problem(t.name, "    " + b)
            if len(bad) > 40:
                self.problem(t.name, "    ... %d more" % (len(bad) - 40))
        else:
            self.stats["tables agree"] += 1
            self.hash_rows.append(("T", self.label, t.name, t.size,
                                   table_sha(self.ours, self.map, t.oa, t.size),
                                   t.obj[1] if not t.obj[0] else "%s:%s" % t.obj))
        if self.verbose_all:
            self.notes.append("%s %s: %d of %d pointer(s) agree, %d unverified" % (
                "BAD" if bad else "ok", tag, ok, nptr, unk))

    verbose_all = False

    def length(self, tables, J):
        """Our object against the next retail object."""
        import bisect
        # retail object starts: what a vote at a symbol's start gave (our
        # vtables' among them), the tables placed, and the ends of
        # sections. (Not vtabaudit.py's tables: it takes a run of function
        # pointers inside a C table for a vtable.)
        starts = {J.base[a] for a in J.exact if a in J.base}
        starts |= {t.base for t in tables if t.base is not None}
        for s in self.ship.secs:
            starts.add(s[1] + s[2])
        starts_set = set(starts)
        starts = sorted(starts)
        for t in tables:
            if t.base is None:
                continue
            i = bisect.bisect_right(starts, t.base)
            if i >= len(starts):
                continue
            rext = starts[i] - t.base
            ob = self.ours.read(t.oa, t.size) or b""
            if rext < t.size:
                tail = ob[rext:]
                if any(tail) or len(tail) > 7 or any(o >= rext for o in t.relocs):
                    self.problem(t.name, "LONG %s: ours is 0x%x bytes; the next retail "
                                 "object is at 0x%08x, 0x%x after its start" % (
                                     t.name, t.size, starts[i], rext))
                continue
            # SHORT: the retail bytes after our end go on with entries of
            # the same pointers, where no known object starts (two entries
            # for a table of single pointers: any object that starts with a
            # pointer looks like one)
            p = stride(t, ob)
            if not p or t.base + t.size in starts_set:
                continue
            last = [o for o in t.relocs if o >= t.size - p]
            rows = 2 if p == 4 else 1
            if not last or t.size + rows * p > rext:
                continue

            def row_goes_on(k):
                for o in last:
                    ov = struct.unpack_from("<I", ob, o)[0]
                    sv = self.ship.dword(t.base + o + k * p)
                    if not sv or not (
                            self.ours.is_code(ov) and self.ship.is_code(sv) or
                            self.ours.is_data(ov) and self.ship.is_data(sv)):
                        return False
                return True
            if all(row_goes_on(k) for k in range(1, rows + 1)):
                self.problem(t.name, "SHORT %s: ours ends after 0x%x bytes; the "
                             "retail table continues (another 0x%x-byte entry of "
                             "pointers at 0x%08x)" % (t.name, t.size, p, t.base + t.size))

    def immediates(self, trusted, J):
        n = ok = 0
        for name, _k, oa, sa, relocs, _shape in trusted:
            for off, typ in relocs:
                if typ != DIR32:
                    continue
                ov, sv = self.ours.dword(oa + off), self.ship.dword(sa + off)
                if ov is None or sv is None or not self.ours.is_code(ov):
                    continue
                n += 1
                v = J.operand(ov, sv)
                if v == "agree":
                    ok += 1
                elif v == "hard":
                    key = "imm:%s+0x%x" % (name, off)
                    self.problem(key, "IMM %s+0x%x (retail 0x%08x): ours %s retail 0x%08x %s"
                                 % (name, off, sa, self.oname(ov), sv, self.sname(sv)))
        self.stats["immediates"] = n
        self.stats["immediates agree"] = ok

    def summary(self):
        s = self.stats
        return ("%d pairs checked (%d swapped, %d contradicted); %d tables compared "
                "(%d agree; %d with no retail address), %d of %d pointers agree (%d "
                "unverified); %d function immediates, %d agree; %d problem(s)" % (
                    s["pairs checked"], len(self.swaps), len(self.contradicted),
                    s["tables"], s["tables agree"], s["tables unplaced"],
                    s["pointers agree"], s["pointers"],
                    s["pointers unverified"], s["immediates"], s["immediates agree"],
                    len(self.problems)))


def stride(t, ob):
    """The entry size of a table, from the pattern of its pointers: the
    smallest step at which every pointer has a pointer (or a zero) a step
    before and after it, with pointers in at least two entries."""
    rel = set(t.relocs)
    if len(rel) < 2:
        return None
    for p in range(4, t.size // 2 + 1, 4):
        okp = True
        for o in rel:
            for q in (o + p, o - p):
                if 0 <= q and q + 4 <= t.size and q not in rel and \
                        struct.unpack_from("<I", ob, q)[0] != 0:
                    okp = False
                    break
            if not okp:
                break
        if okp and len({o // p for o in rel}) >= 2:
            return p
    return None


def table_sha(img, omap, oa, size):
    """The entries of our table at oa as the symbols they point to (see
    HASH_HEADER)."""
    b = img.read(oa, size) or b""
    toks = []
    for i in range(0, len(b), 4):
        if i + 4 > len(b):
            toks.append(b[i:].hex())
            continue
        d = struct.unpack_from("<I", b, i)[0]
        tok = None
        if d and img.in_image(d):
            s = img.cstr(d) if img.is_data(d) else None
            if s is not None and len(s) >= 2:
                tok = "s:" + s
            else:
                a = omap.containing(d)
                if a is not None:
                    tok = "%s+%x" % (anon(omap.name(a)), d - a)
        toks.append(tok or b[i:i + 4].hex())
    return hashlib.sha256("\n".join(toks).encode("latin-1", "replace")).hexdigest()


# ---- the project: targets, known list, hashes --------------------------------

def _project():
    import progress
    import tgt as tgt_mod
    return progress, tgt_mod


def opted(t, cfg):
    if t.get("kind") != "image":
        return False
    if "datatab" in t:
        return bool(t["datatab"])
    return bool(getattr(cfg, "DATATAB", False))


def check_target(t, image=None, pairs_csv=None, verbose_all=False):
    progress, tgt_mod = _project()
    REPO = progress.REPO
    ours = tgt_mod.built(t)
    mapf = tgt_mod.ourmap(t) if ours else None
    if not ours or not mapf:
        return None, "no build of ours with a map"
    pairs_csv = pairs_csv or os.path.join(REPO, progress.OUT, "pairs.csv")
    if not os.path.exists(pairs_csv):
        return None, "no %s: run progress.py first" % pairs_csv
    if image is None and os.path.getmtime(pairs_csv) < os.path.getmtime(os.path.join(REPO, ours)):
        return None, "%s is older than %s: run progress.py first" % (pairs_csv, ours)
    objs = [os.path.join(REPO, o) for o in progress.image_objs(t, ours)]
    pairs = read_pairs(pairs_csv, t["label"])
    text = None
    if t.get("iat_calls"):
        pe = progress.Pe(os.path.join(REPO, t["shipped"]))
        tva, tvs, trp = pe.secs[".text"]
        text = (tva, progress._restore_iat_calls(t, pe.d[trp:trp + tvs], tva))
    c = Check(t["label"], os.path.join(REPO, t["shipped"]),
              image or os.path.join(REPO, ours), os.path.join(REPO, mapf), objs,
              pairs, text)
    c.verbose_all = verbose_all
    return c.run(), None


def load_known(repo):
    out = collections.OrderedDict()
    p = os.path.join(repo, KNOWN)
    if os.path.exists(p):
        for line in open(p, encoding="ascii"):
            if line.startswith("#") or not line.strip():
                continue
            lab, key, why = (line.rstrip("\n").split("\t", 2) + [""])[:3]
            out[(lab, key)] = why
    return out


def write_known(repo, drop):
    p = os.path.join(repo, KNOWN)
    lines = open(p, encoding="ascii").read().split("\n")
    out = [l for l in lines if l.startswith("#") or not l.strip() or
           tuple(l.split("\t", 2)[:2]) not in drop]
    keep = []
    for i, line in enumerate(out):
        if line.startswith("# "):
            nxt = next((l for l in out[i + 1:] if l.strip()), "")
            if not nxt or nxt.startswith("# "):
                continue
        if line or (keep and keep[-1]):
            keep.append(line)
    open(p, "w", encoding="ascii").write("\n".join(keep).rstrip("\n") + "\n")


def run_targets(mode, hashes=False, reason=None):
    progress, _tgt = _project()
    REPO = progress.REPO
    cfg = progress.cfg
    targets = [t for t in progress.TARGETS if opted(t, cfg)]
    print("data tables (ext/tools/datatabcheck.py, %s):" % KNOWN)
    if not targets:
        print("  not enabled: no target of progress/targets.py opts in "
              "(DATATAB = True, or a target's datatab=True)")
        return 0
    known = load_known(REPO)
    new, seen, rc = [], set(), 0
    rows = []
    checked = set()
    for t in targets:
        c, err = check_target(t)
        if c is None:
            print("  %s: %s" % (t["label"], err))
            rc = 1
            continue
        checked.add(t["label"])
        n_new = 0
        for key, lines in c.problems.items():
            seen.add((t["label"], key))
            if (t["label"], key) in known:
                continue
            n_new += 1
            new.append((t["label"], key))
            for l in lines:
                print("    " + l)
        print("  %s: %s%s" % (t["label"], c.summary(), ", %d NEW" % n_new if n_new else ""))
        rows += c.hash_rows
    fixed = [k for k in known if k[0] in checked and k not in seen]
    for lab, key in fixed:
        print("no longer differs: %s %s" % (lab, key))
    if hashes:
        p = os.path.join(REPO, progress.OUT, "hashes", HASH_FILE)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", newline="\n") as f:
            f.write(HASH_HEADER)
            for r in rows:
                f.write("\t".join(str(x) for x in r) + "\n")
        print("  wrote %s (%d rows)" % (os.path.relpath(p, REPO), len(rows)))
    if mode == "baseline":
        p = os.path.join(REPO, KNOWN)
        with open(p, "a", encoding="ascii") as f:
            if not os.path.exists(p) or os.path.getsize(p) == 0:
                f.write("## Known differences of our data tables from the retail "
                        "ones: ext/tools/datatabcheck.py.\n## <target><TAB><table, "
                        "imm:<function>+0x<offset> or pair:<function>><TAB><reason>\n")
            if new:
                f.write("\n# %s\n" % reason)
                for lab, key in new:
                    f.write("%s\t%s\t%s\n" % (lab, key, reason))
        print("datatabcheck.py: %d entr(y/ies) recorded in %s" % (len(new), KNOWN))
        return 0
    if mode == "update" and fixed:
        write_known(REPO, set(fixed))
        print("datatabcheck.py: dropped %d entr(y/ies) that no longer differ from %s"
              % (len(fixed), KNOWN))
    if new:
        print("FAIL: %d new data table problem(s); fix them, or list them with their "
              "reason in %s" % (len(new), KNOWN))
        return 1
    if rc:
        print("FAIL: a target could not be checked")
        return 1
    print("PASS: every data table problem is a known one")
    return 0


def run_ci():
    progress, tgt_mod = _project()
    REPO = progress.REPO
    p = os.path.join(REPO, progress.DATA, "hashes", HASH_FILE)
    print("data tables (ext/tools/datatabcheck.py ci):")
    if not os.path.exists(p):
        if not any(opted(t, progress.cfg) for t in progress.TARGETS):
            print("  not enabled")
            return 0
        print("FAIL: no %s: run `make progress-update` with the retail game" % p)
        return 1
    rows = collections.defaultdict(list)
    for line in open(p, encoding="utf-8"):
        if line.startswith("#") or not line.strip():
            continue
        r = line.rstrip("\n").split("\t")
        rows[r[1]].append(r)
    rc = 0
    for t in progress.TARGETS:
        if t["label"] not in rows:
            continue
        ours = tgt_mod.built(t)
        mapf = tgt_mod.ourmap(t) if ours else None
        if not mapf:
            print("  %s: no build of ours with a map" % t["label"])
            rc = 1
            continue
        img = Image(os.path.join(REPO, ours))
        omap = Map(os.path.join(REPO, mapf))
        tmp = tempfile.mkdtemp(prefix="datatab-ci-")
        try:
            objs = load_objs([os.path.join(REPO, o) for o in progress.image_objs(t, ours)],
                             tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        data_layout(objs, omap, SKIP_SEC)
        by_anon = collections.defaultdict(set)
        for n, aa in omap.s2a.items():
            for a, _o in aa:
                by_anon[anon(n)].add(a)
        bad = []
        for r in rows[t["label"]]:
            sym, size, want = r[2], r[3], r[4]
            a1 = omap.addr(sym, r[5], strict=True) if len(r) > 5 else None
            aa = {a1} if a1 is not None else \
                ({a for a, _o in omap.s2a.get(sym, ())} or by_anon.get(anon(sym), set()))
            if len(aa) != 1:
                bad.append("%s: not in our map" % sym)
                continue
            if table_sha(img, omap, next(iter(aa)), int(size)) != want:
                bad.append("%s: an entry names another symbol or value than it did" % sym)
        print("  %s: %d tables checked; %d changed" % (t["label"], len(rows[t["label"]]),
                                                      len(bad)))
        for b in bad[:40]:
            print("    " + b)
        if bad:
            rc = 1
    print("FAIL: a data table differs from what the full check verified" if rc else
          "PASS: every data table the full check verified is unchanged")
    return rc


def selftest(label):
    """Flip one verified entry in a copy of our image: the check must fail."""
    progress, tgt_mod = _project()
    REPO = progress.REPO
    t = tgt_mod.find(label)
    c, err = check_target(t)
    if c is None:
        print("selftest: %s: %s" % (label, err))
        return 1
    J = c.judge
    pick = None
    for tb in c.tables:
        if tb.base is None or tb.name in c.problems:
            continue
        ob = c.ours.read(tb.oa, tb.size)
        code = []
        for off, (typ, _tn) in sorted(tb.relocs.items()):
            if typ != DIR32:
                continue
            ov = struct.unpack_from("<I", ob, off)[0]
            if c.ours.is_code(ov) and J.fpair.get(ov) and \
                    c.ship.dword(tb.base + off) in J.fpair[ov]:
                code.append((off, ov))
        others = {ov for _o, ov in code}
        if len(others) >= 2:
            off, ov = code[0]
            for _o2, ov2 in code[1:]:
                if ov2 != ov and not J.body_same(ov2, c.ship.dword(tb.base + off)):
                    pick = (tb, off, ov, ov2)
                    break
        if pick:
            break
    if not pick:
        print("selftest: %s: no table with two different verified functions to swap"
              % label)
        return 1
    tb, off, ov, ov2 = pick
    tmp = tempfile.mkdtemp(prefix="datatab-selftest-")
    try:
        ours = os.path.join(REPO, tgt_mod.built(t))
        cp = os.path.join(tmp, os.path.basename(ours))
        with open(ours, "rb") as f:
            d = bytearray(f.read())
        sec = c.ours.sec(tb.oa + off)
        fpos = sec[4] + (tb.oa + off - sec[1])
        struct.pack_into("<I", d, fpos, ov2)
        open(cp, "wb").write(bytes(d))
        c2, err = check_target(t, image=cp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    hit = c2 is not None and tb.name in c2.problems
    print("selftest: %s: %s+0x%x set from %s to %s in a copy of our image: %s" % (
        label, tb.name, off, c.oname(ov), c.oname(ov2),
        "found" if hit else "NOT FOUND"))
    if hit:
        for l in c2.problems[tb.name][:6]:
            print("    " + l)
    return 0 if hit else 1


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    opts = dict((a.split("=", 1) + [True])[:2] for a in sys.argv[1:] if a.startswith("--"))
    cmd = args[0] if args else "check"
    if cmd in ("check", "update"):
        return run_targets(cmd, hashes=bool(opts.get("--hashes")))
    if cmd == "baseline":
        if len(args) < 2:
            sys.exit(__doc__)
        return run_targets("baseline", reason=" ".join(args[1:]))
    if cmd == "ci":
        return run_ci()
    if cmd == "selftest" and len(args) == 2:
        return selftest(args[1])
    if cmd == "show" and len(args) == 2:
        _progress, tgt_mod = _project()
        t = tgt_mod.find(args[1])
        c, err = check_target(t, image=opts.get("--image"),
                              pairs_csv=opts.get("--pairs"),
                              verbose_all=bool(opts.get("--all")))
        if c is None:
            print("%s: %s" % (t["label"], err))
            return 1
        for n in c.notes:
            print(n)
        for key, lines in c.problems.items():
            for l in lines:
                print(l)
        print("%s: %s" % (t["label"], c.summary()))
        return 1 if c.problems else 0
    sys.exit(__doc__)


if __name__ == "__main__":
    sys.exit(main())
