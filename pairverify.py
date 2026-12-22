#!/usr/bin/env python3
"""Pairings checked by what they name, and the pieces that check them.

progress.py places a function of ours at a shipped address by its bytes,
with the relocated operands masked. Two functions of ours with the same
masked bytes (the Release of two classes that use two banks; a
CompareStrings that calls _mbscmp and a CompareStringsUpper that calls
_mbsicmp) fit at the same shipped addresses, and name order or proximity
chooses which takes which. When neither one's operands are proven (each
callee is itself one of a look-alike pair, or a C runtime function that
progress.py does not place), progress.py keeps that choice, and a swap is
invisible to the score.

Here each operand is resolved in both linked images and judged:

  agree  a function: the shipped address our callee is paired with, or a
         shipped body that is our callee's body (the same bytes, with only
         pointers and rel32 operands different; a `jmp [IAT]` thunk to the
         same import). A datum: the shipped address of our symbol (from
         the votes of the identical functions) plus the offset. A string:
         the same text. An import slot: the same import.
  hard   a contradiction: our callee is paired elsewhere and the shipped
         body is not its body; the shipped callee is paired with another
         function of ours whose body is not ours; another shipped address
         for our datum; other text; another import.
  weak   our callee is paired with nothing and the shipped body is not its
         body (a C runtime function of another name, or a function we have
         not written the same).
  (unknown: nothing to compare)

find_swaps() takes the groups of functions of ours with the same masked
bytes and the shipped addresses they hold, and finds the assignment with
the fewest hard, then weak, contradictions. A group is reported as a SWAP
only when the new assignment has no contradiction at all and the present
one has at least one. A pair with contradictions and no clean assignment is
CONTRADICTED.

Used by datatabcheck.py (the data-table check), and by progress.py when a
target opts in (its `pair_swaps` key, or PAIR_SWAPS in progress/targets.py).

Also here, because both tools read the same files: Image (a PE image, with
section flags and bss), Map (an MSVC .map, public and static symbols) and
Coff (an object file: sections, symbols and relocations).
"""
import collections
import itertools
import re
import struct

REL32, DIR32, DIR32NB = 0x14, 0x06, 0x07
SCN_CODE, SCN_IDATA, SCN_UDATA = 0x20, 0x40, 0x80
SCN_EXEC = 0x20000000


