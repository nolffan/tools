#!/usr/bin/env python3
"""The permuter farm: permuter.py on every near function of a target,
unattended, a few at a time. Guide: guides/22_permuter.md, section 7.

  permfarm.py list --target <label> --image <retail image>
                   --src <dir>[,<dir>...] --objs '<glob>'
  permfarm.py run [--jobs 4] [--workers 3] [--time 600] [-- <permuter arguments>]
  permfarm.py report               the results, identical first

Run it from the root of the game repository (it reads out/progress/ and
writes out/permfarm/).

`list` takes the near functions of <label> from the last scoring run
(out/progress/functions.csv, rows sub_<addr>). For each one it finds the
source file and the name from the "// 0xADDR" (or "/* 0xADDR") comment
above the definition in the --src directories, the object whose
<obj>.cmd compiles that file (among --objs), and the symbol in the object
(exematch.py's list of the functions that do not match).

`run` takes the queue in order of size (smallest first). It starts at most
--jobs permuter runs at a time, each with --workers compiles in parallel
(jobs x workers should not be more than the processors) and --time seconds.
A run's output is in /var/tmp/<repository>-permfarm/<addr>/ ($PERMFARM_DIR;
outside the repository, which the permuter mounts read-only: best.cpp,
best.diff, log.txt, result.txt);
its scratch, with its Wine prefix (about 580 MB), is deleted at its end.
A function that has a result.txt is not run again: to run one again, delete
its directory. Stop the farm with Ctrl-C or kill; the runs stop with it.

The farm never writes the source tree. A run that finds an identical form
(score 0) gives best.diff: apply it, build, and score. Then run the call
check: the score masks call targets, and an identical form can call the
wrong functions. A lower score that is not 0 is only a hint: the form can
be wrong code.

The permuter compiles the objects' .obj.cmd command lines, so run it on a
built tree whose sources do not change while it runs.
"""
import csv
import os
import re
import subprocess
import sys
import time

import glob

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.getcwd()
OUT = os.path.join(REPO, "out", "permfarm")      # the queue
# The runs: outside the repository (the permuter mounts it read-only).
RUNS = os.environ.get("PERMFARM_DIR", f"/var/tmp/{os.path.basename(REPO)}-permfarm")


def source_index(srcdirs):
    """addr -> (source path, qualified name, line) from the address comments."""
    idx = {}
    for fn in sorted(p for d in srcdirs for p in glob.glob(os.path.join(d, "*"))):
        if not fn.endswith((".c", ".cpp")):
            continue
        lines = open(fn, encoding="latin-1").read().splitlines()
        for i, l in enumerate(lines):
            m = re.match(r"^(?://|/\*) (0x[0-9a-f]{6})\b", l)
            if not m:
                continue
            for j in range(i + 1, min(i + 20, len(lines))):
                t = lines[j].lstrip()
                if not t or t.startswith(("//", "/*", "*", "#")):
                    continue
                code = re.sub(r"//.*$", "", t).rstrip()
                if code.endswith(";"):
                    continue        # a declaration above the definition
                mm = re.search(r"((?:[A-Za-z_]\w*::)?~?[A-Za-z_]\w*)\s*\(", lines[j])
                if mm:
                    idx.setdefault(int(m.group(1), 16), (fn, mm.group(1), j + 1))
                break
    return idx


def obj_symbols(image, obj, cache={}):
    """The function symbols of an object that do not match (exematch)."""
    if obj not in cache:
        r = subprocess.run(["python3", "-I", os.path.join(HERE, "exematch.py"), image, obj],
                           cwd=REPO, capture_output=True, text=True)
        cache[obj] = [m.group(1) for m in re.finditer(r"^\s*----\s+(\S+)", r.stdout, re.M)]
    return cache[obj]


def symbol_for(name, syms):
    cls, _, base = name.rpartition("::")
    if base.startswith("~"):
        pref = [f"??1{cls}@@"]
    elif cls and base == cls:
        pref = [f"??0{cls}@@"]
    elif cls:
        pref = [f"?{base}@{cls}@@"]
    else:
        pref = [f"?{base}@@"]
    hits = [s for s in syms if s == "_" + base or any(s.startswith(p) for p in pref)]
    return hits[0] if len(hits) == 1 else None


def arg(argv, name):
    if name not in argv:
        sys.exit(f"permfarm: {name} is needed")
    return argv[argv.index(name) + 1]


