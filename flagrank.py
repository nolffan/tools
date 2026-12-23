#!/usr/bin/env python3
"""Rank compiler flag sets for one translation unit by trial.

flagrank.py compiles one object of a game repository once for each flag
set that you give, and compares each function of a list with retail. A flag
set that makes more functions identical, and loses none, is the better
candidate for the file. The method is in guides/26_flag_ranking.md.

The compile is the build's own: the command comes from <obj>.cmd (as
build.mk writes it, see permuter.py), in the project's build container,
with the repository mounted read-only. flagrank.py removes the
optimisation and code-generation switches from that command (--strip) and
puts the switches of the flag set in their place, just before the source.
All other switches (defines, include paths, /GX, /MT, the precompiled
header) stay as the build has them.

Usage:
  flagrank.py --repo <repo> --obj <obj> --variants "/O1;/O2;/O2 /Oy-"
              (--func <symbol>@<0xVA>[:<0xVA end>|+<size>] ... | --funcs <file>)
              [--image <target or image>] [--target-obj <obj>]
              [--strip <regex>] [--json <file>] [--out <dir>]
              [--docker-image <name>] [--mount HOST:CONTAINER] [--root <dir>]
              [--cmd <file>]

  --variants   flag sets, separated by ';'. An empty set or "=" keeps the
               build's own optimisation switches (the base line).
  --func       a function: its symbol in our object (the full mangled
               name), its retail address, and optionally its end or size
               (otherwise from out/reference/<image>-functions.csv, as for
               fndiff.py). More than one --func is permitted.
  --funcs      a file with one function on each line, in the same form
               ("<symbol>@<0xVA>" or "<symbol> <0xVA> [<end>]"); '#' starts
               a comment.
  --target-obj compare with the same symbols in this object, not with a
               retail image (for tests, and to rank against a known build).
               Without --func/--funcs, every function of the target object.
  --strip      the switches to remove from the build's command (a regular
               expression that must match the whole switch). The default
               removes /O..., /G3../G6, /GB, /Gy, /Gf, /GF, /Op and the
               icl switches /Qip..., -Qip..., /Qx..., -Qx....

Each set is compiled in one container, one at a time. The score of a
function is permuter.py's: 0 is byte-identical (relocations masked), and a
larger number is a larger difference. Output: one row per flag set (the
identical functions, their retail bytes, the sum of the scores), the
functions that only one set makes identical, and, with --json, every
score.
"""
import argparse
import atexit
import json
import os
import re
import shutil
import signal
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import permuter  # noqa: E402

DEFAULT_STRIP = r"[/-](O.*|G[3-6B]|Gy-?|Gf|GF|Op-?|Qip.*|Qx.*)"


def parse_variants(text):
    """The flag sets of --variants: [(label, [switch, ...] or None)].
    None means the build's own switches."""
    out = []
    for part in text.split(";"):
        part = part.strip()
        if part in ("", "="):
            out.append(("(build)", None))
        else:
            out.append((part, part.split()))
    if not out:
        raise SystemExit("flagrank: no flag sets")
    return out


def parse_func(spec):
    """(symbol, addr, end) of "<symbol>@<0xVA>[:<end>|+<size>]" or
    "<symbol> <0xVA> [<end>]". addr and end are strings (or None)."""
    spec = spec.strip()
    m = re.match(r"^(\S+)\s+(0x[0-9a-fA-F]+)(?:\s+(\S+))?$", spec)
    if m:
        return m.group(1), m.group(2), m.group(3)
    m = re.match(r"^(.+)@(0x[0-9a-fA-F]+)(?:[:]?(\+?0x[0-9a-fA-F]+|\+\d+))?$", spec)
    if not m:
        raise SystemExit(f"flagrank: cannot read the function {spec!r}")
    return m.group(1), m.group(2), m.group(3)


def read_funcs(path):
    out = []
    with open(path) as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if line:
                out.append(parse_func(line))
    return out


def variant_command(cmd, switches, strip=DEFAULT_STRIP):
    """A copy of the permuter.Command `cmd` with the switches that match
    `strip` removed and `switches` put in just before the source. None
    keeps the command as it is."""
    v = permuter.Command.__new__(permuter.Command)
    v.__dict__.update(cmd.__dict__)
    if switches is None:
        v.args = list(cmd.args)
        return v
    pat = re.compile(strip + r"$")
    args = [a for a in cmd.args if a == cmd.source or not pat.match(a)]
    i = args.index(cmd.source)
    v.args = args[:i] + list(switches) + args[i:]
    return v


def rank(results, sizes):
    """Order the flag sets. `results` is {label: {symbol: score or None}}
    (None: not in the object, or the compile failed), `sizes` is
    {symbol: retail size}. Returns [(label, identical, bytes, score sum,
    missing)] best first: more identical functions, then more identical
    bytes, then the smaller sum of scores."""
    rows = []
    for label, scores in results.items():
        if scores is None:
            continue
        same = [s for s, sc in scores.items() if sc == 0]
        missing = sum(1 for sc in scores.values() if sc is None)
        total = sum(sc for sc in scores.values() if sc is not None)
        rows.append((label, len(same), sum(sizes.get(s, 0) for s in same), total, missing))
    rows.sort(key=lambda r: (-r[1], -r[2], r[4], r[3]))
    return rows


def only_one(results):
    """{label: [symbol, ...]}: the functions that one flag set alone makes
    identical."""
    who = {}
    for label, scores in results.items():
        for s, sc in (scores or {}).items():
            if sc == 0:
                who.setdefault(s, []).append(label)
    out = {}
    for s, labels in who.items():
        if len(labels) == 1:
            out.setdefault(labels[0], []).append(s)
    return out