class Image:
    """A PE image: sections with their flags, read by virtual address (the
    part of a section past its raw data, the bss, reads as zeros)."""

    def __init__(self, path=None, data=None, text_override=None):
        self.path = path
        if data is None:
            with open(path, "rb") as f:
                data = f.read()
        d = self.d = data
        pe = struct.unpack_from("<I", d, 0x3C)[0]
        n = struct.unpack_from("<H", d, pe + 6)[0]
        opt = struct.unpack_from("<H", d, pe + 20)[0]
        self.pe = pe
        self.base = struct.unpack_from("<I", d, pe + 24 + 28)[0]
        self.size = struct.unpack_from("<I", d, pe + 24 + 56)[0]
        self.secs = []
        for i in range(n):
            s = pe + 24 + opt + i * 40
            name = d[s:s + 8].rstrip(b"\0").decode("latin-1")
            vs, va, rs, rp = struct.unpack_from("<IIII", d, s + 8)
            ch = struct.unpack_from("<I", d, s + 36)[0]
            self.secs.append((name, self.base + va, max(vs, rs) if vs == 0 else vs,
                              rs, rp, ch))
        # (va, bytes): the shipped .text as progress.py reads it (the
        # import calls a copy protection rewrote, put back)
        self.text_override = text_override
        self._imports = None

    def sec(self, va):
        for s in self.secs:
            if s[1] <= va < s[1] + s[2]:
                return s
        return None

    def sec_named(self, name):
        for s in self.secs:
            if s[0] == name:
                return s
        return None

    def read(self, va, n):
        """n bytes at va (zeros past a section's raw data), or None when va
        is in no section."""
        if self.text_override:
            tva, tb = self.text_override
            if tva <= va and va + n <= tva + len(tb):
                return bytes(tb[va - tva:va - tva + n])
        s = self.sec(va)
        if s is None:
            return None
        _name, lo, vs, rs, rp, _ch = s
        o = va - lo
        n = min(n, vs - o) if vs > o else 0
        raw = self.d[rp + o:rp + min(o + n, rs)] if o < rs else b""
        return raw + b"\0" * (n - len(raw))

    def dword(self, va):
        b = self.read(va, 4)
        return struct.unpack("<I", b)[0] if b is not None and len(b) == 4 else None

    def in_image(self, va):
        return self.sec(va) is not None

    def is_code(self, va):
        s = self.sec(va)
        return s is not None and bool(s[5] & (SCN_CODE | SCN_EXEC))

    def writable(self, va):
        s = self.sec(va)
        return s is not None and bool(s[5] & 0x80000000)

    def is_data(self, va):
        s = self.sec(va)
        return s is not None and not s[5] & (SCN_CODE | SCN_EXEC)

    def imports(self):
        """{IAT slot VA: "dll!name"}, the DLL's name in lower case."""
        if self._imports is not None:
            return self._imports
        out = {}
        d = self.d
        irva = struct.unpack_from("<I", d, self.pe + 24 + 104)[0] \
            if self.pe + 24 + 108 <= len(d) else 0
        try:
            j = 0
            while irva:
                ent = self.read(self.base + irva + j * 20, 20)
                if not ent or len(ent) < 20:
                    break
                ilt, _ts, _fc, nm, iat = struct.unpack("<IIIII", ent)
                if not nm:
                    break
                dll = (self.cstr(self.base + nm) or "?").lower()
                k = 0
                while True:
                    v = self.dword(self.base + (ilt or iat) + 4 * k)
                    if not v:
                        break
                    if v & 0x80000000:
                        name = "#%d" % (v & 0xFFFF)
                    else:
                        name = self.cstr(self.base + (v & 0x7FFFFFFF) + 2) or "?"
                    out[self.base + iat + 4 * k] = "%s!%s" % (dll, name)
                    k += 1
                j += 1
        except (struct.error, TypeError):
            pass
        self._imports = out
        return out

    def cstr(self, va, maxlen=256):
        """The NUL-terminated text at va, or None (not printable, or no
        terminator within maxlen)."""
        s = self.sec(va)
        if s is None:
            return None
        b = self.read(va, min(maxlen, s[1] + s[2] - va))
        if b is None:
            return None
        e = b.find(b"\0")
        if e < 0:
            return None
        t = b[:e]
        if any(c < 0x20 and c not in (9, 10, 13) for c in t):
            return None
        return t.decode("latin-1")


MAP_LINE = re.compile(
    r"\s*([0-9a-f]{4}):([0-9a-f]{8})\s+(\S+)\s+([0-9a-f]{8})\s+(f\s+)?(i\s+)?(\S+)?\s*$")


class Map:
    """An MSVC linker map: every public and static symbol with its address
    and the object (`x.obj`, `Lib:member.obj`) that defined it."""

    def __init__(self, path=None, text=None):
        self.syms = []                       # (addr, name, obj, is_func)
        self.a2s = collections.defaultdict(list)
        self.s2a = collections.defaultdict(list)    # name -> [(addr, obj)]
        if text is None:
            with open(path, errors="replace") as f:
                text = f.read()
        lines = text.splitlines()
        for line in lines:
            m = MAP_LINE.match(line)
            if not m or m.group(1) == "0000":
                continue
            a = int(m.group(4), 16)
            if a == 0:
                continue
            name, obj = m.group(3), (m.group(7) or "")
            self.syms.append((a, name, obj, bool(m.group(5))))
            if name not in self.a2s[a]:
                self.a2s[a].append(name)
            self.s2a[name].append((a, obj))
        self.starts = sorted(self.a2s)

    def add(self, a, name, obj):
        """A symbol the map does not list (a static datum: the map lists
        only some), placed by the caller. Call resort() after."""
        self.syms.append((a, name, obj, False))
        if name not in self.a2s[a]:
            self.a2s[a].append(name)
        self.s2a[name].append((a, obj))

    def resort(self):
        self.starts = sorted(self.a2s)

    def next_after(self, a):
        import bisect
        i = bisect.bisect_right(self.starts, a)
        return self.starts[i] if i < len(self.starts) else None

    def containing(self, a):
        """The start of the map symbol at or before a, or None."""
        import bisect
        i = bisect.bisect_right(self.starts, a) - 1
        return self.starts[i] if i >= 0 else None

    def addr(self, name, obj=None, strict=False):
        """Our address of `name`; with `obj` (an object key, see obj_key),
        the one that object defines. strict: only that one (a static: the
        same name in another object is another datum)."""
        c = self.s2a.get(name, ())
        if obj is not None:
            k = obj_key(obj)
            same = [a for a, o in c if obj_key(o) == k]
            if same:
                return same[0]
            same = [a for a, o in c if obj_key(o)[1] == k[1]]
            if len(same) == 1:
                return same[0]
            if strict:
                return None
        addrs = {a for a, _o in c}
        return next(iter(addrs)) if len(addrs) == 1 else None

    def name(self, a):
        n = sorted(self.a2s.get(a, ()))
        return n[0] if n else None


