#!/usr/bin/env python3
"""Check the operands of NEAR functions: what registers cannot explain.

exematch and fndiff compare a near function with its shipped twin, but both
mask (or blank) what a relocation covers, and fndiff's block diff blanks
displacements and immediates too. A near function can therefore read the
wrong field, push the wrong constant or call the wrong function and still
look "close": register choice and instruction order are the noise every near
function has, and the real source errors hide in that noise. (dfbhd: a
token parser read every token one place too far, t+8 for t+4; a material
loader called Ghw_NewMaterial where retail calls Ghw_CreateMaterial; both
were found only when an agent happened to make the function identical.)

This aligns the two instruction streams by SHAPE -- the mnemonic and the
operand form, with the general registers and the numbers blanked -- and,
inside the runs that align, compares exactly what register allocation does
not change:

  FIELD   a displacement off a register that is not %ebp/%esp (a field of a
          structure, an element of a table): `mov 0x8(%esi)` against
          `mov 0x4(%esi)`.
  IMM     an immediate that is not an address: `push $0x2` against `$0x0`.
          Not the frame size, the stack pops after calls, the states of
          the C++ unwinding (-4(%ebp)) or the size given to __chkstk: they
          follow the layout, and the agents see them anyway.
  CALL    a direct call (or a jump out of the function): our callee is paired
          with another shipped address, or the shipped callee is paired with
          another symbol of ours.
  TWIN    as CALL, but our callee and the shipped one have the same code
          but for addresses (one body, several globals): the pairing may be
          crosswise, so the call is not proven wrong.
  IMPORT  a call or read through the import table: another imported name.
  DATA    an absolute address: our global is paired (by the votes of
          datarefs.csv) with another shipped address.
  STRING  an address of a string literal: another text.
  CONST   a floating-point constant read from memory: another value.
  SLOT    two %ebp slots that are crossed: in the aligned runs, retail
          slot A pairs with our slot a and B with b, but at two nearby
          instructions A pairs with b and B with a. The two values are
          exchanged there (arguments in the wrong order: dfbhd
          MatrixToPlace passed &sin, &cos for &cos, &sin), not only placed
          in other slots, which renames every use.

Stack slots (%ebp/%esp displacements) are not compared one by one: their
order is the register lottery of the frame (but see SLOT). A loop whose pointer VC6 biases (the base of
an induction pointer) shifts every field displacement of the loop by one
constant: when three or more FIELD findings of a function share a delta,
they are reported as BIAS, a weaker class.

Only runs of at least --min-run (default 2) aligned instructions are
compared, so a lone instruction that happens to share a shape with one of a
different statement does not count.

Usage:
  nearcheck.py --label=dfbhd.exe --retail=out/reference/dfbhd.exe \\
      --ours=<our link>.exe --map=<our link>.map \\
      [--pairs=out/progress/pairs.csv] [--functions=out/progress/functions.csv] \\
      [--datarefs=out/progress/datarefs.csv] [--csv=out/progress/nearcheck.csv] \\
      [--min-run=2] [--only=0xADDR[,0xADDR]] [--all] [--verbose]

--all also checks the IDENTICAL functions. Their bytes agree but for the
relocations, and a relocation can still name another element of a table
or another field of a global (dfbhd: g_HitBox[1] for g_HitBox[2], in a
function that scores as identical): DATA finds these. In an identical
function the instructions are in the same order, so a DATA finding there
is not an order of statements: it is not dropped when both sides name the
two addresses elsewhere.

Prints a summary and the functions with findings, most first. Exit status
is 0: the findings are a worklist, not a gate.
"""
import bisect
import collections
import csv
import difflib
import os
import re
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from exedump import Pe  # noqa: E402

FPU_SIZE = {"s": 4, "l": 8, "t": 10}


def opts():
    o = {"--pairs": "out/progress/pairs.csv",
         "--functions": "out/progress/functions.csv",
         "--datarefs": "out/progress/datarefs.csv",
         "--csv": "out/progress/nearcheck.csv",
         "--min-run": "2"}
    for a in sys.argv[1:]:
        k, _, v = a.partition("=")
        o[k] = v if _ else True
    for k in ("--label", "--retail", "--ours", "--map"):
        if k not in o:
            sys.exit(__doc__)
    return o


