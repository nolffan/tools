#!/usr/bin/env python3
"""structscan.py -- find globals of our source that the retail code uses as
one object.

VC6 treats the members of one structure as one object: a store through a
pointer into it can change the other members, so they are loaded again; a
global of its own is not. When our source has separate globals where the
retail game had one structure, functions that use them can be near and
not identical, and the cause is not in those functions. This script finds
such places in the retail image from three signs:

  CLEAR  memset (a call, or an inline `rep stos`) of a constant range that
         holds the starts of more than one of our globals;
  COPY   memcpy / memmove (a call, or `rep movs`) of such a range;
  END    a loop pointer that starts at one global and is compared with an
         address inside another global (not at its start: the end of an
         array at the start of the next global is normal).

Our globals come from the source: a data declaration or a #define with a
`// 0xADDR` comment (the retail address). A #define of a member of a
structure (`#define g_Pal (g_Img.pal)`) belongs to that structure.

usage: structscan.py --image=<retail.exe> --src=<dir> [--src=<dir> ...]
           [--pairs=<pairs.csv> --label=<target>] [--memset=0x.. --memcpy=0x..,0x..]
           [--end]
END is reported only with --end: most such places are the normal end of
a loop over the field of an array of structures. Each place lists the
functions that use its range, the near ones first.
The memset and memcpy addresses are found by their first instructions
when not given.
"""
import bisect
import csv
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def opts():
    o = {"--src": []}
    for a in sys.argv[1:]:
        k, _, v = a.partition("=")
        if k == "--src":
            o[k].append(v)
        else:
            o[k] = v
    if "--image" not in o or not o["--src"]:
        sys.exit(__doc__)
    return o


def disasm(image):
    r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "exedump.py"), image],
                       capture_output=True, text=True)
    out = []
    for line in r.stdout.splitlines():
        p = line.split("\t")
        if len(p) < 3 or not p[0].strip().endswith(":"):
            continue
        a = int(p[0].strip()[:-1], 16)
        ins = p[2].split(";")[0].strip()
        mn, _, op = ins.partition(" ")
        out.append((a, mn, op.strip()))
    return out


ADDR = re.compile(r"^\s*(?://|/\*)\s*(0x[0-9a-f]{6,7})\b")
TYPEWORDS = {"char", "int", "short", "long", "void", "float", "double", "unsigned",
             "signed", "const", "volatile", "struct", "extern", "static", "DWORD", "WORD", "BYTE"}


def globals_of(dirs):
    """{retail address: set of roots}; a root is a global, or the structure
    whose member a #define names."""
    at = {}
    for d in dirs:
        for root, _dirs, files in os.walk(d):
            for f in files:
                if not f.endswith((".c", ".cpp", ".h")):
                    continue
                depth = 0
                for line in open(os.path.join(root, f), errors="replace"):
                    raw = re.sub(r"//.*|/\*.*?\*/|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'", "", line)
                    outer = depth
                    if re.match(r'\s*(extern\s*"C(\+\+)?"|namespace\b)', raw) and "{" in raw:
                        raw = raw.replace("{", "", 1)    # a linkage block is file scope
                    depth += raw.count("{") - raw.count("}")
                    if outer > 0 and not line.lstrip().startswith("#define"):
                        continue                  # a member, a local or a statement
                    i = min([k for k in (line.find("//"), line.find("/*")) if k >= 0], default=-1)
                    if i < 0:
                        continue
                    m = ADDR.match(line[i:])
                    if not m:
                        continue
                    addr = int(m.group(1), 16)
                    code = line[:i].strip()
                    if code.startswith("#define"):
                        parts = code.split(None, 2)
                        if len(parts) < 3:
                            continue
                        body = parts[2]
                        r = re.search(r"&\s*\(?\s*([A-Za-z_]\w*)", body) or \
                            re.search(r"\(\s*([A-Za-z_]\w*)\s*(?:\.|->|\[)", body)
                        name = r.group(1) if r and r.group(1) not in TYPEWORDS else parts[1]
                        at.setdefault(addr, set()).add(name)
                        continue
                    if not code.endswith(";") or "(" in code.split("=")[0]:
                        continue                  # not a data declaration
                    code = code[:-1].split("=")[0]
                    code = re.sub(r"\[[^\]]*\]", "", code).strip()
                    first = code.split(",")[0]
                    ids = re.findall(r"[A-Za-z_]\w*", first)
                    if len(ids) < 2 or ids[-1] in TYPEWORDS:
                        continue
                    at.setdefault(addr, set()).add(ids[-1])
    return at