def obj_key(mod):
    """(library stem, member) in lower case for a map's object column
    (`Lib:member.obj`), progress.py's module key (`Lib(member.obj)`) or a
    path; the library stem is "" for a plain object."""
    mod = mod.replace("\\", "/")
    m = re.match(r"(.+)\((.+)\)$", mod)
    if m:
        return (m.group(1).rsplit("/", 1)[-1].lower().replace(".lib", ""),
                m.group(2).lower())
    if ":" in mod and not re.match(r"[A-Za-z]:/", mod):
        lib, mem = mod.split(":", 1)
        return (lib.lower().replace(".lib", ""), mem.lower())
    return ("", mod.rsplit("/", 1)[-1].lower())


class Coff:
    """An i386 COFF object: its sections (name, flags, bytes, relocations)
    and symbols."""

    def __init__(self, data, key=("", "")):
        self.key = key
        self.secs = []          # [name, flags, raw bytes, [(off, symidx, type)]]
        self.syms = {}          # index -> (name, value, secnum, type, storage)
        if len(data) < 20:
            return
        machine, nsec, _ts, symoff, nsyms, optsz, _ch = struct.unpack_from(
            "<HHIIIHH", data, 0)
        if machine != 0x14C:
            return
        strtab = data[symoff + nsyms * 18:]

        def symname(raw):
            if raw[:4] == b"\0\0\0\0":
                off = struct.unpack_from("<I", raw, 4)[0]
                return strtab[off:strtab.find(b"\0", off)].decode("latin-1")
            return raw.rstrip(b"\0").decode("latin-1")

        for i in range(nsec):
            s = 20 + optsz + i * 40
            name = symname(data[s:s + 8]) if data[s] != 0x2F else \
                data[s:s + 8].rstrip(b"\0").decode("latin-1")
            _vs, _va, rawsz, rawp, relp, _lnp, nrel, _nln = struct.unpack_from(
                "<IIIIIIHH", data, s + 8)
            flags = struct.unpack_from("<I", data, s + 36)[0]
            raw = data[rawp:rawp + rawsz] if rawp else b"\0" * rawsz
            rels = []
            for r in range(nrel):
                rels.append(struct.unpack_from("<IIH", data, relp + r * 10))
            self.secs.append([name, flags, raw, rels])
        i = 0
        while i < nsyms:
            e = symoff + i * 18
            name = symname(data[e:e + 8])
            value, secnum, typ, storage, naux = struct.unpack_from(
                "<IhHBB", data, e + 8)
            self.syms[i] = (name, value, secnum, typ, storage)
            i += 1 + naux

    def defined(self, secnum):
        """The named symbols defined in section secnum (1-based), sorted by
        value: [(value, name, storage, is_func)]. Section and label
        symbols (`.data`, `$L123`) are left out."""
        out = []
        for name, value, sn, typ, st in self.syms.values():
            if sn != secnum or st not in (2, 3) or name.startswith(".") or \
                    re.match(r"\$L\d+$", name):
                continue
            if st == 3 and value == 0 and name == self.secs[secnum - 1][0]:
                continue
            out.append((value, name, st, typ == 0x20))
        out.sort()
        return out

    def functions(self):
        """{name: (code, mask, [(off, type)])} for the code sections."""
        out = {}
        for si, (sname, flags, raw, rels) in enumerate(self.secs, 1):
            if not flags & SCN_CODE or not raw:
                continue
            fs = [(v, n) for v, n, _st, isf in self.defined(si) if isf]
            for j, (v, n) in enumerate(fs):
                end = fs[j + 1][0] if j + 1 < len(fs) else len(raw)
                code = raw[v:end]
                while code and code[-1] in (0x90, 0xCC):
                    code = code[:-1]
                mask, rl = set(), []
                for off, _idx, typ in rels:
                    if v <= off < v + len(code):
                        mask.update(range(off - v, min(off - v + 4, len(code))))
                        if typ in (REL32, DIR32, DIR32NB):
                            rl.append((off - v, typ))
                out.setdefault(n, (code, mask, sorted(rl)))
        return out