def cmd_list(argv):
    target, image = arg(argv, "--target"), arg(argv, "--image")
    srcdirs, objglob = arg(argv, "--src").split(","), arg(argv, "--objs")
    os.makedirs(OUT, exist_ok=True)
    near = [(int(r["function"][4:], 16), int(r["size"]))
            for r in csv.DictReader(open(os.path.join(REPO, "out/progress/functions.csv")))
            if r["target"] == target and r["function"].startswith("sub_") and r["status"] == "near"]
    idx = source_index(srcdirs)
    # source file name -> object, from each object's compile command
    objof = {}
    for o in glob.glob(objglob):
        if os.path.exists(o + ".cmd"):
            m = re.search(r"([^\\/\s'\"]+\.(?:cpp|c))['\"]?\s*$", open(o + ".cmd").read().strip())
            if m:
                objof.setdefault(m.group(1).lower(), o)
    rows, skipped = [], []
    for a, size in sorted(near, key=lambda x: x[1]):
        if a not in idx:
            skipped.append((a, "no address comment"))
            continue
        fn, name, line = idx[a]
        obj = objof.get(os.path.basename(fn).lower())
        if not obj:
            skipped.append((a, f"no object with a .cmd for {fn}"))
            continue
        sym = symbol_for(name, obj_symbols(image, obj))
        if not sym:
            skipped.append((a, f"no single symbol for {name} in {obj}"))
            continue
        rows.append((f"0x{a:06x}", size, fn, name, line, sym, obj, image))
    with open(os.path.join(OUT, "queue.tsv"), "w") as f:
        f.write("addr\tsize\tfile\tname\tline\tsymbol\tobj\timage\n")
        for r in rows:
            f.write("\t".join(map(str, r)) + "\n")
    with open(os.path.join(OUT, "skipped.txt"), "w") as f:
        for a, why in skipped:
            f.write(f"0x{a:06x}\t{why}\n")
    print(f"{len(rows)} near functions queued, {len(skipped)} skipped (out/permfarm/skipped.txt)")


def opt(argv, name, default):
    return int(argv[argv.index(name) + 1]) if name in argv else default


def cmd_run(argv):
    extra = argv[argv.index("--") + 1:] if "--" in argv else []
    argv = argv[:argv.index("--")] if "--" in argv else argv
    jobs, workers, secs = opt(argv, "--jobs", 4), opt(argv, "--workers", 3), opt(argv, "--time", 600)
    queue = list(csv.DictReader(open(os.path.join(OUT, "queue.tsv")), delimiter="\t"))
    todo = [q for q in queue if not os.path.exists(os.path.join(RUNS, q["addr"], "result.txt"))]
    print(f"permfarm: {len(todo)} of {len(queue)} to run, {jobs} job(s) x {workers} worker(s), "
          f"{secs} s each", flush=True)
    running = {}
    try:
        while todo or running:
            while todo and len(running) < jobs:
                q = todo.pop(0)
                d = os.path.join(RUNS, q["addr"])
                os.makedirs(d, exist_ok=True)
                cmd = ["python3", "-I", os.path.join(HERE, "permuter.py"), "--repo", REPO, "--obj", q["obj"],
                       "--symbol", q["symbol"], "--addr", q["addr"], "--func", q["name"],
                       "--line", q["line"], "--image", q["image"], "--end", "+" + q["size"],
                       "--workers", str(workers), "--time", str(secs), "--out", d] + extra
                log = open(os.path.join(d, "run.txt"), "w")
                running[q["addr"]] = (subprocess.Popen(cmd, cwd=REPO, stdout=log, stderr=subprocess.STDOUT), q, log)
            time.sleep(5)
            for a, (p, q, log) in list(running.items()):
                if p.poll() is None:
                    continue
                log.close()
                out = open(os.path.join(RUNS, a, "run.txt")).read()
                m = re.search(r"done: original (\d+), best (\d+)", out)
                orig, best = (m.group(1), m.group(2)) if m else ("?", "?")
                res = "IDENTICAL" if p.returncode == 0 else ("error" if not m else "better" if best != orig else "same")
                with open(os.path.join(RUNS, a, "result.txt"), "w") as f:
                    f.write(f"{a}\t{q['file']}\t{q['name']}\t{orig}\t{best}\t{res}\n")
                print(f"permfarm: {a} {q['name']}: {res} ({orig} -> {best})", flush=True)
                del running[a]
    except KeyboardInterrupt:
        for p, _, _ in running.values():
            p.terminate()
        raise


def cmd_report():
    rows = []
    for d in sorted(os.listdir(RUNS)) if os.path.isdir(RUNS) else []:
        p = os.path.join(RUNS, d, "result.txt")
        if os.path.exists(p):
            rows.append(open(p).read().rstrip("\n").split("\t"))
    order = {"IDENTICAL": 0, "better": 1, "same": 2, "error": 3}
    rows.sort(key=lambda r: (order.get(r[5], 9), r[0]))
    for r in rows:
        print("\t".join(r))
    n = {k: sum(1 for r in rows if r[5] == k) for k in order}
    print(f"done {len(rows)}: identical {n['IDENTICAL']}, better {n['better']}, same {n['same']}, error {n['error']}")


if __name__ == "__main__":
    c = sys.argv[1] if len(sys.argv) > 1 else ""
    if c == "list":
        cmd_list(sys.argv[2:])
    elif c == "run":
        cmd_run(sys.argv[2:])
    elif c == "report":
        cmd_report()
    else:
        sys.exit(__doc__)