def find_fn(ins, prologue):
    """The first address whose instructions start with the mnemonics and
    operands of prologue."""
    n = len(prologue)
    for i in range(len(ins) - n):
        if all(ins[i + k][1] == prologue[k][0] and ins[i + k][2] == prologue[k][1] for k in range(n)):
            return ins[i][0]
    return None


REG = r"%(e[abcd]x|e[sd]i|ebp)"


def imm(op):
    m = re.fullmatch(r"\$(-?0x[0-9a-f]+|-?\d+)", op)
    return int(m.group(1), 0) & 0xffffffff if m else None


def consts(window):
    """Run the window forward; the constant registers and the pushes after
    the last call."""
    r, pushes = {}, []
    for _a, mn, op in window:
        ops = [x.strip() for x in re.split(r",(?![^(]*\))", op)] if op else []
        if mn.startswith("call"):
            pushes, r = [], {k: v for k, v in r.items() if k in ("ebx", "esi", "edi", "ebp")}
            continue
        if mn == "push" and ops:
            v = imm(ops[0])
            m = re.fullmatch(REG, ops[0])
            pushes.append(v if v is not None else r.get(m.group(1)) if m else None)
            continue
        if len(ops) != 2:
            continue
        src, dst = ops
        m = re.fullmatch(REG, dst)
        if not m:
            continue
        d = m.group(1)
        if mn == "mov":
            v = imm(src)
            ms = re.fullmatch(REG, src)
            r[d] = v if v is not None else r.get(ms.group(1)) if ms else None
        elif mn == "xor" and src == dst:
            r[d] = 0
        elif mn == "lea":
            ml = re.fullmatch(r"(-?0x[0-9a-f]+|-?\d+)?\(" + REG + r"\)", src)
            ma = re.fullmatch(r"(0x[0-9a-f]+)", src)
            if ml and r.get(ml.group(2)) is not None:
                r[d] = (r[ml.group(2)] + int(ml.group(1) or "0", 0)) & 0xffffffff
            elif ma:
                r[d] = int(ma.group(1), 16)
            else:
                r[d] = None
        elif mn in ("add", "sub", "shl", "shr", "sar", "and", "or", "inc", "dec", "imul", "movzbl",
                    "movzwl", "movsbl", "movswl", "pop", "sbb", "neg"):
            r[d] = None
    return r, pushes