def text(img, va):
    """The string at va when it is plainly one: four or more printable
    ASCII characters after a NUL (or a section start) and up to a NUL. (A
    pointer's three low bytes and its zero high byte read as a string of
    three characters: a table of pointers is not text.)"""
    t = img.cstr(va)
    if t is None or len(t) < 4 or any(not 0x20 <= ord(c) < 0x7F and c not in "\t\r\n"
                                       for c in t):
        return None
    p = img.read(va - 1, 1)
    if p not in (None, b"", b"\0") and img.sec(va - 1) is img.sec(va):
        return None
    return t


def masked(code, mask):
    return bytes(0 if i in mask else b for i, b in enumerate(code))


class Judge:
    """Judges an operand of ours against the shipped operand at the same
    place (see the module's docstring)."""

    def __init__(self, ours, ship, omap, fpair, extent=None):
        """ours, ship: Image. omap: our Map. fpair: {our function address:
        {shipped addresses}}. extent: our data address -> its size, where
        known better than "to the next map symbol"."""
        self.ours, self.ship, self.map = ours, ship, omap
        self.set_pairs(fpair)
        self.extent = extent or {}
        self.base = {}          # our data symbol address -> shipped address
        self.exact = set()      # ... of those, the ones a vote at the start gave
        self.voters = {}        # ... and which of our functions voted for each
        self.exclude = set()    # functions whose votes are no evidence now
        self._body = {}
        self.oimp = ours.imports()
        self.simp = ship.imports()

    def set_pairs(self, fpair):
        self.fpair = {k: set(v) for k, v in fpair.items()}
        self.finv = collections.defaultdict(set)
        for o, ss in self.fpair.items():
            for s in ss:
                self.finv[s].add(o)

    def our_extent(self, a):
        """The size of our datum at a: from its object where the caller
        knows it, else 1 (only its start is it: a static that the map does
        not list can follow it)."""
        return self.extent.get(a, 1)

    def holder(self, ov):
        """(start, offset) of the data symbol of ours that holds ov, or
        None."""
        a = self.map.containing(ov)
        if a is None or ov - a >= self.our_extent(a):
            return None
        return a, ov - a

    def thunk_import(self, img, imp, va):
        b = img.read(va, 6)
        if b and b[:2] == b"\xff\x25":
            return imp.get(struct.unpack_from("<I", b, 2)[0])
        return None

    def body_same(self, ov, sv, depth=2):
        """Our function at ov and the shipped bytes at sv are one body:
        every byte the same but for dwords that are pointers into each
        image or rel32 operands of a call or jmp, where what those name
        does not contradict itself (judged `depth` levels down: a
        CompareStrings that calls _mbscmp is not the body of one that calls
        _mbsicmp); a `jmp [IAT]` thunk to the same import."""
        k = (ov, sv, depth)
        if k in self._body:
            return self._body[k]
        self._body[k] = False            # (a recursion through itself)
        ti = self.thunk_import(self.ours, self.oimp, ov)
        if ti is not None:
            r = ti == self.thunk_import(self.ship, self.simp, sv)
            self._body[k] = r
            return r
        nx = self.map.next_after(ov)
        n = min((nx - ov) if nx else 0x100, 0x1000)
        a = self.ours.read(ov, n) or b""
        a = a.rstrip(b"\x90\xcc")
        if not a:
            return False
        b = self.ship.read(sv, len(a))
        if b is None or len(b) < len(a):
            return False
        i = 0
        ok = True
        while i < len(a):
            if a[i] == b[i]:
                i += 1
                continue
            # a differing byte: inside a dword that is a pointer (or a
            # call/jmp operand) on both sides
            hit = None
            for j in range(max(0, i - 3), i + 1):
                if j + 4 > len(a):
                    continue
                od = struct.unpack_from("<I", a, j)[0]
                sd = struct.unpack_from("<I", b, j)[0]
                if j >= 1 and a[j - 1] in (0xE8, 0xE9) and a[j - 1] == b[j - 1]:
                    hit = ((ov + j + 4 + od) & 0xFFFFFFFF, (sv + j + 4 + sd) & 0xFFFFFFFF)
                elif self.ours.in_image(od) and self.ship.in_image(sd):
                    hit = (od, sd)
                if hit:
                    i = j + 4
                    break
            if not hit or (depth > 0 and
                           self.operand(hit[0], hit[1], depth - 1) in ("hard", "weak")):
                ok = False
                break
        self._body[k] = ok
        return ok

    def code(self, ov, sv, depth=2):
        want = self.fpair.get(ov)
        if want and sv in want:
            return "agree"
        if want and any(0 < sv - w < 16 for w in want):
            return None          # an icl register entry inside the function
        if want:
            return "agree" if self.body_same(ov, sv, depth) else "hard"
        if self.finv.get(sv):
            return "agree" if self.body_same(ov, sv, depth) else "hard"
        return "agree" if self.body_same(ov, sv, depth) else "weak"

    def data(self, ov, sv):
        if ov in self.oimp:
            si = self.simp.get(sv)
            return "agree" if si is not None and si.lower() == self.oimp[ov].lower() \
                else "hard"
        ot, st = text(self.ours, ov), text(self.ship, sv)
        if ot is not None and ot == st:
            return "agree"          # a literal, pooled or not
        h = self.holder(ov)
        if h is not None and h[0] in self.base and \
                not self.voters.get(h[0], set()) <= self.exclude:
            if (self.base[h[0]] + h[1]) & 0xFFFFFFFF == sv:
                return "agree"
            # a read-only constant the shipped link has twice (not pooled):
            # the same bytes are the same datum
            n = self.extent.get(h[0])
            if n and not self.ours.writable(ov) and not self.ship.writable(sv):
                a = self.ours.read(h[0], n)
                b = self.ship.read((sv - h[1]) & 0xFFFFFFFF, n)
                if a is not None and a == b:
                    return "agree"
            return "hard"
        if ot is not None and st is not None:
            return "hard"
        return None

    def operand(self, ov, sv, depth=2):
        """Judge our pointer ov against the shipped pointer sv: "agree",
        "hard", "weak", or None (nothing to compare)."""
        if ov is None or sv is None:
            return None
        if self.ours.is_code(ov):
            if not self.ship.is_code(sv):
                return "hard" if self.ship.in_image(sv) else None
            return self.code(ov, sv, depth)
        if self.ours.in_image(ov):
            if not self.ship.in_image(sv):
                return None
            if self.ship.is_code(sv):
                return "hard"
            return self.data(ov, sv)
        return None

    def at(self, oa, sa, relocs):
        """The operands of one function: ours at oa, the shipped one at
        sa, relocations [(offset, type)]. -> [(offset, verdict, ov, sv)]."""
        out = []
        seen = {}
        for off, typ in relocs:
            o, s = self.ours.dword(oa + off), self.ship.dword(sa + off)
            if o is None or s is None:
                continue
            if typ == REL32:
                o = (oa + off + 4 + o) & 0xFFFFFFFF
                s = (sa + off + 4 + s) & 0xFFFFFFFF
            elif typ == DIR32NB:
                o = (o + self.ours.base) & 0xFFFFFFFF
                s = (s + self.ship.base) & 0xFFFFFFFF
            v = self.operand(o, s)
            # one address of ours is one shipped address within a function
            # (two globals where we have one, or the reverse, is a
            # difference whatever the votes say)
            if self.ours.is_data(o) and o not in self.oimp:
                if seen.setdefault(o, s) != s:
                    v = "hard"
            out.append((off, v, o, s))
        return out

    def cost(self, oa, sa, relocs, exclude=()):
        """(hard, weak, agree) of the function of ours at oa placed at sa.
        A datum only the functions `exclude` voted for (the members of the
        group being judged) is no evidence."""
        self.exclude = set(exclude)
        try:
            c = collections.Counter(v for _o, v, _a, _b in self.at(oa, sa, relocs))
        finally:
            self.exclude = set()
        return c["hard"], c["weak"], c["agree"]

    def vote(self, pairs):
        """Shipped addresses of our data symbols from the DIR32 operands of
        functions paired [(oa, sa, relocs)]: a vote of an operand at a
        symbol's start wins over votes at offsets."""
        exact = collections.defaultdict(collections.Counter)
        any_ = collections.defaultdict(collections.Counter)
        self.voters = collections.defaultdict(set)
        for oa, sa, relocs in pairs:
            for off, typ in relocs:
                if typ != DIR32:
                    continue
                o, s = self.ours.dword(oa + off), self.ship.dword(sa + off)
                if o is None or s is None or o in self.oimp or \
                        not self.ours.is_data(o) or not self.ship.is_data(s):
                    continue
                h = self.holder(o)
                if h is None:
                    continue
                any_[h[0]][(s - h[1]) & 0xFFFFFFFF] += 1
                self.voters[h[0]].add(oa)
                if h[1] == 0:
                    exact[h[0]][s] += 1
        out, conflicts = {}, {}
        self.exact = set()
        for a, c in any_.items():
            use = exact.get(a) or c
            top = use.most_common(2)
            if len(top) > 1 and top[1][1] == top[0][1]:
                conflicts[a] = dict(use)
                continue
            if len(use) > 1:
                conflicts[a] = dict(use)
            out[a] = top[0][0]
            if a in exact:
                self.exact.add(a)
        return out, conflicts