def disasm(pe):
    """[(addr, mnemonic, operands)] of .text, one objdump run."""
    va, vs, rp = pe.secs[".text"]
    blob = pe.d[rp: rp + min(vs, pe.rawsz.get(".text", vs))]
    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as f:
        f.write(blob)
        tmp = f.name
    try:
        out = subprocess.run(["objdump", "-D", "-b", "binary", "-m", "i386",
                              "--no-show-raw-insn", f"--adjust-vma=0x{va:x}", tmp],
                             capture_output=True, text=True).stdout
    finally:
        os.unlink(tmp)
    ins = []
    for line in out.splitlines():
        m = re.match(r"^\s*([0-9a-f]+):\t(\S+)\s*(.*)$", line)
        if m:
            ins.append((int(m.group(1), 16), m.group(2), m.group(3).split("#")[0].strip()))
    return ins


def read_map(path):
    """(funcs, datas): sorted [(addr, 'obj:symbol')] of code and of data."""
    funcs, datas = [], []
    for line in open(path, encoding="latin-1"):
        m = re.match(r"^\s*(\w{4}):(\w{8})\s+(\S+)\s+([0-9a-f]{8})\s+(f\s+)?(i\s+)?(\S+)\s*$", line)
        if not m:
            continue
        seg, name, addr, isf, obj = m.group(1), m.group(3), int(m.group(4), 16), m.group(5), m.group(7)
        obj = obj.split(":")[-1]
        (funcs if isf or seg == "0001" else datas).append((addr, f"{obj}:{name}"))
    funcs.sort()
    datas.sort()
    return funcs, datas


def split_ops(op):
    """The operands, split at the commas outside parentheses."""
    out, depth, cur = [], 0, ""
    for ch in op:
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
            continue
        depth += ch == "("
        depth -= ch == ")"
        cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def numbers(op):
    """The numbers of an instruction's operands, each with its kind of place:
    imm ($k), stack (k(%ebp), k(%esp)), disp (k(%reg...)), index (k(,%reg,s):
    a table at an absolute address) or abs (a plain address)."""
    out = []
    for x in split_ops(op):
        x = x.lstrip("*")
        if x.startswith("$"):
            v = x[1:]
            out.append(("imm", (int(v, 16) if "0x" in v else int(v)) & 0xffffffff))
            continue
        m = re.match(r"^(?:%[a-z]s:)?(-?0x[0-9a-f]+|-?\d+)?(?:\(([^)]*)\))?$", x)
        if not m or (m.group(1) is None):
            continue                              # a register, or (%reg)
        v = m.group(1)
        v = (int(v, 16) if "0x" in v else int(v)) & 0xffffffff
        if m.group(2) is None:
            out.append(("abs", v))
        else:
            base = m.group(2).split(",")[0].strip()
            out.append(("stack" if base in ("%ebp", "%esp") else
                        "index" if not base else "disp", v))
    return out


def vshape(mn, op, in_s):
    """The shape with the values kept that do not depend on the layout:
    field displacements and immediates that are not addresses. Registers,
    stack slots and addresses are blanked."""
    out = []
    for x in split_ops(op):
        y = re.sub(r"%e?(ax|bx|cx|dx|si|di)\b", "%r", x)
        y = re.sub(r"%[abcd][lh]\b", "%r8", y)
        nums = numbers(x)
        if nums:
            kind, v = nums[0]
            keep = kind == "disp" or (kind == "imm" and not in_s(v))
            if not keep or mn.startswith(("j", "call", "loop")):
                y = re.sub(r"\$?-?0x[0-9a-f]+|\$?-?\b\d+\b", "N", y)
        out.append(y)
    return mn + " " + ",".join(out)


def shape(mn, op):
    s = re.sub(r"%e?(ax|bx|cx|dx|si|di)\b", "%r", op)
    s = re.sub(r"%[abcd][lh]\b", "%r8", s)
    s = re.sub(r"\$?-?0x[0-9a-f]+|\$?-?\b\d+\b", "N", s)
    return mn + " " + s