def main():
    o = opts()
    ins = disasm(o["--image"])
    addrs = [a for a, _m, _o in ins]
    memset = int(o["--memset"], 0) if "--memset" in o else find_fn(
        ins, [("mov", "0xc(%esp),%edx"), ("mov", "0x4(%esp),%ecx"), ("test", "%edx,%edx")])
    memcpy = {int(x, 0) for x in o["--memcpy"].split(",")} if "--memcpy" in o else set()
    at = globals_of(o["--src"])
    starts = sorted(at)
    lo_data = min(starts) if starts else 0

    fnames = {}
    if "--pairs" in o:
        for row in csv.reader(open(o["--pairs"])):
            if row and row[0] == o.get("--label", row[0]) and row[1].startswith("0x"):
                fnames[int(row[1], 16)] = (row[3].split(":", 1)[-1], row[2])
    fstarts = sorted(fnames)

    def fn_of(a):
        i = bisect.bisect_right(fstarts, a) - 1
        return (f"0x{fstarts[i]:x} {fnames[fstarts[i]][0]} ({fnames[fstarts[i]][1]})"
                if i >= 0 else f"0x{a:x}")

    def roots_in(lo, hi):
        """The roots whose starts are in [lo, hi), in address order."""
        i = bisect.bisect_left(starts, lo)
        out = []
        while i < len(starts) and starts[i] < hi:
            out.append((starts[i], sorted(at[starts[i]])))
            i += 1
        return out

    def root_at(a):
        i = bisect.bisect_right(starts, a) - 1
        return (starts[i], sorted(at[starts[i]])) if i >= 0 else None

    def several(rs):
        names = set()
        for _a, ns in rs:
            names.add(ns[0])
        return len(names) > 1

    seen, rows = set(), []

    def report(kind, a, lo, hi, rs, why):
        key = (kind, lo, hi)
        if key in seen:
            return
        seen.add(key)
        rows.append((kind, a, lo, hi, rs, why))

    for i, (a, mn, op) in enumerate(ins):
        w = ins[max(0, i - 16):i]
        if mn == "call" and op.startswith("0x"):
            t = int(op, 16)
            if t != memset and t not in memcpy:
                continue
            _r, p = consts(w)
            if len(p) < 3:
                continue
            dst, mid, n = p[-1], p[-2], p[-3]
            if dst is None or n is None or dst < lo_data or not 0 < n < 0x1000000:
                continue
            rs = roots_in(dst, dst + n)
            if t == memset and several(rs):
                report("CLEAR", a, dst, dst + n, rs, "memset")
            if t in memcpy:
                if several(rs):
                    report("COPY", a, dst, dst + n, rs, "memcpy to")
                if mid is not None and mid >= lo_data:
                    rs2 = roots_in(mid, mid + n)
                    if several(rs2):
                        report("COPY", a, mid, mid + n, rs2, "memcpy from")
        elif mn in ("rep", "repz") and op.startswith(("stos", "movs")):
            r, _p = consts(w)
            unit = 4 if "%eax" in op or op.endswith("l") else 2 if "%ax" in op else 1
            n = r.get("ecx")
            if n is None:
                continue
            n *= unit
            for reg, why in (("edi", "rep " + op.split()[0] + " to"),
                             ("esi", "rep movs from")):
                v = r.get(reg)
                if v is None or v < lo_data or (reg == "esi" and not op.startswith("movs")):
                    continue
                rs = roots_in(v, v + n)
                if several(rs):
                    report("CLEAR" if op.startswith("stos") else "COPY", a, v, v + n, rs, why)
        elif mn == "cmp" and "--end" in o:
            ops = [x.strip() for x in op.split(",")]
            if len(ops) != 2:
                continue
            e = imm(ops[0])
            m = re.fullmatch(REG, ops[1])
            if e is None or not m or e < lo_data or e > starts[-1] + 0x100000:
                continue
            reg = m.group(1)
            # the loop pointer's start: a constant in the same register
            # before, in the same function
            fs = fstarts[bisect.bisect_right(fstarts, a) - 1] if fstarts else 0
            back = ins[max(0, i - 60):i]
            base = None
            for b_a, b_mn, b_op in reversed(back):
                if b_a < fs:
                    break
                bo = [x.strip() for x in b_op.split(",")]
                if b_mn in ("mov", "lea") and len(bo) == 2 and bo[1] == "%" + reg:
                    v = imm(bo[0]) if b_mn == "mov" else (int(bo[0], 16) if re.fullmatch(r"0x[0-9a-f]+", bo[0]) else None)
                    if v is not None and lo_data <= v < e and e - v <= 0x100000:
                        base = v
                    break
            if base is None or e in at:
                continue
            g0, g1 = root_at(base), root_at(e)
            if not g0 or not g1 or g0[1][0] == g1[1][0] or g1[0] <= base:
                continue
            report("END", a, base, e, roots_in(base, e + 1), f"loop end in {g1[1][0]}+0x{e - g1[0]:x}")

    # the functions that use each range, and which of them are near
    refs = []
    for a, mn, op in ins:
        for v in re.findall(r"0x[0-9a-f]{6,7}\b", op):
            v = int(v, 16)
            if v >= lo_data:
                refs.append((v, a))
    refs.sort()
    rv = [v for v, _a in refs]

    def users(lo, hi):
        fs = set()
        for k in range(bisect.bisect_left(rv, lo), bisect.bisect_left(rv, hi)):
            j = bisect.bisect_right(fstarts, refs[k][1]) - 1
            if j >= 0:
                fs.add(fstarts[j])
        return sorted(fs)

    out = []
    for kind, a, lo, hi, rs, why in rows:
        us = users(lo, hi)
        near = [f for f in us if fnames[f][1] == "near"]
        out.append((len(near), kind, a, lo, hi, rs, why, us, near))
    for nn, kind, a, lo, hi, rs, why, us, near in sorted(out, key=lambda r: (-r[0], r[3])):
        print(f"{kind:5} 0x{lo:x}..0x{hi:x} ({hi - lo:#x} bytes, {why}) at 0x{a:x} in {fn_of(a)}")
        names = []
        for s, ns in rs:
            for n in ns:
                if n not in names:
                    names.append(n)
        print(f"        our globals: {', '.join(names)}")
        print(f"        used by {len(us)} function(s), {nn} near: "
              + ", ".join(fnames[f][0] for f in near[:12]) + (" ..." if nn > 12 else ""))
    print(f"structscan: {len(rows)} place(s); memset 0x{memset or 0:x}, "
          f"{len(at)} addresses of our globals", file=sys.stderr)


if __name__ == "__main__":
    main()