def find_swaps(groups, cost, refs=None, limit=6):
    """groups: [[(name, our address, shipped address, relocations)]], each
    a set of functions of ours with the same masked bytes, paired with
    distinct shipped addresses. cost(oa, sa, relocs, group's our
    addresses) -> (hard, weak, agree). refs: {our address: Counter(the
    shipped address the shipped code names where our checked code names
    ours)}: the callers' evidence. A caller that names another of the
    group's addresses than the member's is a hard contradiction, one that
    names the member's agrees.

    Returns (swaps, contradicted): swaps [(group, {name: new shipped
    address})], each a reassignment within the group's addresses with no
    contradiction where the present one has some; contradicted [(name,
    shipped address, (hard, weak, agree))] for members with a hard
    contradiction that no clean reassignment moves. (A group of one is
    checked the same way: it can only be contradicted.)"""
    refs = refs or {}
    swaps, contra = [], []
    for g in groups:
        addrs = [m[2] for m in g]
        if len(set(addrs)) != len(addrs):
            continue
        aset = set(addrs)
        oas = {m[1] for m in g}
        byname = {m[0]: m for m in g}

        class Lazy(dict):
            def __missing__(self, key):
                m, a = byname[key[0]], key[1]
                h, w, ag = cost(m[1], a, m[3], oas)
                for t, n in refs.get(m[1], {}).items():
                    if t == a:
                        ag += n
                    elif t in aset:
                        h += n
                self[key] = (h, w, ag)
                return self[key]
        cmat = Lazy()
        now = [cmat[(m[0], m[2])] for m in g]
        now_bad = sum(c[0] for c in now), sum(c[1] for c in now)
        if now_bad == (0, 0):
            continue
        # every assignment of a small group; in a large one (the trivial
        # constructors of many classes), of the members that are not clean
        # among their own addresses (a cycle of three is not two swaps)
        sub = g if len(g) <= limit else \
            [m for m, c in zip(g, now) if c[:2] != (0, 0)]
        best = None
        if 1 < len(sub) <= limit:
            saddrs = [m[2] for m in sub]
            for perm in itertools.permutations(saddrs):
                cs = [cmat[(m[0], a)] for m, a in zip(sub, perm)]
                k = (sum(c[0] for c in cs), sum(c[1] for c in cs),
                     -sum(c[2] for c in cs))
                if best is None or k < best[0]:
                    best = (k, perm)
        if best is not None and best[0][:2] == (0, 0) and \
                list(best[1]) != [m[2] for m in sub]:
            swaps.append((g, {m[0]: a for m, a in zip(sub, best[1]) if a != m[2]}))
            continue
        if len(sub) <= limit:
            best = 0             # (searched: no pairwise pass)
        else:
            best = None
        if best is None:
            # a large group (the trivial constructors of many classes):
            # exchange two members where both are then clean and one was
            # not
            cur = {m[0]: m[2] for m in g}
            moved = {}
            changed = True
            while changed:
                changed = False
                for i, mi in enumerate(g):
                    if cmat[(mi[0], cur[mi[0]])][:2] == (0, 0):
                        continue        # (only a member that is not clean moves)
                    for mj in g:
                        if mj is mi:
                            continue
                        ai, aj = cur[mi[0]], cur[mj[0]]
                        before = cmat[(mi[0], ai)][:2], cmat[(mj[0], aj)][:2]
                        after = cmat[(mi[0], aj)][:2], cmat[(mj[0], ai)][:2]
                        if after == ((0, 0), (0, 0)) and before != after:
                            cur[mi[0]], cur[mj[0]] = aj, ai
                            moved[mi[0]], moved[mj[0]] = aj, ai
                            changed = True
            moved = {n: a for n, a in moved.items()
                     if a != next(m[2] for m in g if m[0] == n)}
            if moved:
                swaps.append((g, moved))
            now = [cmat[(m[0], cur[m[0]])] for m in g]
        for m, c in zip(g, now):
            if c[0] and m[0] not in (swaps[-1][1] if swaps and swaps[-1][0] is g else {}):
                contra.append((m[0], m[2], c))
    return swaps, contra