def obj_functions(obj):
    """The function symbols of a COFF object (for --target-obj without a
    list): external or static symbols in a code section with type 0x20."""
    import struct
    with open(obj, "rb") as f:
        data = f.read()
    nsec = struct.unpack_from("<H", data, 2)[0]
    symptr, nsym = struct.unpack_from("<II", data, 8)
    opt = struct.unpack_from("<H", data, 16)[0]
    code = set()
    for i in range(nsec):
        flags = struct.unpack_from("<I", data, 20 + opt + i * 40 + 36)[0]
        if flags & 0x20:
            code.add(i + 1)
    strtab = symptr + nsym * 18
    out = []
    i = 0
    while i < nsym:
        e = data[symptr + i * 18: symptr + i * 18 + 18]
        name = e[:8]
        if name[:4] == b"\0\0\0\0":
            off = struct.unpack_from("<I", name, 4)[0]
            end = data.index(b"\0", strtab + off)
            name = data[strtab + off:end]
        else:
            name = name.rstrip(b"\0")
        sec, typ, cls, naux = struct.unpack_from("<hHBB", e, 12)
        if sec in code and typ == 0x20 and cls in (2, 3):
            out.append(name.decode("latin-1"))
        i += 1 + naux
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--obj", required=True)
    ap.add_argument("--variants", required=True)
    ap.add_argument("--func", action="append", default=[])
    ap.add_argument("--funcs")
    ap.add_argument("--image")
    ap.add_argument("--target-obj")
    ap.add_argument("--strip", default=DEFAULT_STRIP)
    ap.add_argument("--json")
    ap.add_argument("--out")
    ap.add_argument("--docker-image")
    ap.add_argument("--mount", action="append", default=[])
    ap.add_argument("--root")
    ap.add_argument("--cmd")
    ap.add_argument("--compile-timeout", type=float, default=300)
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args(argv)
    args.repo = os.path.abspath(args.repo)
    args.docker_image = args.docker_image or os.path.basename(args.repo) + "-build"
    args.focus = 0
    if args.target_obj:
        args.target_obj = os.path.abspath(args.target_obj)
    variants = parse_variants(args.variants)
    funcs = [parse_func(s) for s in args.func]
    if args.funcs:
        funcs += read_funcs(args.funcs)
    if not funcs:
        if not args.target_obj:
            ap.error("give --func or --funcs (or --target-obj)")
        funcs = [(s, None, None) for s in obj_functions(args.target_obj)]
    args.out = os.path.abspath(args.out or tempfile.mkdtemp(prefix="flagrank-"))
    if os.path.commonpath([args.out, args.repo]) == args.repo:
        sys.exit("flagrank: --out must not be inside the repository")
    os.makedirs(args.out, exist_ok=True)

    permuter.load_fndiff(args.repo)
    with open(args.cmd or os.path.join(args.repo, args.obj + ".cmd")) as f:
        cmd = permuter.Command(f.read(), args.root)
    csrc = cmd.container_source()
    if os.path.commonpath([csrc, "/repo"]) != "/repo":
        sys.exit(f"flagrank: the source {csrc} is not under /repo")
    host_src = os.path.join(args.repo, os.path.relpath(csrc, "/repo"))
    with open(host_src, newline="", encoding=permuter.SRC_ENCODING) as f:
        orig = f.read()

    ships, sizes = {}, {}
    for sym, addr, end in funcs:
        ns = types.SimpleNamespace(repo=args.repo, obj=args.obj, image=args.image,
                                   target_obj=args.target_obj, symbol=sym, addr=addr, end=end)
        if not args.target_obj and not addr:
            sys.exit(f"flagrank: no address for {sym}")
        ships[sym] = permuter.retail_listing(ns)
        sizes[sym] = sum(len(b) for _, b, _, _ in ships[sym])

    base = os.path.join(args.out, "scratch")
    os.makedirs(base, exist_ok=True)
    atexit.register(permuter.cleanup_containers)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    results = {}
    try:
        permuter.make_prefix(args, cmd, base)
        w = permuter.Worker(0, args, cmd, base, orig)
        for label, switches in variants:
            v = variant_command(cmd, switches, args.strip)
            w.shell = v.shell("z:\\scratch\\out\\t.obj", zd=False)
            obj, out = w.compile(orig)
            if obj is None:
                err = next((x.strip() for x in out.splitlines() if " error " in x or "fatal" in x),
                           out.strip()[-200:])
                print(f"{label:24} compile failed: {err}", flush=True)
                results[label] = None
                continue
            safe = re.sub(r"[^\w]+", "_", label).strip("_") or "build"
            shutil.copy(obj, os.path.join(args.out, safe + ".obj"))
            results[label] = {}
            for sym in ships:
                sc, _ = permuter.score(ships[sym], obj, sym)
                results[label][sym] = sc
            n = sum(1 for sc in results[label].values() if sc == 0)
            print(f"{label:24} {n}/{len(ships)} identical", flush=True)
    finally:
        permuter.cleanup_containers()
        if not args.keep:
            shutil.rmtree(base, ignore_errors=True)

    print()
    print(f"{'flag set':24} {'identical':>9} {'bytes':>7} {'score sum':>9} {'missing':>7}")
    for label, n, b, total, missing in rank(results, sizes):
        print(f"{label:24} {n:>9} {b:>7} {total:>9} {missing:>7}")
    for label, syms in sorted(only_one(results).items()):
        print(f"only {label}: " + ", ".join(sorted(syms)))
    if args.json:
        with open(args.json, "w") as f:
            json.dump({"sizes": sizes, "results": results}, f, indent=1)
    print(f"flagrank: objects in {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