def main():
    o = opts()
    label = o["--label"]
    only = {int(x, 16) for x in o["--only"].split(",")} if "--only" in o else None
    min_run = int(o["--min-run"])
    sp, op_ = Pe(o["--retail"]), Pe(o["--ours"])
    s_imp, o_imp = sp.imports(), op_.imports()

    # the pairs: shipped address <-> our symbol
    ship2sym, sym2ship, near, ident, idall = {}, {}, [], set(), []
    for r in csv.DictReader(open(o["--pairs"])):
        if r["target"] != label:
            continue
        a = int(r["shipped"], 16)
        ship2sym[a] = r["symbol"]
        sym2ship.setdefault(r["symbol"], a)
        if r["status"] == "identical":
            idall.append((a, r["symbol"]))
        if r["status"] == "near" or ("--all" in o and r["status"] == "identical"):
            near.append((a, r["symbol"]))
            if r["status"] == "identical":
                ident.add(a)
    ssize = {}
    for r in csv.DictReader(open(o["--functions"])):
        if r["target"] == label and r["function"].startswith("sub_"):
            ssize[int(r["function"][4:], 16)] = int(r["size"])
    funcs, datas = read_map(o["--map"])
    fa = [a for a, _ in funcs]
    sym2ours = {}
    for a, n in funcs:
        sym2ours.setdefault(n, a)
    ours2sym = {a: n for a, n in funcs}

    def oursym_key(n):
        # pairs name a function "obj:symbol" with the object's base name
        return n

    # the data pairing: our global (by symbol) -> its shipped base, from the
    # operands datarefs.csv maps (the votes of the identical functions)
    da = [a for a, _ in datas]
    dbase = collections.defaultdict(collections.Counter)
    if os.path.exists(o["--datarefs"]):
        for r in csv.DictReader(open(o["--datarefs"])):
            if r["target"] != label or not r["maps to"] or not r["our operand"]:
                continue
            ov, sv = int(r["our operand"], 16), int(r["maps to"], 16)
            i = bisect.bisect_right(da, ov) - 1
            if i >= 0:
                dbase[datas[i][0]][sv - (ov - datas[i][0])] += 1

    def map_data(ov):
        i = bisect.bisect_right(da, ov) - 1
        if i < 0 or datas[i][0] not in dbase:
            return None
        return dbase[datas[i][0]].most_common(1)[0][0] + (ov - datas[i][0])

    sins, oins = disasm(sp), disasm(op_)
    sia, oia = [x[0] for x in sins], [x[0] for x in oins]

    def body(ins, ia, lo, hi):
        return ins[bisect.bisect_left(ia, lo):bisect.bisect_left(ia, hi)]

    def strip_pad(b):
        while b and b[-1][1] in ("int3", "nop") :
            b = b[:-1]
        return b

    def cut_tables(B, lo, hi):
        """Stop at the first jump table of the function (objdump decodes the
        tables after the code as instructions)."""
        tabs = [v for _, mn, p in B if mn.startswith("jmp") and "*" in p
                for kind, v in numbers(p) if kind == "index" and lo <= v < hi]
        if not tabs:
            return B
        t = min(tabs)
        return [x for x in B if x[0] < t]

    def name_of(side, v, pe):
        """A name that is the same on both sides: the shipped address of a
        function (ours through the pairs), an import, or a string's text."""
        imp = s_imp if side == "s" else o_imp
        if v in imp:
            return "imp:" + imp[v].lower()
        if side == "s":
            if v in ship2sym:
                return "fn:%x" % v
        elif v in ours2sym and ours2sym[v] in sym2ship:
            return "fn:%x" % sym2ship[ours2sym[v]]
        t = pe.cstr(v, 200)
        if t is not None:
            return "str:" + t
        return None

    def in_image(pe, v):
        return any(va <= v < va + vs for va, vs, _ in pe.secs.values())

    def same_code(sv, ov, n=32):
        """The shipped and our function start with the same short body (up
        to its ret): an empty function the linker folded with another."""
        so, oo = sp.va2off(sv), op_.va2off(ov)
        if so is None or oo is None:
            return False
        a, b = sp.d[so:so + n], op_.d[oo:oo + n]
        for k in range(n):
            if a[k] != b[k]:
                return False
            if a[k] in (0xc3, 0xc2):
                return True
        return False

    def twins(sv, ov):
        """The shipped callee and ours have the same code but for addresses
        (RandomB/C/D: one body, three seeds): the scorer may have paired
        them crosswise, and the call is then not proven wrong."""
        if sv not in ssize:
            return False
        j = bisect.bisect_right(fa, ov)
        oend = fa[j] if j < len(fa) else ov + 0x1000
        a = strip_pad(body(sins, sia, sv, sv + ssize[sv]))
        b = strip_pad(body(oins, oia, ov, oend))
        in_s = lambda v: in_image(sp, v) or in_image(op_, v)
        return len(a) == len(b) and all(
            vshape(x[1], x[2], in_s) == vshape(y[1], y[2], in_s) for x, y in zip(a, b))

    def cmp_addr(sv, ov, mn, kind_hint):
        """None if they agree (or nothing is known), else (kind, detail)."""
        if sv in s_imp or ov in o_imp:
            sn, on = s_imp.get(sv, "?"), o_imp.get(ov, "?")
            if sn.lower() != on.lower():
                return "IMPORT", f"ours {on}, retail {sn}"
            return None
        if ov in ours2sym:                                # one of our functions
            n = ours2sym[ov]
            want = sym2ship.get(n)
            if want is not None and want != sv:
                if twins(sv, ov):
                    return "TWIN", f"ours {n} (paired with 0x{want:x}) and retail 0x{sv:x} ({ship2sym.get(sv, 'unpaired')}) have one shape: which is which is the pairing's question"
                return "CALL", f"ours {n} (shipped 0x{want:x}), retail 0x{sv:x} ({ship2sym.get(sv, 'unpaired')})"
            if want is None and sv in ship2sym and ship2sym[sv] != n:
                if same_code(sv, ov):
                    return None                   # one body under two names (folded)
                return "CALL", f"ours {n} (unpaired), retail 0x{sv:x} = our {ship2sym[sv]}"
            return None
        if kind_hint == "call":
            if sv in ship2sym:
                return "CALL", f"ours 0x{ov:x} (not a function of the map), retail 0x{sv:x} = our {ship2sym[sv]}"
            return None
        want = map_data(ov)
        if want is not None:
            if want != sv:
                i = bisect.bisect_right(da, ov) - 1
                return "DATA", f"ours {datas[i][1]}+0x{ov - datas[i][0]:x} (shipped 0x{want:x}), retail 0x{sv:x}"
            return None
        ss, os_ = sp.cstr(sv, 200), op_.cstr(ov, 200)
        if ss is not None and os_ is not None:
            if ss != os_:
                return "STRING", f"ours {os_!r}, retail {ss!r}"
            return None
        m = re.match(r"^f.*([slt])$", mn)
        if m and mn not in ("fst", "fist"):
            n = FPU_SIZE[m.group(1)]
            so, oo = sp.va2off(sv), op_.va2off(ov)
            if so is not None and oo is not None and sp.d[so:so + n] != op_.d[oo:oo + n]:
                fmt = {4: "<f", 8: "<d"}.get(n)
                if fmt:
                    a = struct.unpack_from(fmt, sp.d, so)[0]
                    b = struct.unpack_from(fmt, op_.d, oo)[0]
                    return "CONST", f"ours {b!r}, retail {a!r}"
                return "CONST", "other bytes"
        return None

    # more data votes: the identical functions themselves. Their
    # instructions agree one to one, so each absolute operand pairs our
    # address with the shipped one (datarefs.csv maps few of them).
    for sa, sym in idall:
        oa = sym2ours.get(sym)
        if oa is None or sa not in ssize:
            continue
        S = body(sins, sia, sa, sa + ssize[sa])
        O = body(oins, oia, oa, oa + ssize[sa])
        if len(S) != len(O):
            continue
        for (_, mn, sop), (_, _, oop) in zip(S, O):
            if mn.startswith(("j", "call", "loop")):
                continue
            for (kind, sv), (_, ov) in zip(numbers(sop), numbers(oop)):
                if kind not in ("abs", "index", "imm", "disp") or not in_image(op_, ov) or not in_image(sp, sv):
                    continue
                i = bisect.bisect_right(da, ov) - 1
                if i >= 0 and ov - datas[i][0] < 0x100000:
                    dbase[datas[i][0]][sv - (ov - datas[i][0])] += 1

    rows = []
    for sa, sym in sorted(near):
        if only and sa not in only:
            continue
        oa = sym2ours.get(sym)
        if oa is None or sa not in ssize:
            continue
        j = bisect.bisect_right(fa, oa)
        oend = fa[j] if j < len(fa) else oa + 0x10000
        S = strip_pad(cut_tables(body(sins, sia, sa, sa + ssize[sa]), sa, sa + ssize[sa]))
        O = strip_pad(cut_tables(body(oins, oia, oa, oend), oa, oend))
        if not S or not O:
            continue
        # what each side names anywhere in the function: a callee or a
        # string both name is in another PLACE (a case order, a statement
        # order), not wrong
        s_names, o_names = set(), set()
        for side, B, pe, names in (("s", S, sp, s_names), ("o", O, op_, o_names)):
            for _, mn, p in B:
                for kind, v in numbers(p):
                    if kind in ("abs", "imm"):
                        names.add(name_of(side, v, pe))
        sh_s = [shape(m, p) for _, m, p in S]
        sh_o = [shape(m, p) for _, m, p in O]
        sm = difflib.SequenceMatcher(None, sh_s, sh_o, autojunk=False)
        found = []
        slotpairs = []                            # (index in S, in O, retail slot, our slot)
        # a run of one shape that is far from its place in the other
        # function is another stretch of the same instructions (`push;
        # call`, a field copy): its values are not evidence. The places may
        # differ by the difference of the sizes and some drift.
        slack = abs((oend - oa) - ssize[sa]) + max(0x40, ssize[sa] // 16)
        for blk in sm.get_matching_blocks():
            if blk.size < min_run:
                continue
            if abs((S[blk.a][0] - sa) - (O[blk.b][0] - oa)) > slack:
                continue
            for k in range(blk.size):
                (s_at, mn, sop), (o_at, _, oop) = S[blk.a + k], O[blk.b + k]
                sn, on = numbers(sop), numbers(oop)
                if len(sn) != len(on):
                    continue
                is_branch = mn.startswith("j") or mn.startswith("call") or mn.startswith("loop")
                for (kind, sv), (_, ov) in zip(sn, on):
                    if kind == "stack" and "%ebp" in sop and "%ebp" in oop:
                        slotpairs.append((blk.a + k, blk.b + k, sv, ov))
                    if kind == "stack" or (is_branch and kind == "index"):
                        continue                          # a slot; a jump table
                    if is_branch and kind == "abs" and "*" not in sop:
                        # a direct target: inside the function is layout
                        if sa <= sv < sa + ssize[sa]:
                            continue
                        r = cmp_addr(sv, ov, mn, "call")
                    elif kind in ("abs", "index") or (kind == "imm" and mn.startswith(("push", "mov")) and in_image(sp, sv) and in_image(op_, ov)) or (kind == "disp" and in_image(sp, sv) and in_image(op_, ov)):
                        r = cmp_addr(sv, ov, mn, "data")
                    elif sv == ov:
                        continue
                    elif kind in ("disp", "imm"):
                        continue                          # see the anchored pass below
                    elif kind == "disp":
                        r = ("FIELD", f"0x{ov:x} for 0x{sv:x} (delta {ov - sv:+#x})")
                    else:
                        if mn.startswith(("add", "sub")) and oop.endswith("%esp"):
                            r = ("IMM", f"esp adjust 0x{ov:x} for 0x{sv:x}: another argument count")
                        else:
                            r = ("IMM", f"0x{ov:x} for 0x{sv:x}")
                    if r and r[0] in ("CALL", "STRING", "IMPORT", "DATA"):
                        sn_ = name_of("s", sv, sp)
                        on_ = name_of("o", ov, op_)
                        if (sa not in ident and sn_ is not None and on_ is not None
                                and sn_ in o_names and on_ in s_names):
                            r = None                      # both named elsewhere: order
                    if r:
                        found.append([r[0], s_at, o_at, f"{mn} {sop}", f"{mn} {oop}", r[1],
                                      (ov - sv) if r[0] == "FIELD" else None])
        # FIELD and IMM: a short 1-for-1 replacement between two stretches
        # that agree with their values (anchors on both sides), where the
        # instructions agree in everything but one value
        in_s = lambda v: in_image(sp, v) or in_image(op_, v)
        vs_s = [vshape(m, p, in_s) for _, m, p in S]
        vs_o = [vshape(m, p, in_s) for _, m, p in O]
        ops = difflib.SequenceMatcher(None, vs_s, vs_o, autojunk=False).get_opcodes()
        for k, (tag, i1, i2, j1, j2) in enumerate(ops):
            if tag != "replace" or i2 - i1 != j2 - j1 or i2 - i1 > 3:
                continue
            prev_ok = k == 0 or (ops[k - 1][0] == "equal" and ops[k - 1][2] - ops[k - 1][1] >= min_run)
            next_ok = k == len(ops) - 1 or (ops[k + 1][0] == "equal" and ops[k + 1][2] - ops[k + 1][1] >= min_run)
            if not (prev_ok and next_ok):
                continue
            if abs((S[i1][0] - sa) - (O[j1][0] - oa)) > slack:
                continue
            for x in range(i2 - i1):
                (s_at, mn, sop), (o_at, _, oop) = S[i1 + x], O[j1 + x]
                if sh_s[i1 + x] != sh_o[j1 + x]:
                    continue
                for (kind, sv), (_, ov) in zip(numbers(sop), numbers(oop)):
                    if sv == ov or kind not in ("disp", "imm") or in_s(sv) or in_s(ov):
                        continue
                    sv32 = sv - (1 << 32) if sv & 0x80000000 else sv
                    ov32 = ov - (1 << 32) if ov & 0x80000000 else ov
                    if kind == "disp":
                        found.append(["FIELD", s_at, o_at, f"{mn} {sop}", f"{mn} {oop}",
                                      f"{ov32:#x} for {sv32:#x} (delta {ov32 - sv32:+#x})", ov32 - sv32])
                    elif oop.endswith("%esp") or oop.endswith("-0x4(%ebp)") or (
                            oop.endswith(",%eax") and mn == "mov" and sv32 >= 0x1000
                            and i1 + x + 1 < len(S) and S[i1 + x + 1][1].startswith("call")):
                        continue      # the frame, merged pops, EH states, __chkstk
                    else:
                        found.append(["IMM", s_at, o_at, f"{mn} {sop}", f"{mn} {oop}",
                                      f"{ov32:#x} for {sv32:#x}", None])
        # SLOT: the usual partner of each slot, then crossed pairs nearby
        pc = collections.Counter((a, b) for _, _, a, b in slotpairs)
        usual_s, usual_o = {}, {}
        for (a, b), n in pc.most_common():
            if n >= 2 and a not in usual_s and b not in usual_o:
                usual_s[a], usual_o[b] = b, a
        odd = [(i, oi, a, b) for i, oi, a, b in slotpairs
               if a in usual_s and b in usual_o and usual_s[a] != b]
        seen = set()
        for i, oi, a, b in odd:
            for j, _, a2, b2 in odd:
                if (j > i and j - i <= 4 and a2 == usual_o[b] and b2 == usual_s[a]
                        and (i, j) not in seen):
                    seen.add((i, j))
                    (s_at, mn, sop), (o_at, _, oop) = S[i], O[oi]
                    found.append(["SLOT", s_at, o_at, f"{mn} {sop}", f"{mn} {oop}",
                                  f"retail {a - (1 << 32) if a & 0x80000000 else a:#x} and "
                                  f"{a2 - (1 << 32) if a2 & 0x80000000 else a2:#x} are crossed here", None])
        # a biased loop pointer: many FIELD findings with one delta
        deltas = collections.Counter(f[6] for f in found if f[0] == "FIELD")
        for f in found:
            if f[0] == "FIELD" and deltas[f[6]] >= 3:
                f[0] = "BIAS"
        for f in found:
            rows.append([label, f"0x{sa:08x}", sym] + f[:6])

    order = ["CALL", "IMPORT", "STRING", "DATA", "CONST", "SLOT", "FIELD", "IMM", "BIAS", "TWIN"]
    if o.get("--csv"):
        os.makedirs(os.path.dirname(o["--csv"]) or ".", exist_ok=True)
        with open(o["--csv"], "w", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(["target", "shipped", "symbol", "kind", "shipped insn at",
                        "our insn at", "shipped", "ours", "detail"])
            for r in sorted(rows, key=lambda r: (order.index(r[3]), r[1], r[4])):
                w.writerow(r[:4] + [f"0x{r[4]:x}", f"0x{r[5]:x}"] + r[6:])
    kinds = collections.Counter(r[3] for r in rows)
    fns = collections.defaultdict(collections.Counter)
    for r in rows:
        fns[(r[1], r[2])][r[3]] += 1
    print(f"nearcheck {label}: {len(near)} near function(s), {len(fns)} with findings: "
          + ", ".join(f"{k} {kinds[k]}" for k in order if kinds[k]))
    strong = [(k, c) for k, c in fns.items() if any(c[x] for x in order[:7])]
    strong.sort(key=lambda kc: (-sum(kc[1][x] for x in order[:6]), -kc[1]["FIELD"], kc[0]))
    for (sa, sym), c in strong if "--verbose" in o else strong[:40]:
        print(f"  {sa} {sym:<60} " + " ".join(f"{k}:{c[k]}" for k in order if c[k]))
    if "--verbose" in o:
        for r in sorted(rows, key=lambda r: (r[1], r[4])):
            print(f"    {r[1]} {r[3]:<6} +0x{r[4] - int(r[1], 16):x}: {r[6]}  |  {r[7]}  -- {r[8]}")


if __name__ == "__main__":
    main()