def data_layout(objs, omap, skip_sec=None):
    """Our data symbols' sizes, from our objects: {our address: size}. A
    datum runs to the next symbol of its section in its object (or the
    section's end); an uninitialised global (COMMON) is its value. The
    statics the map does not list (it lists only some) are added to omap,
    placed by a symbol of the same section of the same object that it
    does list. objs: {obj key: Coff}."""
    extent, added = {}, 0
    for k, c in objs.items():
        mod = "%s:%s" % k if k[0] else k[1]
        for si, (sname, flags, raw, _rels) in enumerate(c.secs, 1):
            if flags & SCN_CODE or (skip_sec and skip_sec.match(sname)):
                continue
            delta, missing = None, []
            for v, name, st, _isf in c.defined(si):
                oa = omap.addr(name, mod, strict=st == 3)
                if oa is None:
                    missing.append((v, name))
                elif delta is None:
                    delta = oa - v
            if delta is not None:
                for v, name in missing:
                    omap.add(delta + v, name, mod)
                    added += 1
    if added:
        omap.resort()
    for k, c in objs.items():
        mod = "%s:%s" % k if k[0] else k[1]
        for name, value, sn, _typ, st in c.syms.values():
            if st == 2 and sn == 0 and value:
                oa = omap.addr(name, mod)
                if oa is not None:
                    extent.setdefault(oa, value)
        for si, (sname, flags, raw, _rels) in enumerate(c.secs, 1):
            if flags & SCN_CODE or (skip_sec and skip_sec.match(sname)):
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
                oa = omap.addr(name, mod, strict=st == 3)
                if oa is not None and end > v:
                    extent[oa] = end - v
    return extent


def shape_groups(ident):
    """ident: [[name, key, our address, shipped address, relocations,
    masked bytes]] (the identical pairs). -> the groups find_swaps takes:
    the pairs with one masked shape. One name in two objects is one COMDAT,
    and two names at one address of ours are one body our link folded:
    neither says which shipped copy is which, so they are left out."""
    shapes = collections.defaultdict(list)
    for m in ident:
        if m[4]:
            shapes[m[5]].append(m)
    groups = []
    for ms in shapes.values():
        names = collections.Counter(m[0] for m in ms)
        at = collections.Counter(m[2] for m in ms)
        ms = [m for m in ms if names[m[0]] == 1 and at[m[2]] == 1]
        if ms:
            groups.append([(m[0], m[2], m[3], m[4]) for m in ms])
    return groups


def caller_refs(J, ident, groups):
    """{our address of a member of a group of two or more: Counter(shipped
    address)}: what the shipped code names where our other identical
    functions name the member."""
    want = {m[1] for g in groups if len(g) > 1 for m in g}
    out = collections.defaultdict(collections.Counter)
    if not want:
        return out
    for m in ident:
        for off, typ in m[4]:
            o, s = J.ours.dword(m[2] + off), J.ship.dword(m[3] + off)
            if o is None or s is None:
                continue
            if typ == REL32:
                o = (m[2] + off + 4 + o) & 0xFFFFFFFF
                s = (m[3] + off + 4 + s) & 0xFFFFFFFF
            if o in want and o != m[2]:
                out[o][s] += 1
    return out


def check_pairs(J, ident, fpair, rounds=8):
    """Check the identical pairs `ident` (see shape_groups) by what they
    name, and correct the swaps: each round votes the data, finds the
    swaps, and applies them (to ident, fpair and J), until none is left.
    -> (moved [(name, our address, old shipped, new shipped)],
    contradicted [(name, shipped address, (hard, weak, agree))]). J.base
    holds the votes of the corrected pairs, the contradicted left out."""
    first = {}
    contra = []
    for _round in range(rounds):
        J.base, _c = J.vote([(m[2], m[3], m[4]) for m in ident])
        groups = shape_groups(ident)
        # the votes of any look-alike are no evidence for a look-alike: a
        # class's constructor and destructor can be placed the wrong way
        # round together, and vote for each other's vtable
        alike = {m[1] for g in groups if len(g) > 1 for m in g}
        swaps, contra = find_swaps(
            groups, lambda oa, sa, rl, oas: J.cost(oa, sa, rl, set(oas) | alike),
            caller_refs(J, ident, groups))
        if not swaps:
            break
        for g, new in swaps:
            inside = {(x[0], x[1]) for x in g}
            for m in ident:
                if m[0] in new and (m[0], m[2]) in inside:
                    first.setdefault((m[0], m[2]), m[3])
                    fpair[m[2]].discard(m[3])
                    fpair[m[2]].add(new[m[0]])
                    m[3] = new[m[0]]
        J.set_pairs(fpair)
    moved = []
    for (name, oa), old in sorted(first.items(), key=lambda kv: kv[1]):
        new = next(m[3] for m in ident if m[0] == name and m[2] == oa)
        if new != old:
            moved.append((name, oa, old, new))
    bad = {(n, a) for n, a, _c in contra}
    J.base, J.conflicts = J.vote([(m[2], m[3], m[4]) for m in ident
                                  if (m[0], m[3]) not in bad])
    return moved, contra


def load_objs(paths, tmp):
    """{obj key: Coff} for objects and the members of libraries (unpacked
    under tmp)."""
    import os
    from libextract import extract
    out = {}
    for p in paths:
        if p.lower().endswith(".lib"):
            stem = os.path.splitext(os.path.basename(p))[0].lower()
            d = os.path.join(tmp, stem)
            os.makedirs(d, exist_ok=True)
            try:
                extract(p, d)
            except Exception:                                  # noqa: BLE001
                continue
            for m in sorted(os.listdir(d)):
                if m.lower().endswith(".obj"):
                    with open(os.path.join(d, m), "rb") as f:
                        out[(stem, m.lower())] = Coff(f.read(), (stem, m.lower()))
        else:
            k = obj_key(p)
            with open(p, "rb") as f:
                out[k] = Coff(f.read(), k)
    return out
