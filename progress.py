#!/usr/bin/env python3
"""The scoreboard: how much of every targeted binary we rebuild exactly.

The binaries, and where each one's code and ours is, are progress/targets.py:
this file knows none of them by name. For each shipped binary it enumerates
the functions (name + byte size) and classifies our build of each as:

  identical  our bytes match the shipped function exactly (reloc-masked),
             and (where our image is linked) no string literal or
             floating-point constant it names has other content in the
             shipped image (_verify_literals)
  near       we have the function but bytes differ (compiler-revision variance)
  small      we have the function but it is almost entirely relocations, so
             there is nothing for the oracle to anchor on (global-initializer
             COMDATs), and not every relocation in it is known to name the
             same thing in both linked images; reconstructed, not verified.
             (One whose every relocation is -- through the address mapping
             the identical functions prove -- is identical: VERIFYING THE
             SMALL ONES in _rows_for_image.)
  attempted  no match and no pairing, but there is evidence the address has
             been worked on (cited in src/, or recorded in progress/*.csv)
  inlined    our source has the function, but our compiler expands every call
             of it, so our image has no copy. progress/inlined.csv (image,
             addr, size, ours) lists them: each one is proven by a
             stand-alone copy that is equal to the shipped bytes. Counted in
             the denominator, not as identical and not as unwritten
  todo       the shipped function has no counterpart in our build yet
  unplaced   (ours, not theirs) a function of ours that our own link puts in
             our image, but that no shipped function is placed for, even by
             position (the join in _rows_for_image): WRITTEN BUT UNPLACED
  unreferenced (ours) a function our own link puts in our image, that no
             shipped function is placed for, and that the retail link's
             /OPT:REF would have discarded: nothing it keeps references it
             (_referenced). Our scoreboard links are /OPT:NOREF, so they
             keep every COMDAT; a template member an explicit instantiation
             emits and nothing calls is no evidence of anything missing.
             Only a COMDAT the compiler emits wherever it is used (an
             inline, a template member, a compiler-generated helper) can
             be: an out-of-line definition is presumed kept, as its caller
             may be shipped code we have not written. A target's
             `no_reach` turns this off (all such stay `unplaced`)
  unlinked   (ours) a function our own link leaves out of our image too:
             compiled, but not part of this binary
  driver     (ours) a function only a scoring driver (DRIVER_OBJS) emits
  crt        outside the image's own code (`app`): the C runtime, import
             thunks and exception funclets: listed, not counted
  middleware inside a third-party library linked into `app` (D3DX in the
             engine): listed, not counted
  encrypted  in code the retail image keeps encrypted (`encrypted`, the
             SecuROM pages of Lithtech.exe): listed, not counted. Also
             (ours) a function the target's `unreadable` names: its
             shipped counterpart is in those pages, so it is neither
             placed nor unplaced. With the target's `readable` (a copy of
             the image with those pages filled in from another build of
             the same code), the pages are read from it, so functions of
             ours are placed there; the rows stay `encrypted`

Coverage is the pair of counts summary.json carries per target: UNWRITTEN
(todo + attempted: shipped functions with nothing of ours placed at them)
and UNPLACED. Both at zero means every shipped function has a written,
placed counterpart -- near or identical -- and nothing of ours is left
over; tools/ratchet.py keeps either from going up (and `check --covered`
requires both at zero). unplaced, unreferenced, unlinked and driver rows
are ours, not
shipped functions: none of them is in the denominator.

Two things in the shipped image are not one function to one row, and the
scorer pairs each only on proof (see each function):

  split tails     a start the enumeration takes in the middle of a
                  function (a switch's case label, an operand byte). It
                  joins the near row in front of it when control flow from
                  that row reaches it and our function there reaches it
                  too, and takes that row's status (_merge_split_tails)
  folded code     one shipped function that /OPT:ICF made of several of
                  ours: one for the mapping of addresses and the count of
                  short shapes, only when ours are the same bytes and name
                  the same things (IDENTICAL CODE FOLDING, _rows_for_image)

Ground truth is always the SHIPPED binary, so the denominator can't drift:
the retail images build/reference.sh extracts into out/reference/. A
resource-only image is scored resource by resource (rows_for_resources). A
binary with no build of ours yet (the engine, until its source exists) is
enumerated all the same and scores as all unwritten. Libraries a project
can score symbol by symbol against shipped prebuilt .libs (NOLF's
lithshared) are LIBS in the config; NOLF2 has none.

What is compared is what the build left in the tree: each target's `built`
image and the objects and libraries its link read (its response file). Run
`make` first; this compiles nothing.

An identical row is identical only where each relocated operand names
what the shipped operand names, through the map the evidence proves
(_verify_datarefs): a row that reads the wrong global or calls the wrong
function is near. An operand nothing proves leaves the row identical,
counted as identical_unproven.

Outputs (under out/progress/):
  functions.csv   one row per shipped function: target, name, size, status
  summary.json    per-target and total counts + bytes
  datarefs.csv    each operand of an identical row that is not proven:
                  the contradictions (the row is near), then the rest

tools/ratchet.py compares those with the recorded baseline in progress/.
`make progress` runs both.

Usage:
  progress.py [--nears[=target]]
              [--todo|--attempted|--inlined|--near|--small|--unplaced|--unreferenced|
               --unlinked|--driver[=target]]
              [--refuted[=target]] [--hashes]

--nears prints the near-match worklist instead of the summary: one line per
paired function with the shipped address, both sizes and the byte delta,
closest first. That order is the order to work them in -- a function that is
already size-exact usually needs one source change, where one off by a
hundred bytes needs a different shape. --todo (and the other statuses) list
that status's rows, largest first.

--hashes also writes out/progress/hashes/identical.tsv: each identical row
as tools/hashcheck.py checks it without the retail binaries (see there).
"""
import bisect
import csv
import itertools
import glob
import json
import os
import re
import struct
import sys
import tempfile

NEAR_PAIRS = []
# "module:symbol" -> {offset: (the symbol a relocation names, its addend)},
# for every function _load_objs reads: what _verify_literals compares.
RELOC_TARGETS = {}
# "module:symbol" -> the offsets of its relocations that name a place outside
# the data symbol they name, by the object (an array's end, `&t[n]`).
RELOC_PAST = {}
# (label, shipped address) -> "module:symbol", for every function exematch
# PLACES. rows_for_image deliberately reports placed functions as `sub_<addr>`
# because the scoreboard only needs the count, so the symbol is dropped there;
# a tool labelling a disassembly needs it. Written alongside `matched` and
# read by nothing in this file, exactly as NEAR_PAIRS above.
PLACED_SYMS = {}
# The same for the "small" pass (functions too short to anchor, placed by
# shape): (label, shipped address) -> "module:symbol". Weaker evidence
# than PLACED_SYMS, so kept apart.
SMALL_SYMS = {}
# The rows scored identical, as tools/hashcheck.py records them (--hashes):
# label -> [row]. None unless --hashes is given.
HASHES = None
# (label, shipped address) -> our address, for the functions the linked
# oracle (linked_oracle) matched in our own image.
LINKED_AT = {}
# label -> the identical rows --hashes could not record (_hash_rows)
HASH_LOST = {}
# The small functions whose relocated operands, compared through the
# address mapping the identical functions prove, name something else at
# their placement: (label, shipped address, ours, offset, our operand,
# the symbol of ours it is, the shipped address it maps to or None (the
# shipped operand is another of ours), the shipped operand). Real
# differences, or the wrong placement; `--refuted` lists them.
SMALL_REFUTED = []

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from objdiff import parse_obj  # noqa: E402
from libextract import extract  # noqa: E402
from exematch import parse_obj_masked, find, Mask, selfrefs_hold  # noqa: E402
from exematch import find as _exematch_find  # noqa: E402
from exedump import Pe  # noqa: E402
from enumfuncs import Image as EnumImage, enumerate_functions  # noqa: E402
import x86len as _x86  # noqa: E402

from layout import PROJECT as REPO  # noqa: E402
sys.path.insert(0, os.path.join(REPO, "progress"))
sys.dont_write_bytecode = True     # no progress/__pycache__
import targets as cfg  # noqa: E402

REFERENCE = cfg.REFERENCE
OUT = cfg.OUT
DATA = cfg.DATA
TARGETS = cfg.TARGETS
BY_LABEL = {t["label"]: t for t in TARGETS}
LIBS = cfg.LIBS
DRIVER_OBJS = {o.lower() for o in cfg.DRIVER_OBJS}
SHIPPED_SUMS = DATA + "/shipped-libs.sha256"


def shipped_lib_dir():
    """The directory holding the shipped prebuilt .libs LIBS is scored
    against, or None: $<SHIPPED_ENV> names the extracted source release
    (the directory holding SHIPPED_LIB's path), or a directory holding the
    .libs themselves. Every library is checked against SHIPPED_SUMS: a
    library from another release would score against the wrong ground
    truth, so a mismatch is fatal rather than a skip.
    """
    if not LIBS or not cfg.SHIPPED_ENV:
        return None
    root = os.environ.get(cfg.SHIPPED_ENV, "")
    if not root:
        return None
    d = os.path.join(root, os.path.dirname(cfg.SHIPPED_LIB))
    if not os.path.isdir(d):
        d = root
    want = {}
    for line in open(os.path.join(REPO, SHIPPED_SUMS)):
        if line.strip():
            h, name = line.split()
            want[name] = h
    import hashlib
    bad = []
    for name, h in sorted(want.items()):
        p = os.path.join(d, name)
        if not os.path.isfile(p):
            bad.append("%s: missing" % name)
        elif hashlib.sha256(open(p, "rb").read()).hexdigest() != h:
            bad.append("%s: SHA-256 mismatch" % name)
    if bad:
        sys.exit("progress.py: %s=%s does not hold the shipped libraries "
                 "(%s):\n  %s" % (cfg.SHIPPED_ENV, root, SHIPPED_SUMS,
                                  "\n  ".join(bad)))
    return d


# ---------------------------------------------------------------------------
# The regions of an image (progress/targets.py: app, middleware, encrypted)

def _in(ranges, a):
    return any(lo <= a < hi for lo, hi in ranges or ())


def region(tgt, a):
    """What address a of a shipped image is: "app" (counted), or the status
    of a row there that is not: "encrypted", "middleware", "crt"."""
    if _in(tgt.get("encrypted"), a):
        return "encrypted"
    if _in(tgt.get("middleware"), a):
        return "middleware"
    if _in(tgt.get("app"), a):
        return "app"
    return "crt"


def in_app(tgt, a):
    """True when address a is the image's own code: counted."""
    return region(tgt, a) == "app"


# ---------------------------------------------------------------------------
# Our side: the build's image, its map, and what its link read

def ci_path(path):
    """`path` (relative to the repository, / or \\ separated) as it is on
    disk, matching each component without regard to case, as the Windows
    tools that wrote it did; None if there is no such file."""
    parts = [p for p in re.split(r"[\\/]+", path) if p not in ("", ".")]
    cur = REPO if not os.path.isabs(path) else "/"
    out = []
    for p in parts:
        if p == "..":
            cur = os.path.dirname(cur)
            out = out[:-1] if out and out[-1] != ".." else out + [".."]
            continue
        try:
            names = os.listdir(cur)
        except OSError:
            return None
        hit = p if p in names else next(
            (n for n in names if n.lower() == p.lower()), None)
        if hit is None:
            return None
        cur = os.path.join(cur, hit)
        out.append(hit)
    return os.path.relpath(cur, REPO)


def built_image(tgt):
    """Our build of a target (a path relative to the repository), or None."""
    pat = tgt.get("built")
    if not pat:
        return None
    hits = sorted(glob.glob(os.path.join(REPO, pat), recursive=True))
    if not hits:
        return None
    if len(hits) > 1:
        print("progress.py: %s: %d builds match %s, scoring %s" % (
            tgt["label"], len(hits), pat, os.path.relpath(hits[0], REPO)),
            file=sys.stderr)
    return os.path.relpath(hits[0], REPO)


def link_drives():
    """{letter: tree directory} of the drives the build's tools see, from
    the target file's DRIVES ({"s": "src"}) or else $MKDEPS_DRIVES
    ("s=src t=ext/toolchains", as mkdeps.py reads it)."""
    d = getattr(cfg, "DRIVES", None)
    if d is None:
        d = dict(kv.split("=", 1) for kv in os.environ.get("MKDEPS_DRIVES", "").split()
                 if "=" in kv)
    return {k.lower(): v for k, v in d.items()}


def link_inputs(image):
    """The objects and libraries of ours the link of `image` read, from its
    response file (<image>.rsp, one argument a line) and the directory the
    link ran in (`cd <dir> &&` in <image>.cmd): every .obj and .lib that
    resolves to a file in the repository, in command-line order. A bare
    library name is looked for in the link's directory and its /libpath:s;
    one on a drive the build maps (link_drives) in that drive's directory;
    the toolchain's own libraries (kernel32.lib, msvcrt.lib, ...) resolve
    to nothing here and are left out. None if there is no response file."""
    rsp = image + ".rsp"
    if not os.path.exists(os.path.join(REPO, rsp)):
        return None
    cwd = os.path.dirname(image)
    cmd = image + ".cmd"
    if os.path.exists(os.path.join(REPO, cmd)):
        m = re.match(r"\s*cd\s+(\S+)\s*&&", open(os.path.join(REPO, cmd)).read())
        if m:
            cwd = m.group(1)
    args = []
    for line in open(os.path.join(REPO, rsp), errors="replace"):
        args += [a.strip('"') for a in line.split()]
    libpaths = [cwd] + [os.path.join(cwd, a.split(":", 1)[1]) for a in args
                        if a.lower().startswith("/libpath:")]
    out = []
    drives = link_drives()
    for a in args:
        if a.startswith("/") or not a.lower().endswith((".obj", ".lib")):
            continue
        if len(a) > 2 and a[1] == ":" and a[0].lower() in drives:
            # an input named on a drive the build maps (s:\Blood2\Misc\x.lib)
            cands = [os.path.join(drives[a[0].lower()], a[2:].lstrip("\\/"))]
        else:
            cands = [os.path.join(cwd, a)] if re.search(r"[\\/]", a) else \
                [os.path.join(d, a) for d in libpaths]
        for c in cands:
            p = ci_path(c.replace("\\", "/"))
            if p and p not in out:
                out.append(p)
                break
    return out


def our_map(image):
    """Our link's .map beside the image (any case), or None."""
    return ci_path(os.path.splitext(image)[0] + ".map")


def _lib_of(n):
    """The library a function of ours came from, as a library's block is
    keyed (`lib_range`, and the spans the libraries' anchored functions
    occupy): the module of `lib(member):symbol`, without its member, in
    lower case. A library is linked as one block, whichever of its members
    a function is in."""
    mod = n.split(":", 1)[0]
    return mod.split("(", 1)[0].lower()


def _module(lib, member):
    """The module name a function of ours is keyed by: an object's file name,
    or `lib(member)` for a library member -- the map names it `lib:member`."""
    return "%s(%s)" % (lib, member) if lib else member


def _our_layout(mapfile):
    """{(module, symbol): address} of the code in our linked image, from its
    .map (module lower-cased), or None when there is no map. Symbols the
    map lists twice (a static name in two objects) are told apart by their
    module."""
    if not mapfile or not os.path.exists(os.path.join(REPO, mapfile)):
        return None
    out = {}
    for line in open(os.path.join(REPO, mapfile), errors="replace"):
        p = line.split()
        if len(p) < 4 or not p[0].startswith("0001:") or \
                not re.fullmatch(r"[0-9a-fA-F]{8}", p[2]):
            continue
        lib, _, mem = p[-1].rpartition(":")
        out.setdefault((_module(lib, mem).lower(), p[1]), int(p[2], 16))
    return out


def load_lib(path):
    """Return {symbol: masked_code} for a .lib (via objdiff.parse_obj)."""
    out = {}
    with tempfile.TemporaryDirectory() as td:
        extract(path, td)
        for m in sorted(glob.glob(td + "/*")):
            out.update(parse_obj(open(m, "rb").read()))
    return out


def rows_for_lib(label, ours_path, libdir):
    theirs = load_lib(os.path.join(libdir, cfg.SHIPPED_AS.get(
        label, os.path.basename(cfg.SHIPPED_LIB).format(label))))
    ours = load_lib(os.path.join(REPO, ours_path)) if os.path.exists(
        os.path.join(REPO, ours_path)) else {}
    # VC6 names a member of an anonymous namespace after the source file as
    # the compiler was given it and a number made from that: `?%<path>
    # <digits>@` (ltguieditctrl.cpp's IsFileFriendly carries the directory
    # the library was built in). The path is the build's, not the
    # function's, so such a member pairs by its name without it.
    anon = re.compile(r"\?%[^@]*@")
    ours_anon = {}
    for name, code in ours.items():
        if anon.search(name):
            ours_anon.setdefault(anon.sub("?%@", name), code)
    rows = []
    for name, code in theirs.items():
        mine = ours.get(name)
        if mine is None and anon.search(name):
            mine = ours_anon.get(anon.sub("?%@", name))
        if mine is None:
            status = "todo"
        elif mine == code:
            status = "identical"
        else:
            status = "near"
        rows.append((label, name, len(code), status))
        if HASHES is not None and status == "identical":
            import hashcheck
            HASHES.setdefault(label, []).append(
                ("L", label, name, len(code), hashcheck.sha(code)))
    return rows


# ---------------------------------------------------------------------------
# The shipped side: the image's functions

# Trailing alignment encodings: VC6 pads with 0x90/0xCC, icl with
# multi-byte lea / mov nops.
PADS = [
    bytes.fromhex("8dbc2700000000"),
    bytes.fromhex("8db42600000000"),
    bytes.fromhex("8db600000000"),
    bytes.fromhex("8dbf00000000"),     # lea 0x0(%edi),%edi (6-byte form)
    bytes.fromhex("8d742600"),
    bytes.fromhex("8d7600"),
    bytes.fromhex("8bf6"),
    bytes.fromhex("8bff"),
    b"\x90",
    b"\xcc",
]


def strip_pad(b):
    """`b` without its trailing alignment padding (any of PADS)."""
    b = bytes(b)
    moved = True
    while moved and b:
        moved = False
        for pad in PADS:
            if b.endswith(pad):
                b = b[:-len(pad)]
                moved = True
                break
    return b


def _enum_with_sizes(path, label):
    img = EnumImage(path)
    starts, _src = enumerate_functions(img)
    # Proven starts the enumerator misses (progress/extent-splits.csv): a row
    # that is really two functions -- typically a 5/10-byte thunk and the
    # body it jumps into, which nothing else references -- can never pair.
    extra = set(_extent_splits().get(label, ())) | _REMAINDER_STARTS.get(label, set())
    if extra:
        starts = sorted(set(starts) | set(extra))
    # icl's stack entries (a target's `icl_stack_entries`): a start X whose
    # bytes are only `mov r32,[esp+d8]` / `fld dword [esp+d8]` up to the
    # next start X+k falls into X+k, its register entry (which its file's
    # callers call, so the enumeration finds it). They are one function, as
    # _join_stack_entries makes ours: X+k is no start of its own.
    # Where only the register entry is a start (nothing calls the stack
    # entry by its address: the enumeration finds only X+k), the stack
    # entry is found from the bytes: icl starts each function on 16 bytes,
    # so X is the 16-byte boundary k bytes below the register entry.
    if BY_LABEL.get(label, {}).get("icl_stack_entries"):
        joined, added = set(), set()
        have = set(starts)
        for a in starts:
            if a % 16 == 0:
                continue
            k = a % 16
            o = a - k - img.tlo
            if a - k not in have and \
                    _is_stack_entry(bytes(img.text[o:o + k]), ()):
                added.add(a - k)
        starts = sorted(have | added)
        for i, a in enumerate(starts[:-1]):
            nxt = starts[i + 1]
            o = a - img.tlo
            if 0 < nxt - a <= 16 and \
                    _is_stack_entry(bytes(img.text[o:o + nxt - a]), ()):
                joined.add(nxt)
        if joined:
            starts = [a for a in starts if a not in joined]
    # Rows PROVEN not to be code come out of the enumeration entirely -- see
    # _phantom_index. Sizes are computed from the ORIGINAL start list so that
    # dropping a phantom does not silently grow its neighbour's extent --
    # UNLESS the phantom's own exclude reason names the start just before it
    # as its container ("interior block of X (0x...)"). Then the bytes are
    # proven to be that function's, and leaving them off keeps a correct
    # reconstruction from ever pairing.
    phantom = _phantom_index(label)
    reasons = _phantom_reasons(label)
    sizes = {}
    for i, a in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else img.thi
        if a not in phantom:
            j = i + 1
            while j < len(starts) and starts[j] in phantom and \
                    _names_container(reasons.get(starts[j], ""), a):
                j += 1
                end = starts[j] if j < len(starts) else img.thi
        lo, hi = a - img.tlo, min(end - img.tlo, len(img.text))
        while hi > lo and img.text[hi - 1] in (0x90, 0xCC):
            hi -= 1
        sizes[a] = max(hi - lo, 0)
    if phantom:
        starts = [a for a in starts if a not in phantom]
    return img, starts, sizes


def _names_container(reason, a):
    """True if an exclude reason cites address `a` (any zero padding)."""
    for m in re.findall(r"0x0*([0-9a-fA-F]{5,8})\b", reason):
        if int(m, 16) == a:
            return True
    return False


_SPLITS = None


def _extent_splits():
    """progress/extent-splits.csv: image,addr,reason -- proven starts."""
    global _SPLITS
    if _SPLITS is not None:
        return _SPLITS
    out = {}
    try:
        for r in csv.DictReader(open(DATA + "/extent-splits.csv")):
            a = (r.get("addr") or "").strip().lower()
            if a.startswith("0x"):
                out.setdefault(r["image"].strip(), set()).add(int(a, 16))
    except OSError:
        pass
    _SPLITS = out
    return out


def _exclude_files(label):
    """progress/<stem>-screen-exclude.csv: the rows of image `label` (by its
    stem, any case) examined by hand. A file applies to its own image only:
    the images share address ranges (every DLL is based at 0x10000000)."""
    stem = BY_LABEL[label]["stem"].lower()
    return [f for f in sorted(glob.glob(DATA + "/*-screen-exclude.csv"))
            if os.path.basename(f)[:-len("-screen-exclude.csv")].lower() == stem]


_REASONS = {}


def _phantom_reasons(label):
    if label in _REASONS:
        return _REASONS[label]
    out = {}
    for f in _exclude_files(label):
        try:
            for r in csv.DictReader(open(f)):
                a = (r.get("addr") or "").strip().lower()
                if a.startswith("0x"):
                    try:
                        out[int(a, 16)] = (r.get("reason") or "")
                    except ValueError:
                        pass
        except OSError:
            pass
    _REASONS[label] = out
    return out


def _align(ours, theirs):
    """Pair two runs of functions in order, by size: ours and theirs are
    [(key, size)] in link order; the result is [(our key, their key)], each
    pair within a factor of two in size, chosen to maximise the summed
    agreement 1 - |ln(ratio)| (dynamic programming; either side may skip)."""
    import math
    n, m = len(ours), len(theirs)
    best = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            v = max(best[i + 1][j], best[i][j + 1])
            su, sw = ours[i][1], theirs[j][1]
            if su > 0 and sw > 0 and 0.5 <= su / sw <= 2:
                v = max(v, 1 - abs(math.log(su / sw)) + best[i + 1][j + 1])
            best[i][j] = v
    out, i, j = [], 0, 0
    while i < n and j < m:
        su, sw = ours[i][1], theirs[j][1]
        if su > 0 and sw > 0 and 0.5 <= su / sw <= 2 and \
                abs(best[i][j] - (1 - abs(math.log(su / sw)) + best[i + 1][j + 1])) < 1e-9:
            out.append((ours[i][0], theirs[j][0]))
            i, j = i + 1, j + 1
        elif best[i][j] == best[i + 1][j]:
            i += 1
        else:
            j += 1
    return out


# Starts found BEHIND an identical match that is shorter than its row: see
# rows_for_image. Consumed by _enum_with_sizes alongside extent-splits.csv.
_REMAINDER_STARTS = {}


def rows_for_image(tgt, objs, mapfile, linked=None):
    """Score one image, then once more with the remainders of short matches.

    A row's size is reported as the length of what matched there, so when a
    SHORT function of ours matches at a start whose enumerated extent also
    holds more code -- icl's 14-byte stack-realign stub in front of a large
    body, or a register-entry stub whose caller's body follows -- the rest
    of the extent dropped out of funcs and bytes_total entirely, and the
    body behind a stub had no row to pair with even when we had written it.
    The code behind such a match is its own function (the match ended in a
    ret or a tail jump), so its first non-padding byte becomes a start, and
    the image is scored again with those starts added.
    """
    label = tgt["label"]
    rows = _rows_for_image(tgt, objs, mapfile, linked)
    extra = _remainders(tgt, rows)
    if extra:
        _REMAINDER_STARTS[label] = extra
        # the second pass records its own pairs: drop the first pass's
        NEAR_PAIRS[:] = [r for r in NEAR_PAIRS if r[0] != label]
        rows = _rows_for_image(tgt, objs, mapfile, linked)
    return rows


def _remainders(tgt, rows):
    label = tgt["label"]
    img, starts, sizes = _enum_with_sizes(os.path.join(REPO, tgt["shipped"]), label)
    have = set(starts)
    text, tlo = img.text, img.tlo
    out = set()
    for r in rows:
        if r[3] != "identical" or not r[1].startswith("sub_"):
            continue
        a = int(r[1][4:], 16)
        n, ext = r[2], sizes.get(a)
        if not ext or ext <= n:
            continue
        pos, end = a + n, a + ext
        moved = True
        while moved and pos < end:
            moved = False
            for pad in PADS:
                o = pos - tlo
                if text[o:o + len(pad)] == pad:
                    pos += len(pad)
                    moved = True
                    break
        # below 16 bytes it is the tail of an alignment run, not a function
        if end - pos >= 16 and pos not in have:
            out.add(pos)
    return out


def _own_addr(tgt, n, funcs=None):
    """The shipped address a symbol of ours names: `sub_<addr>` (the naming
    convention for a reconstruction of an unnamed function), or a name the
    target's own_symbols (full symbol) or own_names (a substring of the
    symbol's leaf name) maps. None if it names none. Only ever a
    preference: a placement there still needs the bytes to agree.

    An icl target, given our functions: icl's /Qip register entry `X$` (and
    the `X$$1` body behind a 14-byte stack-realigning entry) sits the stack
    entry X's length above the address X names. Without that, `sub_X$`
    preferred X -- the 4-byte stack entry, already matched -- and a large
    body whose opening bytes are the shipped X+4's lost the ranking to
    unrelated functions of similar length."""
    m = re.search(r"sub_([0-9a-f]{6,8})\b", n)
    a = int(m.group(1), 16) if m else None
    if a is None and tgt.get("own_symbols"):
        a = tgt["own_symbols"].get(n.split(":", 1)[-1])
    if a is None and tgt.get("own_names"):
        leaf = re.sub(r"^\?", "", n.split(":", 1)[-1]).split("@")[0]
        for k, v in sorted(tgt["own_names"].items(), key=lambda kv: -len(kv[0])):
            if k in leaf:
                a = v
                break
    if a is not None and tgt.get("icl") and funcs is not None:
        mod, sym = n.split(":", 1) if ":" in n else ("", n)
        leaf = re.sub(r"^\?", "", sym).split("@")[0]
        for tail in ("$$1", "$"):
            if leaf.endswith(tail):
                base = "%s:%s" % (mod, sym.replace(leaf, leaf[:-len(tail)], 1))
                if base in funcs:
                    code = funcs[base][0]
                    a += len(strip_pad(bytes(code)) if tail == "$$1" else code)
                break
    return a


def _is_stack_entry(code, mask):
    """True when `code` is only an icl stack entry: one `mov r32,[esp+d8]`
    (8b 44/4c/54/5c/6c/74/7c 24 d8) or `fld dword [esp+d8]` (d9 44 24 d8)
    for each register argument, and nothing else (no ret, no jmp: it falls
    through into the code after it)."""
    if not code or len(code) % 4 or mask:
        return False
    for i in range(0, len(code), 4):
        b = code[i:i + 4]
        if not ((b[0] == 0x8B and b[2] == 0x24 and (b[1] & 0xC7) == 0x44) or
                (b[0] == 0xD9 and b[1] == 0x44 and b[2] == 0x24)):
            return False
    return True


def _join_stack_entries(parsed, kinds, targets):
    """icl's /Qip register entry (icl 2.4 and 3.0): a function X that gets a
    register entry starts with a stack entry, which loads the stack
    arguments into registers and falls into the register entry. The
    object names the two `X` and `X.` (a local symbol: `?f@@...` and
    `?f.@@...`, `?m@C@@...` and `?m.@C@@...`), one directly after the
    other in one section, so parse_obj_masked returns them as two
    functions. The stack entry alone (4 to 12 bytes) is the same in every
    function with the same register arguments: it matched in front of a
    body that is near (and at the stub of another function), and the row
    was identical. Join them: X is the stack entry and the body, as the
    shipped function is; `X.` is no function of its own. Callers of `X.`
    elsewhere are relocations (masked); a self-reference of the body is
    moved by the length of the stub. In place, on parse_obj_masked's
    output and its kinds/targets dicts."""
    for k in list(parsed):
        m = re.match(r"(\?[^@.]+)(@.*)$", k)
        if not m:
            continue
        body = m.group(1) + "." + m.group(2)
        if body not in parsed:
            continue
        code, mask = parsed[k]
        if not _is_stack_entry(bytes(code), mask):
            continue
        bcode, bmask = parsed.pop(body)
        n = len(code)
        parsed[k] = (bytes(code) + bytes(bcode), Mask(
            (i + n for i in bmask),
            {o + n: (absolute, place + n)
             for o, (absolute, place) in bmask.selfrefs.items()}))
        for d in (kinds, targets):
            if body in d:
                d[k] = {o + n: v for o, v in d.pop(body).items()}


def _load_objs(objs, icl=False, graphs=None, stack_entries=False):
    """Our functions: {module:symbol: (code, mask)}, the ones from a library
    scored on its own (LIBS), and, for icl, each padded function's bare body.
    `stack_entries` (a target's `icl_stack_entries`): join each icl stack
    entry and its register entry into one function (_join_stack_entries).

    Key by module as well as symbol: compiler-generated names are numbered
    per object, so `_$E192` exists in more than one of ours and a bare-symbol
    dict silently drops all but the last -- which loses whole initializer
    groups from the count. A library member's module is `lib(member)`, as
    the map names it. `graphs`, a dict, is filled with each module's
    reference graph (_coff_refs), for _referenced."""
    funcs, unpadded, from_lib, kinds = {}, {}, set(), {}
    scored_libs = {l.lower() for l, _p in LIBS}

    def add(mod, data, lib_scored):
        if graphs is not None:
            g = _coff_refs(data)
            if g:
                graphs[mod] = g
        rk, rt, rp = {}, {}, {}
        parsed = parse_obj_masked(data, rk, rt, rp)
        if stack_entries:
            _join_stack_entries(parsed, rk, rt)
        for k, v in parsed.items():
            # instantiation drivers exist only to make VC6 emit template
            # COMDATs; they are ours, not Monolith's, and must neither score
            # nor pair
            if "ForceInstantiation" in k:
                continue
            # ??_H / ??_I, the vector constructor and destructor iterators
            # VC6 emits per object for `new T[n]` and `delete [] p`, are
            # scored like any function. Where the loop is expanded inline
            # nothing references them and the linker drops them, so they
            # are `unlinked` and count for nothing; where they are called
            # (lithtech.exe's 0x401000 and 0x404920, six and two callers)
            # the shipped image has them and so does our link.
            key = "%s:%s" % (mod, k)
            if key in funcs:
                print("progress.py: %s is in two of the link's inputs; "
                      "scoring the first" % key, file=sys.stderr)
                continue
            # icl pads a COMDAT with multi-byte lea-nops, not 0x90/0xCC, and
            # parse_obj_masked only strips the latter; the leftover pad then
            # has to match whatever the shipped image has after the function,
            # so an identical function could never be found. Keep the bare
            # body too.
            if icl:
                code, mask = v
                body = strip_pad(code)
                if body != code:
                    unpadded[key] = (body, Mask(
                        (i for i in mask if i < len(body)),
                        {o: r for o, r in mask.selfrefs.items()
                         if o + 4 <= len(body)}))
            funcs[key] = v
            kinds[key] = rk.get(k, {})
            RELOC_TARGETS[key] = rt.get(k, {})
            RELOC_PAST[key] = rp.get(k, set())
            if lib_scored:
                from_lib.add(key)

    for o in objs:
        q = os.path.join(REPO, o)
        if o.lower().endswith(".lib"):
            stem = os.path.splitext(os.path.basename(o))[0]
            with tempfile.TemporaryDirectory() as td:
                extract(q, td)
                for m in sorted(glob.glob(td + "/*")):
                    add(_module(stem, os.path.basename(m)),
                        open(m, "rb").read(), stem.lower() in scored_libs)
        else:
            add(os.path.basename(o), open(q, "rb").read(), False)
    return funcs, unpadded, from_lib, kinds


# ---------------------------------------------------------------------------
# What retail's /OPT:REF would have kept of ours (UNREFERENCED)

def _coff_refs(data):
    """One object's reference graph, as the linker's /OPT:REF walks it, or
    None for anything but an i386 COFF object: a dict with
      secs    {section: (flags, associative parent or 0)}
      refs    {section: {target}}, a target being another section of this
              object (an int: a static, a section symbol, a label) or an
              external name (a str: resolved by name across the link)
      defs    {external name: section}
      funcs   {function symbol: section} (as parse_obj_masked keys them)
      weak    {weak external: its default}
      drectve the linker directives the object carries (str)
    """
    if len(data) < 20:
        return None
    machine, nsec, _ts, symoff, nsyms, optsz, _ch = struct.unpack_from(
        "<HHIIIHH", data, 0)
    if machine != 0x14C:
        return None
    strtab = data[symoff + nsyms * 18:]

    def symname(raw):
        if raw[:4] == b"\0\0\0\0":
            off = struct.unpack_from("<I", raw, 4)[0]
            return strtab[off:strtab.find(b"\0", off)].decode("latin-1")
        return raw.rstrip(b"\0").decode("latin-1")

    hdrs = []
    for i in range(nsec):
        s = 20 + optsz + i * 40
        _vs, _va, rawsz, rawp, relp, _lnp, nrel, _nln = struct.unpack_from(
            "<IIIIIIHH", data, s + 8)
        flags = struct.unpack_from("<I", data, s + 36)[0]
        hdrs.append((data[s:s + 8].rstrip(b"\0"), rawsz, rawp, relp, nrel,
                     flags))
    ents = [None] * nsyms
    assoc, defs, funcs, weak, sel_of = {}, {}, {}, {}, {}
    i = 0
    while i < nsyms:
        e = symoff + i * 18
        raw = data[e:e + 18]
        name = symname(raw[:8])
        value, secnum, typ, storage, naux = struct.unpack_from(
            "<IhHBB", raw, 8)
        ents[i] = (name, secnum, storage)
        if storage == 3 and value == 0 and naux and 0 < secnum <= nsec and \
                hdrs[secnum - 1][5] & 0x1000:
            # a COMDAT's section symbol: its aux record's selection, and
            # for IMAGE_COMDAT_SELECT_ASSOCIATIVE the section it goes with
            num, sel = struct.unpack_from("<HB", data, e + 18 + 12)
            if secnum not in sel_of:
                sel_of[secnum] = sel
                if sel == 5:
                    assoc[secnum] = num
        if storage == 2 and secnum > 0:
            defs.setdefault(name, secnum)
        if storage in (2, 3) and typ == 0x20 and secnum > 0:
            funcs[name] = secnum
        if storage == 105 and naux:            # IMAGE_SYM_CLASS_WEAK_EXTERNAL
            weak[name] = struct.unpack_from("<I", data, e + 18)[0]
        i += 1 + naux
    weak = {n: ents[t][0] for n, t in weak.items() if t < nsyms and ents[t]}
    secs, refs, drectve = {}, {}, ""
    for si, (sname, rawsz, rawp, relp, nrel, flags) in enumerate(hdrs, 1):
        secs[si] = (flags, assoc.get(si, 0))
        if sname == b".drectve" and rawp:
            drectve += data[rawp:rawp + rawsz].decode("latin-1") + " "
        out = set()
        for r in range(nrel):
            idx = struct.unpack_from("<I", data, relp + r * 10 + 4)[0]
            ent = ents[idx] if idx < nsyms else None
            if not ent:
                continue
            name, secnum, storage = ent
            if storage in (2, 105):            # external: by name
                out.add(name)
            elif secnum > 0:                   # static, section, label
                out.add(secnum)
        refs[si] = out
    return {"secs": secs, "sel": sel_of, "refs": refs, "defs": defs, "funcs": funcs,
            "weak": weak, "drectve": drectve}


def _link_args(image):
    """The arguments of our link of `image`: its response file, with any
    @file it names (relative to the link's directory) read in place, and
    the link's directory. ([], None) without a response file."""
    rsp = os.path.join(REPO, image + ".rsp")
    if not os.path.exists(rsp):
        return [], None
    cwd = os.path.dirname(image)
    cmd = os.path.join(REPO, image + ".cmd")
    if os.path.exists(cmd):
        m = re.match(r"\s*cd\s+(\S+)\s*&&", open(cmd).read())
        if m:
            cwd = m.group(1)

    def read(path, depth):
        out = []
        for line in open(path, errors="replace"):
            for a in line.split():
                a = a.strip('"')
                if a.startswith("@") and depth < 4:
                    p = ci_path(os.path.join(cwd, a[1:]).replace("\\", "/"))
                    if p:
                        out += read(os.path.join(REPO, p), depth + 1)
                else:
                    out.append(a)
        return out
    return read(rsp, 0), cwd


def _def_exports(path):
    """The names a module-definition file's EXPORTS section exports (the
    internal name of `ext=int`)."""
    out, on = [], False
    for line in open(path, errors="replace"):
        line = line.split(";", 1)[0].strip()
        if not line:
            continue
        w = line.split()
        if w[0].upper() in ("EXPORTS",):
            on = True
            w = w[1:]
            if not w:
                continue
        elif w[0].upper() in ("LIBRARY", "NAME", "DESCRIPTION", "SECTIONS",
                              "HEAPSIZE", "STACKSIZE", "VERSION", "IMPORTS"):
            on = False
            continue
        if on:
            out.append(w[0].split("=")[-1])
    return out


def _mangled_ident(n):
    """A symbol's own name, without what scopes or types it: `?Insert` of
    `?Insert@?$CMoArray@...@@QAEIK...@Z`, `??0` and the class of a
    constructor, `_sub_1001e8d0` of a C name (its `@N` dropped)."""
    if n.startswith("?"):
        return n.split("@", 1)[0]
    return re.sub(r"@\d+$", "", n)


# The names the C runtime's startup calls: an image's entry point is the
# runtime's, which calls one of these of ours.
_CRT_ENTRIES = ("_WinMain@16", "_wWinMain@16", "_main", "_wmain",
                "_DllMain@12")


def _referenced(tgt, graphs, mapfile, roots):
    """The functions of ours (`module:symbol`, as _load_objs keys them) our
    link would keep under /OPT:REF, or None when that cannot be told (no
    map, no response file, a target's `no_reach`).

    Our scoreboard links are /OPT:NOREF (build/build.mk says why), so a
    COMDAT nothing references stays in our image; the retail links were
    /OPT:REF, which discards it. So this walks the references the way that
    linker does: from every section that is not a COMDAT (a section the
    linker never discards: an object's data, its initializer tables, a
    non-/Gy text section), the entry the runtime calls, the image's exports
    (/EXPORT, a .def file, -export: directives) and /INCLUDE:s, through
    every relocation, by name -- so a reference our link leaves unresolved
    ends that chain alone -- an associative COMDAT going with its section.
    Every COMDAT the compiler made of an out-of-line definition (selection
    IMAGE_COMDAT_SELECT_NODUPLICATES) is a root as well: the source has it
    on purpose, and what calls it may be shipped code we have not written
    (a renderer's functions decoded one by one, their callers still
    unresolved), so only what the compiler emits wherever it is used --
    inlines, template members (an explicit instantiation's whole class),
    vector-deleting destructors, selection ANY -- is ever discarded.
    `roots` (the functions placed in the shipped image) are live too: the
    retail linker kept them, so whatever they reference was kept as well,
    whether or not anything of ours calls them yet. A scoring driver
    (DRIVER_OBJS) and an instantiation driver (`ForceInstantiation`) are
    ours, not retail's: they keep nothing.

    Discardable sections (.debug$*) and the linker's own (.drectve) are not
    code and reference nothing that is kept. A library member counts when
    our map has anything of it: what it defines was pulled into the link.
    Deterministic: sets of names and sections, no order.
    """
    if tgt.get("no_reach") or not mapfile or \
            not os.path.exists(os.path.join(REPO, mapfile)):
        return None
    image = built_image(tgt)
    args, cwd = _link_args(image) if image else ([], None)
    if cwd is None:
        return None
    mods = set()
    for line in open(os.path.join(REPO, mapfile), errors="replace"):
        p = line.split()
        if len(p) >= 4 and re.fullmatch(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{8}",
                                        p[0]):
            lib, _, mem = p[-1].rpartition(":")
            mods.add(_module(lib, mem).lower())
    linked = {m: g for m, g in graphs.items()
              if "(" not in m or m.lower() in mods}

    defs, alt, names = {}, {}, set(_CRT_ENTRIES)

    def directives(words):
        for a in words:
            a = a.strip('"')
            k, _, v = a.partition(":")
            k = k.lower().lstrip("/-")
            if k == "alternatename" and "=" in v:
                f, t = v.split("=", 1)
                alt.setdefault(f, t)
            elif k == "export" and v:
                v = v.split(",")[0].split("=")[-1]
                names.update((v, "_" + v))
            elif k == "include" and v:
                names.add(v)
            elif k == "entry" and v:
                names.update((v, "_" + v))
            elif k == "def" and v:
                p = ci_path(os.path.join(cwd, v).replace("\\", "/"))
                if p:
                    for x in _def_exports(os.path.join(REPO, p)):
                        names.update((x, "_" + x))
    directives(args)
    weak = {}
    for m, g in linked.items():
        directives(g["drectve"].split())
        for n, s in g["defs"].items():
            defs.setdefault(n, []).append((m, s))
        for n, t in g["weak"].items():
            weak.setdefault(n, t)
    # a .def's undecorated name exports the __stdcall/__fastcall one too
    stdcall = {}
    for n in defs:
        b = re.match(r"([_@]?[^@]+)@\d+$", n)
        if b:
            stdcall.setdefault(b.group(1), []).append(n)
    for n in list(names):
        names.update(stdcall.get(n, ()))

    children = {}
    for m, g in linked.items():
        for s, (_f, parent) in g["secs"].items():
            if parent:
                children.setdefault((m, parent), []).append((m, s))
    nofunc = {}
    for m, g in linked.items():
        for n, s in g["funcs"].items():
            nofunc.setdefault((m, s), []).append(n)

    def dead_end(m, s):
        return m.lower() in DRIVER_OBJS or (
            (m, s) in nofunc and
            all("ForceInstantiation" in n or
                (tgt.get("discarded") and
                 re.search(tgt["discarded"], "%s:%s" % (m, n)))
                for n in nofunc[(m, s)]))

    live, todo = set(), []

    def mark(node):
        if node not in live:
            live.add(node)
            todo.append(node)

    unresolved = set()

    def mark_name(n, depth=0):
        if n in defs:
            for node in defs[n]:
                mark(node)
        elif depth < 8 and n in alt:
            mark_name(alt[n], depth + 1)
        elif depth < 8 and n in weak:
            mark_name(weak[n], depth + 1)
        else:
            unresolved.add(n)

    # A reference our link leaves unresolved may be to one of ours under
    # another spelling (a caller's declaration of `sub_XXXXXXXX` in one
    # class, its definition as a template's member in another: the alias
    # our link does not take -- d3d.ren's 0x1001c7e0, identical, reached
    # only so). When exactly one name of ours has that function's own
    # name -- the mangled name's first part, `?Name` without its scope,
    # parameters and calling convention -- that one stays: the reference
    # can only be to it. A name several of ours share (`?SetSize`, every
    # array's) names none of them in particular, and keeps none.
    by_ident = {}
    for n in defs:
        by_ident.setdefault(_mangled_ident(n), []).append(n)
    by_ident = {i: ns for i, ns in by_ident.items() if len(ns) == 1}

    for m, g in linked.items():
        for s, (flags, _p) in g["secs"].items():
            # not a COMDAT, not LNK_INFO/LNK_REMOVE, not discardable; or a
            # COMDAT the compiler makes only of a definition the source
            # has out of line (IMAGE_COMDAT_SELECT_NODUPLICATES)
            if flags & 0x02000A00 or dead_end(m, s):
                continue
            if not flags & 0x1000 or g["sel"].get(s) == 1:
                mark((m, s))
    for n in names:
        mark_name(n)
    for k in roots:
        m, _, sym = k.partition(":")
        s = linked.get(m, {}).get("funcs", {}).get(sym)
        if s:
            mark((m, s))
    seen_idents = set()
    while todo:
        while todo:
            m, s = todo.pop()
            g = linked[m]
            if g["secs"][s][0] & 0x02000A00:
                continue
            for c in children.get((m, s), ()):
                mark(c)
            if dead_end(m, s):
                continue
            for t in g["refs"].get(s, ()):
                if isinstance(t, int):
                    if t in g["secs"]:
                        mark((m, t))
                else:
                    mark_name(t)
        for i in sorted({_mangled_ident(n) for n in unresolved} - seen_idents):
            seen_idents.add(i)
            for n in by_ident.get(i, ()):
                mark_name(n)
    return {"%s:%s" % (m, n) for (m, s) in live for n in nofunc.get((m, s), ())}


def _restore_iat_calls(tgt, text, tva):
    """The import calls a copy protection rewrote, put back where the
    target lists them (`iat_calls`, tools/demoimports.py's map: retail
    site, IAT slot): `ff 15 <slot>` in place of the six bytes SecuROM left
    there (a call to its slot, or a direct call to a dispatcher and a junk
    byte), so our objects' import calls match whichever form the site has.
    The slot is a relocation in our objects, masked either way."""
    path = tgt.get("iat_calls")
    if not path:
        return text
    t = bytearray(text)
    with open(os.path.join(REPO, path)) as f:
        for r in csv.DictReader(f):
            if not r["iat_slot"]:
                continue
            o = int(r["retail_site"], 16) - tva
            if 0 <= o <= len(t) - 6:
                t[o:o + 2] = b"\xff\x15"
                struct.pack_into("<I", t, o + 2, int(r["iat_slot"], 16))
    return bytes(t)


def _resolve_overlaps(label, matched, placed, start_set, funcs, all_hits,
                      unpadded, find, text, tva):
    """Drop the matches that intersect a better one (see _rows_for_image),
    re-placing the dropped functions at a free hit where they have one."""
    def rank(a):
        n = PLACED_SYMS.get((label, a))
        return (0 if n in placed else 1 if a in start_set else 2,
                -matched[a], a)

    # A shared tail first: two matches at function starts (or placed by
    # name) where the second starts inside the first and runs past its end
    # are both functions. VC7.1 lays a catch block's funclet out so that
    # its `push 0; push 0; call _CxxThrowException` is also where the next
    # funclet begins, and our object's label ends the first one past it.
    # The first is counted up to where the second starts, not dropped.
    good = sorted(a for a in matched if rank(a)[0] < 2)
    for a, b in zip(good, good[1:]):
        if a < b < a + matched[a] < b + matched[b]:
            matched[a] = b - a

    taken = []                  # sorted [(start, end)]

    def clear(a, n):
        i = bisect.bisect_right(taken, (a, 1 << 62))
        if i and taken[i - 1][1] > a:
            return False
        return not (i < len(taken) and taken[i][0] < a + n)

    dropped = []
    debug = os.environ.get("PROGRESS_DEBUG_OVERLAPS")
    for a in sorted(matched, key=rank):
        if clear(a, matched[a]):
            bisect.insort(taken, (a, a + matched[a]))
        else:
            if debug:
                i = bisect.bisect_right(taken, (a, 1 << 62))
                near = taken[max(0, i - 1):i + 1]
                print(f"  {label}: drop 0x{a:x}+{matched[a]} "
                      f"{PLACED_SYMS.get((label, a))} rank {rank(a)[:1]} for "
                      + ", ".join(f"0x{x:x}-0x{y:x} {PLACED_SYMS.get((label, x))}"
                                  for x, y in near), file=sys.stderr)
            dropped.append((a, PLACED_SYMS.pop((label, a), None)))
    for a, _n in dropped:
        del matched[a]
    for a, n in dropped:
        if n is None or n not in funcs:
            continue
        code, mask = funcs[n]
        hits = all_hits.get(n) or []
        if n in unpadded and not list(find(text, tva, code, mask)):
            code, mask = unpadded[n]
        for h in sorted(hits, key=lambda h: (h not in start_set, h)):
            if h not in matched and clear(h, len(code)):
                matched[h] = len(code)
                PLACED_SYMS[(label, h)] = n
                bisect.insort(taken, (h, h + len(code)))
                break
    if dropped:
        print(f"  {label}: {len(dropped)} match(es) dropped for overlapping "
              f"a better one", file=sys.stderr)


def _flow(text, tva, p, t, bound, tables=None):
    """How the code at shipped address p reaches t, staying in [p, bound):
    ({address: kinds}, {address: length}) of the instructions control flow
    reaches from p. A kind is how an instruction was reached: "jcc" (a
    conditional jump's target), "switch" (an entry of the jump table an
    indirect `jmp [reg*4+table]` indexes), "fall" (it follows an
    instruction that is not a call, a nop or an int3), "fallcall" (it
    follows one of those) or "jmp" (an unconditional jump's target, only
    followed below t: one to t or past it may be a tail call to another
    function).

    With `tables`, a list, each switch table the reached code indexes is
    appended to it as (start, end): the jump table of an indirect `jmp
    [reg*4+table]` (its entries while each names a place in [p, bound)),
    and the byte index table that a `mov r8, [reg+table]` (or `movzx`)
    reads just before that jump in the same run of code (its bytes from
    there while each is the number of an entry of that jump table)."""
    reach, insn = {}, {}
    work = [(p, "entry")]
    end = tva + len(text)
    while work:
        a, how = work.pop()
        index = None        # a byte index table this run of code read
        while p <= a < bound:
            reach.setdefault(a, set()).add(how)
            if a in insn:
                break
            ins = _x86.decode(text, a - tva)
            if ins is None:
                break
            insn[a] = ins.length
            nxt = a + ins.length
            op = ins.op
            if op in (0xC3, 0xC2, 0xCC):
                break
            if op in (0xE9, 0xEB):
                rel = struct.unpack_from("<i" if op == 0xE9 else "<b", text,
                                         ins.imm_off)[0]
                if nxt + rel < t:
                    work.append((nxt + rel, "jmp"))
                break
            if 0x70 <= op <= 0x7F or op in (0xE0, 0xE1, 0xE2, 0xE3):
                work.append((nxt + struct.unpack_from("<b", text,
                                                      ins.imm_off)[0], "jcc"))
            elif 0x0F80 <= op <= 0x0F8F:
                work.append((nxt + struct.unpack_from("<i", text,
                                                      ins.imm_off)[0], "jcc"))
            if op in (0x8A, 0x0FB6) and ins.mod == 2 and ins.rm != 4 and \
                    ins.disp_len == 4:
                index = struct.unpack_from("<I", text, ins.disp_off)[0]
            if op == 0xFF and ins.reg in (4, 5):
                if ins.reg == 4 and ins.mod == 0 and ins.rm == 4 and \
                        ins.disp_len == 4:
                    k0 = k = struct.unpack_from("<I", text, ins.disp_off)[0]
                    while tva <= k <= end - 4:
                        e = struct.unpack_from("<I", text, k - tva)[0]
                        if not p <= e < bound:
                            break
                        work.append((e, "switch"))
                        k += 4
                    if tables is not None and k > k0:
                        tables.append((k0, k))
                        if index is not None and p <= index:
                            i = index
                            while tva <= i < end and \
                                    text[i - tva] < (k - k0) // 4:
                                i += 1
                            if i > index:
                                tables.append((index, i))
                break
            call = op == 0xE8 or (op == 0xFF and ins.reg in (2, 3)) or \
                op in (0x90, 0xCC)
            a, how = nxt, "fallcall" if call else "fall"
    return reach, insn


SPLIT_TAILS = []       # (label, parent, tail, tail size, how)


def _merge_split_tails(tgt, label, text, tva, starts, sizes, matched, paired,
                       small, funcs, icl):
    """SPLIT TAILS. The enumeration takes for a function start what is only
    a place inside one: a switch's case label (its jump table points at
    it), a byte of the switch's tables themselves, a block a byte that
    reads as `call rel32` or `push imm32` happens to name, a byte in the
    middle of an instruction. Such a start cuts its function in two rows. Where we have the function and it is identical,
    the second row is inside the matched bytes and drops out (`inside`);
    where it is near, the second row stayed unwritten, though our function
    covers it, and it changed between todo and absorbed from one build to
    the next as the function went between near and identical.

    A start t is a tail of the row p in front of it only on both of these:

      the shipped code: control flow from p reaches t by a conditional
      jump, a jump table, or by falling through from an instruction that
      is not a call (a call may not return), or t is inside an
      instruction that flow from p reaches, or t is inside a switch
      table that code flow from p reaches indexes (its jump table, or the
      byte index table read for that jump: _flow) and t's row has
      nothing after the tables but padding. An unconditional jump to t
      proves nothing (a tail call to the next function is one).

      ours: the function of ours placed near at p is long enough to reach
      t. (If ours is shorter, the shipped tail may be code we have not
      written: it stays a row of its own.)

    Then t's bytes are p's: t's row is removed and p's extends over it.
    Its status is p's, near: nothing is claimed for its bytes. Rows are
    merged one after the other while the next start passes both tests.
    Returns the new start list."""
    drop = set()

    def blen(code):
        code = bytes(code)
        end = len(code)
        while end > 0 and code[end - 1] in (0x90, 0xCC):
            end -= 1
        return len(strip_pad(code[:end])) if icl else end

    for i, p in enumerate(starts):
        if p in drop or p not in paired or p in matched or p in small:
            continue
        n = paired[p]
        if n not in funcs:
            continue
        ours = blen(funcs[n][0])
        j = i + 1
        while j < len(starts):
            t = starts[j]
            if t in matched or t in paired or t in small or \
                    not in_app(tgt, t) or t - p >= ours or \
                    not sizes.get(t):
                break
            bound = t + sizes[t]
            tables = []
            reach, insn = _flow(text, tva, p, t, bound, tables)
            how = None
            kinds = reach.get(t, set()) if t in insn else set()
            for k in ("jcc", "switch", "fall"):
                if k in kinds:
                    how = k
                    break
            if how is None and t not in insn:
                if any(b < t < b + m for b, m in insn.items()):
                    how = "mid"
            if how is None and t not in insn:
                # inside a switch table the code from p indexes, up to
                # its end, and nothing after it but padding: p's data
                spans = []          # the tables, adjacent ones joined
                for lo, hi in sorted(tables):
                    if spans and lo <= spans[-1][1]:
                        spans[-1][1] = max(spans[-1][1], hi)
                    else:
                        spans.append([lo, hi])
                for lo, hi in spans:
                    if lo <= t < hi and all(
                            c in (0x90, 0xCC)
                            for c in text[hi - tva:bound - tva]):
                        how = "table"
                        break
            if how is None:
                break
            drop.add(t)
            SPLIT_TAILS.append((label, p, t, sizes[t], how))
            sizes[p] = bound - p
            NEAR_PAIRS[:] = [(r[0], r[1], sizes[p]) + tuple(r[3:])
                             if r[0] == label and r[1] == p else r
                             for r in NEAR_PAIRS]
            j += 1
    if drop:
        print(f"  {label}: {len(drop)} split tail(s) merged into the near "
              f"function in front of them", file=sys.stderr)
    return [a for a in starts if a not in drop]


SHAPE_MOVED = []       # (label, symbol, from, to or None), for the report
SHAPE_OK = {}          # label -> the stubs whose operands all map where placed
# (label, symbol, from or None, to or None, evidence), for the report: a
# placement the literals it names moved or refuted (_verify_literals). The
# evidence is (offset, our literal, the shipped bytes) at the address the
# function left, or None.
LITERAL_MOVED = []
LITERAL_OK = {}        # label -> {function: the address its literals agree at}
# (label, shipped address) -> what proved an identical row: "linked image",
# "relocations", "operands", "name", "literals" (a masked match where
# every literal our function names has the same content in the shipped
# image, at least one), "only hit" or "masked match" (the masked bytes
# match there, and the nearest anchor chose among several such
# addresses). For the report: read by nothing in this file.
IDENTICAL_HOW = {}


def _ms_number(s):
    """A number in a mangled name ('0'-'9' are 1-10; else hex digits 'A'-'P'
    up to an '@'): (value, the rest of s), or None."""
    if s[:1].isdigit():
        return int(s[0]) + 1, s[1:]
    v, i = 0, 0
    while i < len(s) and "A" <= s[i] <= "P":
        v, i = v * 16 + ord(s[i]) - ord("A"), i + 1
    if i == 0 or s[i:i + 1] != "@":
        return None
    return v, s[i + 1:]


def _literal_size(sym):
    """The length in bytes of the constant a compiler-made symbol names, or
    None for any other symbol. A string literal (`??_C@_0<length>@...`, or
    `??_C@_1` for a wide one) gives its length with the terminator; a
    floating-point constant (`__real@4@<hex>` and `__real@8@<hex>` of VC6,
    `__real@<8 or 16 hex digits>` of later compilers) is 4 or 8 bytes."""
    if sym.startswith(("??_C@_0", "??_C@_1")):
        r = _ms_number(sym[7:])
        return r[0] if r else None
    m = re.fullmatch(r"__real@(?:([48])@[0-9a-f]{20}|([0-9a-f]{8}|[0-9a-f]{16}))",
                     sym)
    if m:
        return int(m.group(1)) if m.group(1) else len(m.group(2)) // 2
    return None


_SOURCE_FILE = re.compile(rb"[^\\/:]+\.(?:c|cc|cpp|cxx|h|hh|hpp|hxx|inl)",
                          re.I)


def _build_path(ours, theirs):
    """True when two strings are the path of one source file in two build
    trees: `__FILE__`, which an assert puts in the data. Each is a path (a
    `\\` or `/` in it) and they end in the same file name, a C or C++
    source or header (case is not significant: Windows). Our tree is not
    Monolith's (s:\\lt2\\lithshared\\stdlith\\dynarray.h where NOLF's
    LithExport.dll has d:\\proj\\nolf\\lt2\\lithshared\\stdlith\\dynarray.h),
    so a function that asserts names a string of other content, though its
    code is the same. Such a literal neither refutes nor proves a
    placement. `ours`, `theirs`: bytes, with or without the terminator; the
    shipped string must be whole (to its terminator), not cut to the
    length of ours."""
    if ours is None or theirs is None:
        return False
    a, b = bytes(ours).split(b"\0", 1)[0], bytes(theirs).split(b"\0", 1)[0]
    if a == b or not all(re.search(rb"[\\/]", s) for s in (a, b)):
        return False
    na = re.split(rb"[\\/]", a)[-1]
    nb = re.split(rb"[\\/]", b)[-1]
    return na.lower() == nb.lower() and bool(_SOURCE_FILE.fullmatch(na))


class _Mapping(dict):
    """An address mapping (ours -> shipped), with `names`: the bare symbol
    -> the shipped address of each function the mapping was proven from,
    where that name has one address (_name_map)."""
    names = {}


def _name_map(placements):
    """{bare symbol: shipped address} of (module:symbol, address) pairs,
    for the names placed at one address only. The copies of a COMDAT in
    several objects are one name."""
    out, bad = {}, set()
    for n, sa in placements:
        sym = n.split(":", 1)[-1]
        if out.setdefault(sym, sa) != sa:
            bad.add(sym)
    for sym in bad:
        del out[sym]
    return out


def _by_name(m, sym, names, sv):
    """An operand of ours that our link's /OPT:ICF gave to several
    functions (`names`, the symbols our map has at that address) maps
    nothing as an address: it is seen with each of their placements. The
    relocation still names one function, `sym`. 'ok' when the shipped
    operand sv is where that function is proven (m.names), or where
    another of `names` is (the shipped link folded them too); 'refuted'
    when `sym` is proven at another address; else None. (Another of
    `names` proven elsewhere is no proof: a link without /OPT:ICF keeps
    them apart.)"""
    want = m.names.get(sym)
    if want is not None:
        return "ok" if want == sv else "refuted"
    if any(m.names.get(x) == sv for x in names):
        return "ok"
    return None


def _cstring_at(p, va, limit=512):
    """The bytes of the C string at va in image p, to its terminator (at
    most `limit`), or None."""
    o = p.va2off(va)
    if o is None:
        return None
    end = p.d.find(b"\0", o, o + limit)
    return bytes(p.d[o:end]) if end >= 0 else None


def _verify_literals(tgt, label, matched, placed, funcs, from_lib, rkinds,
                     all_hits, mapfile, pe, text, tva, start_set, unpadded,
                     anchors_of=lambda n: ()):
    """IDENTICAL BY SHAPE, CHECKED BY THE LITERALS IT NAMES. The masked
    comparison masks every relocated operand, so functions that differ
    only in the string they pass are one shape: Object.lto's IsBody,
    IsGameBase, IsWorldModel, IsPlayer and IsAI (`GetClass("<name>")`,
    then the same calls) all match at each other's addresses, and name
    order and object proximity choose. Tron 2.0's IsWorldModel was
    credited identical at 0x100ccbd0, which passes "CPlayerObj".

    The content of a literal is evidence that costs almost nothing to
    read. A DIR32 relocation of ours that names a string literal or a
    floating-point constant (`??_C@_...` or `__real@...`, with no addend:
    an address just past the end of another symbol can be the same
    address) is compared with what the shipped operand at the same
    offset points to: the same number of bytes, in the shipped image's
    initialised data. Different bytes REFUTE the pairing. The same bytes
    are evidence for it. Any other operand (a global, a function, a
    constant in code) says nothing here. The content of our literal is
    read from our linked image, where a function of ours that names it
    is linked. The compiler makes a literal's name from its content, so
    the same name has the same content in every object, also in a copy
    our link does not keep.

    A function of ours whose placement a literal refutes leaves that
    address. (One placed at the address its name gives stays out of the
    identical rows; the near pairing finds it there.) Then it goes to a
    hit where its literals all agree, nearest to the functions that
    anchor its object (else to where it was): a free
    one, or one held by a function whose literals say nothing there
    (none of its literals is at an offset that the shipped image can
    show, and none has an unknown content). That function then takes its
    next free hit where nothing refutes it, or none. A function with no
    such hit is placed nowhere here, and the other rules (near pairs)
    see it. A function the shape placement left with no address takes a
    free hit where its literals all agree. Where the literals of two
    functions with no address agree at the same hit, neither takes it
    here. The pass repeats until
    nothing moves. Nothing becomes identical here that the masked bytes
    do not match: the literals only choose among those addresses, or
    remove one. The shape pass and the relocation pass that come after
    it build on what this pass leaves."""
    LITERAL_MOVED[:] = [r for r in LITERAL_MOVED if r[0] != label]
    LITERAL_OK[label] = {}
    our_img = built_image(tgt)
    layout = _our_layout(mapfile) if mapfile else None
    if not our_img or not layout:
        return set()
    ope = Pe(os.path.join(REPO, our_img))
    ours_at = _ours_at(funcs, from_lib, layout, ope)
    s_lo, s_hi = tva, tva + len(text)

    def operand(which, fa, off):
        if which is pe and s_lo <= fa + off < s_hi - 3:
            return struct.unpack_from("<I", text, fa + off - tva)[0]
        o = which.va2off(fa + off)
        if o is None or o + 4 > len(which.d):
            return None
        return struct.unpack_from("<I", which.d, o)[0]

    def data(which, va, size):
        """size bytes at va in an image's initialised data, not its code."""
        name, _o = which.sec_of(va)
        if name is None or name.startswith(".text") or \
                which.sec_of(va + size - 1)[0] != name:
            return None
        o = which.va2off(va)
        if o is None or which.va2off(va + size - 1) is None:
            return None
        return bytes(which.d[o:o + size])

    # Each literal's content, read from our image where a function of
    # ours that names it is linked. A literal's name is its content (the
    # compiler names a string by its text, a constant by its value), so
    # the content is known for every function that names it, also for a
    # copy our link does not keep.
    def literal_relocs(n):
        end = len(funcs[n][0])
        tg = RELOC_TARGETS.get(n, {})
        for off, kind in sorted(rkinds.get(n, {}).items()):
            if kind != 0x06 or off + 4 > end:      # DIR32 only
                continue
            sym, addend = tg.get(off, (None, None))
            size = _literal_size(sym) if sym and addend == 0 else None
            if size:
                yield off, sym, size

    content = {}
    for n in ours_at:
        for off, sym, size in literal_relocs(n):
            if sym not in content:
                ov = operand(ope, ours_at[n], off)
                b = data(ope, ov, size) if ov is not None else None
                if b is not None:
                    content[sym] = b
    # each function's literals, [(offset, our bytes)]; `opaque`, the
    # functions that name a literal whose content is not known
    our_lits, opaque = {}, set()
    for n in funcs:
        if n in from_lib or n not in all_hits:
            continue
        got = []
        for off, sym, _size in literal_relocs(n):
            if sym in content:
                got.append((off, content[sym]))
            else:
                opaque.add(n)
        if got:
            our_lits[n] = got

    def verdict(n, sa):
        """'ok' (at least one literal the same, none different), 'refuted'
        (with the evidence) or 'unknown'."""
        res = ("unknown", None)
        for off, b in our_lits.get(n, ()):
            sv = operand(pe, sa, off)
            sb = data(pe, sv, len(b)) if sv is not None else None
            if sb is None:
                continue
            if sb != b and _build_path(b, _cstring_at(pe, sv)):
                continue
            if sb != b:
                return "refuted", (off, b, sb)
            res = ("ok", None)
        return res

    if not our_lits:
        return set()

    def size_at(n, h):
        code, mask = funcs[n]
        o = h - tva
        if 0 <= o and o + len(code) <= len(text) and all(
                i in mask or text[o + i] == code[i] for i in range(len(code))):
            return len(code)
        if n in unpadded:
            return len(unpadded[n][0])
        return len(code)

    holder = {a: PLACED_SYMS.get((label, a)) for a in matched}
    at = {n: a for a, n in holder.items() if n is not None}
    first = dict(at)
    evidence = {}

    def clear(h, size, but=None):
        return not any(b < h + size and h < b + s for b, s in matched.items()
                       if b != but)

    def unplace(n):
        a = at.pop(n)
        del matched[a]
        PLACED_SYMS.pop((label, a), None)
        holder.pop(a, None)

    def put(n, h, size):
        matched[h] = size
        PLACED_SYMS[(label, h)] = n
        holder[h], at[n] = n, h

    def ordered(n, hits, ref):
        # (nearest to the addresses that anchor n's object, as the shape
        # placement chooses; else to where n was)
        anc = list(anchors_of(n)) or ([ref] if ref else [])
        return sorted(hits, key=lambda h: (
            h not in start_set, min(abs(h - a) for a in anc) if anc else h))

    # the placements a literal refutes leave their address (one placed at
    # the address its name gives is not identical there, and goes nowhere
    # else: the near pairing finds it at that address)
    homeless = []
    for n in sorted(our_lits):
        if n not in at or n in from_lib:
            continue
        st, why = verdict(n, at[n])
        if st == "refuted":
            evidence[n] = why
            if os.environ.get("PROGRESS_SHAPE_LOG"):
                print("    literal refutes", n, hex(at[n]), why,
                      file=sys.stderr)
            unplace(n)
            if n not in placed:
                homeless.append(n)
    # ... and those the shape placement left with no address try too (not
    # a second copy of a function placed already: an inline function is a
    # COMDAT in every object that uses it, and the shipped link kept one.
    # The names the compiler makes per object, `_$E12`, are each their
    # own function.)
    held = {n.split(":", 1)[-1] for n in at}
    homeless += sorted(
        n for n in our_lits if n not in at and n not in from_lib and
        n not in placed and n not in homeless and not (
            n.split(":", 1)[-1] in held and
            not re.match(r"_?\$E\d|\?\?__[EF]", n.split(":", 1)[-1])))
    bumped = []          # displaced: their literals said nothing there
    bare = {n: n.split(":", 1)[-1] for n in our_lits}
    by_hit = {}
    for n in our_lits:
        for h in all_hits.get(n, ()):
            by_hit.setdefault(h, []).append(n)

    def contested(n, h, held_now):
        """Another function of ours with no address, not a copy of n or
        of a function placed already, that names a literal at each offset
        where n does, and whose literals agree at h too: the literals do
        not say which of the two h is. (ServerButeMgr's
        GetSecurityCameraInt and GetSecurityCameraFloat both pass
        "SecurityCamera"; the call they make tells them apart, and the
        shape pass reads that.)

        A rival from another object does not contest h when n's object
        lies strictly nearer to h than the rival's: objects are linked
        whole, so h is the copy beside n's own anchored functions. (The
        global initializer of one interface holder, the same 61 bytes in
        three objects of server.dll, 0x1002ddab, 0x10031c98 and
        0x1004648d, each beside its object's other initializers.) Two
        functions of one object are as near as each other: the
        literals still do not say."""
        offs = {off for off, _b in our_lits[n]}
        rivals = [m for m in by_hit.get(h, ())
                  if m != n and m not in at and m not in placed and
                  bare[m] != bare[n] and bare[m] not in held_now and
                  offs <= {off for off, _b in our_lits[m]} and
                  verdict(m, h)[0] == "ok"]
        if not rivals:
            return False

        def dist(k):
            anc = list(anchors_of(k))
            return min(abs(h - a) for a in anc) if anc else None
        dn = dist(n)
        if dn is None:
            return True
        return any(dist(m) is None or dist(m) <= dn or
                   _lib_of(m) == _lib_of(n) for m in rivals)

    for _round in range(16):
        moved = False
        held_now = {m.split(":", 1)[-1] for m in at}
        for n in list(homeless):
            ref = first.get(n)
            for h in ordered(n, all_hits.get(n, ()), ref):
                if verdict(n, h)[0] != "ok" or \
                        contested(n, h, held_now):
                    continue
                size = size_at(n, h)
                hn = holder.get(h)
                if hn is None:
                    if not clear(h, size):
                        continue
                elif hn in placed or hn in from_lib or hn in opaque or \
                        verdict(hn, h)[0] != "unknown" or \
                        not clear(h, size, h):
                    continue
                else:
                    unplace(hn)
                    bumped.append(hn)
                put(n, h, size)
                homeless.remove(n)
                moved = True
                break
        for n in list(bumped):
            ref = first.get(n)
            for h in ordered(n, all_hits.get(n, ()), ref):
                size = size_at(n, h)
                if h in holder or not clear(h, size) or \
                        verdict(n, h)[0] == "refuted":
                    continue
                put(n, h, size)
                bumped.remove(n)
                moved = True
                break
        if not moved:
            break
    LITERAL_OK[label] = {n: at[n] for n in our_lits if n in at and
                         verdict(n, at[n])[0] == "ok"}
    # (what a literal refuted and no hit takes: identical nowhere, for the
    # near pairing)
    nowhere = {n for n in evidence if n not in at}
    for n in sorted(set(first) | set(at)):
        if first.get(n) != at.get(n) and (n in our_lits or n in first):
            LITERAL_MOVED.append((label, n, first.get(n), at.get(n),
                                  evidence.get(n)))
    rows = [r for r in LITERAL_MOVED if r[0] == label]
    if rows:
        print(f"  {label}: placements their literals moved or refuted: "
              f"{sum(1 for r in rows if r[2] is not None and r[3] is not None)}"
              f" moved, {sum(1 for r in rows if r[3] is None)} placed "
              f"nowhere, {sum(1 for r in rows if r[2] is None)} placed "
              f"where none was", file=sys.stderr)
        if os.environ.get("PROGRESS_SHAPE_LOG"):
            for r in rows:
                print(f"    {r[1]} {'-' if r[2] is None else hex(r[2])} -> "
                      f"{'-' if r[3] is None else hex(r[3])}"
                      + (f" ({r[4][1]!r} where {r[4][2]!r})" if r[4] else ""),
                      file=sys.stderr)
    return nowhere


def _ours_at(funcs, from_lib, layout, ope):
    """{function: its address in our linked image}, from the map. A body
    /OPT:ICF folded into another object's identical one (the map lists the
    name under that object), or a COMDAT another object's copy stands for:
    that address, provided our image's bytes there are this copy's, so its
    relocations hold."""
    by_sym = {}
    for (mod, sym), a in layout.items():
        by_sym.setdefault(sym, set()).add(a)
    ours_at = {}
    for n in funcs:
        if n in from_lib or ":" not in n:
            continue
        mod, sym = n.split(":", 1)
        a = layout.get((mod.lower(), sym))
        if a is None and len(by_sym.get(sym, ())) == 1:
            a = next(iter(by_sym[sym]))
            code, mask = funcs[n]
            o = ope.va2off(a)
            if o is None or o + len(code) > len(ope.d) or any(
                    i not in mask and ope.d[o + i] != code[i]
                    for i in range(len(code))):
                a = None
        if a is not None:
            ours_at[n] = a
    return ours_at


def _verify_shape_hits(tgt, label, matched, placed, funcs, from_lib, rkinds,
                       all_hits, mapfile, pe, text, tva, start_set=(),
                       again=False):
    """IDENTICAL BY SHAPE, CHECKED BY WHAT IT CALLS. A function placed by
    its masked bytes with more than one hit (a one-call forwarder, a
    GenRemoveAll's `push alloc; push 0; call SetSize2`) took one of its
    look-alikes by name order and object proximity: the masked comparison
    cannot tell `push; call con_Term` from `push; call dfree` (console.cpp's
    cc_TermState was credited identical at lithtech.exe 0x00479ee0, the
    operator delete, and as a false anchor left con_Term's address
    unresolvable for every caller). Where our image is linked, every
    relocated operand is resolved, and what it names can be compared
    through a mapping of our addresses to the shipped ones built from the
    functions placed without that ambiguity (one hit, or at the address
    their name gives): their own addresses and their relocated operands,
    a contradiction mapping nothing.

    Only stubs are checked -- fewer than 16 bytes the mask leaves, a
    calling convention around a call or two, the shapes that recur. (A
    longer look-alike is a template instance or a deleting destructor of
    one of the classes our source still has two views of, and the mapping
    then speaks for the view, not for which copy is which.) A stub one of
    whose operands maps elsewhere (ours calls con_Term, which maps to the
    shipped con_Term, where the shipped look-alike calls dfree) is
    REFUTED; a shipped operand that is merely another function of ours is
    not proof (two views, one shipped class). A refuted stub moves only to
    a hit where its operands all map (the nearest): free, held by a stub
    refuted there or only unmapped there, or held by a copy our link does
    not have. With no such hit it stays where it is: the evidence says
    the address is wrong, not which one is right (an initializer group
    whose globals our source declares in another order refutes every
    member and verifies none). A stub it took the address from goes to
    its nearest unrefuted hit, or nowhere -- that address was proven
    another's. A body our link folded into another object's
    identical one (the map lists it under that object) is checked at that
    address. Placements that check out join the mapping, and the pass
    repeats until nothing moves.

    It runs twice. The second time (`again`), after _verify_long_hits,
    the long look-alikes that pass proved join the mapping too. A stub
    can call a function that only the long pass places: Shogo's
    Object.lto has 127 `Default<Class>Constructor` stubs (`if (p) jmp
    <Class>::<Class>`), and the constructors they jump to recur in
    shape from class to class (SHOGO_Akuma's, SHOGO_Andra5's, ... store
    the same constants), so no constructor has one hit. Before the long
    pass, nothing maps what such a stub jumps to; the stubs kept the
    addresses that name order gave them, and the check of identical
    rows found them contradicted."""
    if not again:
        SHAPE_MOVED[:] = [r for r in SHAPE_MOVED if r[0] != label]
    our_img = built_image(tgt)
    layout = _our_layout(mapfile) if mapfile else None
    if not our_img or not layout:
        return
    ope = Pe(os.path.join(REPO, our_img))
    o_secs = [(sva, sva + vs) for sva, vs, _rp in ope.secs.values()]
    s_lo, s_hi = tva, tva + len(text)
    def dword(p, va):
        o = p.va2off(va)
        return struct.unpack_from("<I", p.d, o)[0] \
            if o is not None and o + 4 <= len(p.d) else None

    ours_at = _ours_at(funcs, from_lib, layout, ope)

    def operand(which, fa, off, kind):
        if which is pe and s_lo <= fa + off < s_hi - 3:
            v = struct.unpack_from("<I", text, fa + off - tva)[0]
        else:
            v = dword(which, fa + off)
        if v is None:
            return None
        if kind == 0x14:                    # REL32
            r = (fa + off + 4 + v) & 0xFFFFFFFF
        elif kind == 0x06:                  # DIR32
            r = v
        elif kind == 0x07:                  # DIR32NB, an RVA
            r = (v + which.base) & 0xFFFFFFFF
        else:
            return None
        # (an unresolved symbol of a /FORCE link is the image base: unknown)
        if which is ope and not any(lo <= r < hi for lo, hi in o_secs):
            return None
        return r

    def relocs(n):
        code = funcs[n][0]
        end = len(code)
        return [(o, k) for o, k in sorted(rkinds.get(n, {}).items())
                if o + 4 <= end]

    at = {}
    for (lb, a), n in PLACED_SYMS.items():
        if lb == label and a in matched and n in ours_at:
            at[n] = a
    # (a stub: under 16 bytes the mask leaves -- the shape is then little
    # more than a calling convention around its call, and recurs; a longer
    # look-alike is a template instance or a view's member, whose copies
    # are another question)
    def stub(n):
        return len(funcs[n][0].rstrip(b"\x90\xcc")) - len(funcs[n][1]) < 16

    ambiguous = {n for n in at if n not in placed and relocs(n) and
                 len(all_hits.get(n, ())) > 1 and stub(n)}
    # (the second run: what the long pass proved, and the stubs the first
    # run checked out, prove the mapping; the rest of the stubs are
    # looked at again)
    long_ok = LONG_OK.get(label, set()) if again else set()
    shape_ok0 = SHAPE_OK.get(label, set()) if again else set()
    ambiguous -= shape_ok0
    SHAPE_OK[label] = set(shape_ok0)
    if not ambiguous:
        return
    o_imp, s_imp = {}, {}
    for p, out in ((ope, o_imp), (pe, s_imp)):
        dup = set()
        for slot, nm in p.imports().items():
            if not nm or nm.endswith("…") or nm.endswith("!None"):
                continue
            if nm in out:
                dup.add(nm)
            out[nm] = slot
        for nm in dup:
            out.pop(nm)

    outside = _outside_test(mapfile)

    def mapping(proven):
        fwd, rev = {}, {}
        for n in proven:
            oa, sa = ours_at[n], at[n]
            pairs = [(oa, sa)]
            for off, kind in relocs(n):
                ov, sv = operand(ope, oa, off, kind), operand(pe, sa, off, kind)
                if ov is not None and sv is not None and \
                        not outside(n, off, ov):
                    pairs.append((ov, sv))
            for ov, sv in pairs:
                fwd.setdefault(ov, set()).add(sv)
                rev.setdefault(sv, set()).add(ov)
        for nm, slot in o_imp.items():
            if nm in s_imp:
                fwd.setdefault(slot, set()).add(s_imp[nm])
                rev.setdefault(s_imp[nm], set()).add(slot)
        m = {o: next(iter(ss)) for o, ss in fwd.items()
             if len(ss) == 1 and len(rev[next(iter(ss))]) == 1}
        return m, set(m.values())

    def cstring(which, va):
        """The C string at va in an image's initialised data: at least four
        printable characters and their terminator, else None."""
        if which is pe and s_lo <= va < s_hi:
            return None
        o = which.va2off(va)
        if o is None:
            return None
        end = which.d.find(b"\0", o, o + 512)
        if end < o + 4:
            return None
        t = which.d[o:end]
        if any(c < 0x20 and c not in (9, 10, 13) or c > 0x7e for c in t):
            return None
        return bytes(t)

    def state(n, sa, m, seen_s):
        oa, res = ours_at[n], "ok"
        for off, kind in relocs(n):
            ov, sv = operand(ope, oa, off, kind), operand(pe, sa, off, kind)
            if ov is None or sv is None or outside(n, off, ov):
                # (an array's end is no evidence against a placement
                # either: see _outside_test)
                res = "unmapped"
            elif ov in m:
                if m[ov] != sv:
                    return "refuted"
            elif kind == 0x06 and cstring(ope, ov) is not None and \
                    cstring(pe, sv) is not None:
                # a string literal is its own evidence: the stub that
                # passes "ERROR! LTDirectMusic not Initialized (%s)" is not
                # the look-alike that passes another format, and is the
                # one that passes the same (the linker pools them, so no
                # function placed without ambiguity need name it too)
                if cstring(ope, ov) != cstring(pe, sv) and not _build_path(
                        cstring(ope, ov), cstring(pe, sv)):
                    return "refuted"
                if cstring(ope, ov) != cstring(pe, sv):
                    res = "unmapped"
            else:
                # (the shipped operand being some other function or table
                # of ours is not proof here: one shipped class our source
                # still has two views of, one vtable each, says nothing
                # about which look-alike this is)
                res = "unmapped"
        return res

    def why(n, sa, m, seen_s):
        oa = ours_at[n]
        for off, kind in relocs(n):
            ov, sv = operand(ope, oa, off, kind), operand(pe, sa, off, kind)
            if ov is not None and outside(n, off, ov):
                continue
            if ov is not None and sv is not None and ov in m and m[ov] != sv:
                return (hex(off), hex(ov), hex(m.get(ov, 0)), hex(sv))
            if ov is not None and sv is not None and ov not in m and \
                    kind == 0x06 and cstring(ope, ov) is not None and \
                    cstring(pe, sv) is not None and \
                    cstring(ope, ov) != cstring(pe, sv) and \
                    not _build_path(cstring(ope, ov), cstring(pe, sv)):
                return (hex(off), cstring(ope, ov), cstring(pe, sv))

    holder = {a: n for n, a in at.items()}
    first = dict(at)       # where the shape placement put each
    good, homeless = set(), []

    def unplace(n):
        sa = at.pop(n)
        del matched[sa]
        PLACED_SYMS.pop((label, sa), None)
        holder.pop(sa, None)
        homeless.append(n)

    def unlinked_at(h):
        """h holds (exactly, at its start) a copy our link does not have:
        a COMDAT duplicate another object's copy stands in for in our
        image, or one /OPT:ICF folded away."""
        hn = PLACED_SYMS.get((label, h))
        return hn is not None and hn not in from_lib and \
            hn not in ours_at and hn not in placed

    def pick(n, m, seen_s, own):
        """n's best hit: free, or held by an ambiguous placement not yet
        checked out that is refuted there (or merely unmapped where n's
        operands all map); one whose operands all map first, then the
        nearest to where the shape placement put it. From `own` (n's
        refuted address) only a hit whose operands all map."""
        best = None
        size = len(funcs[n][0])
        for h in all_hits.get(n, ()):
            if h == own:
                continue
            hs = state(n, h, m, seen_s)
            if hs == "refuted" or (own is not None and hs != "ok"):
                continue
            hn = holder.get(h)
            if hn is not None:
                if hn in good or hn not in ambiguous:
                    continue
                hns = state(hn, h, m, seen_s)
                if hns != "refuted" and not (hs == "ok" and hns != "ok"):
                    continue
            elif hs == "ok" and h in matched and unlinked_at(h):
                pass
            elif any(b < h + size and h < b + s for b, s in matched.items()
                     if b != own):
                continue
            key = (hs != "ok", abs(h - first.get(n, h)))
            if best is None or key < best[0]:
                best = (key, h)
        return None if best is None else best[1]

    def put(n, h):
        hn = holder.get(h)
        if hn is not None:
            unplace(hn)
        elif h in matched:
            # a copy our link does not have: nothing of our image is
            # there, and what n's operands name says n is
            SHAPE_MOVED.append((label, PLACED_SYMS.pop((label, h)), h, None))
            del matched[h]
        matched[h] = len(funcs[n][0])
        PLACED_SYMS[(label, h)] = n
        holder[h], at[n] = n, h

    # A stub the shape placement left with no address at all (every one of
    # its look-alikes taken first, by name order) is not refuted, only
    # crowded out: an address the moves free is its own if every operand
    # maps there. findobj.obj's FindObjectServer (`push id; call
    # sm_FindObject`) lost lithtech.exe 0x0042a2b0 to GetStringData, and
    # when GetStringData was refuted off it the address stayed empty.
    taken = {n for (lb, _a), n in PLACED_SYMS.items() if lb == label}
    waiting = sorted(n for n in ours_at if n not in at and n not in placed
                     and n not in taken and relocs(n) and
                     len(all_hits.get(n, ())) > 1 and stub(n))
    late = []
    stuck = set()
    for _round in range(16):
        m, seen_s = mapping([n for n in at if n in good or n in long_ok or n in shape_ok0 or (
            n not in ambiguous and (n in placed or len(all_hits.get(n, ())) <= 1))])
        moved = False
        for n in sorted(ambiguous):
            if n not in at or n in good or n in stuck:
                continue
            st = state(n, at[n], m, seen_s)
            if st == "ok":
                good.add(n)
                moved = True
            elif st == "refuted":
                # it moves only where its operands all map: refuted with
                # nowhere proven to go, it stays (the evidence says this
                # address is wrong, not which one is right)
                sa = at[n]
                h = pick(n, m, seen_s, sa)
                if h is None:
                    stuck.add(n)
                    continue
                if os.environ.get("PROGRESS_SHAPE_LOG"):
                    print("    refuted", n, hex(sa), why(n, sa, m, seen_s),
                          "->", hex(h), file=sys.stderr)
                del at[n]
                del matched[sa]
                PLACED_SYMS.pop((label, sa), None)
                holder.pop(sa, None)
                put(n, h)
                moved = True
        # what a verified placement took an address from goes to its best
        # unrefuted hit, or nowhere: that address was proven another's
        for n in list(homeless):
            h = pick(n, m, seen_s, None)
            if h is None:
                continue
            homeless.remove(n)
            put(n, h)
            moved = True
        for n in list(waiting):
            # (a free hit only, where every operand maps: it displaces
            # nothing, and its shape alone proved nothing)
            h = pick(n, m, seen_s, -1)
            if h is None or h in holder or h in matched:
                continue
            waiting.remove(n)
            ambiguous.add(n)
            good.add(n)
            late.append(n)
            put(n, h)
            moved = True
        if not moved:
            break
    # A stub the content pass left without an address is still some
    # shipped look-alike. That pass hands a shape's hits out in name order
    # and drops the function left over (five `push arg; push <operand>;
    # call` stubs, four shipped addresses free at its turn), and a refuted
    # placement that moved here left its own address empty. Such a stub
    # takes the one free hit where its operands all map -- the string it
    # passes among them -- provided no other function of ours fits there
    # too: two that both check out say nothing about which.
    took = 0
    m, seen_s = mapping([n for n in at if n in good or n in long_ok or n in shape_ok0 or (
        n not in ambiguous and (n in placed or len(all_hits.get(n, ())) <= 1))])
    held = set(at) | {n for (lb, _a), n in PLACED_SYMS.items() if lb == label}
    held_names = {n.split(":", 1)[-1] for n in held}
    fits = {}
    for n in sorted(funcs):
        if n not in ours_at or n in held or n in from_lib or n in placed \
                or n.split(":", 1)[-1] in held_names or not relocs(n) or \
                len(funcs[n][0].rstrip(b"\x90\xcc")) - len(funcs[n][1]) >= 16:
            continue
        size = len(funcs[n][0])
        free = [h for h in all_hits.get(n, ())
                if h in start_set and h not in holder and not any(
                    b < h + size and h < b + s2 for b, s2 in matched.items())
                and state(n, h, m, seen_s) == "ok"]
        if len(free) == 1:
            fits.setdefault(free[0], []).append(n)
    for sa, ns in sorted(fits.items()):
        if len({ours_at[n] for n in ns}) != 1:
            continue
        put(ns[0], sa)
        good.add(ns[0])
        took += 1
        if os.environ.get("PROGRESS_SHAPE_LOG"):
            print("    free", hex(sa), "taken by", ns[0], file=sys.stderr)
    SHAPE_OK[label] = {n for n in good if n in at} | {n for n in shape_ok0 if n in at}
    for n in sorted(first):
        if at.get(n) != first[n]:
            SHAPE_MOVED.append((label, n, first[n], at.get(n)))
    for n in late:
        SHAPE_MOVED.append((label, n, None, at.get(n)))
    rows = [r for r in SHAPE_MOVED if r[0] == label]
    if rows:
        print(f"  {label}: shape placements their operands refuted: "
              f"{sum(1 for r in rows if r[3] is not None)} moved, "
              f"{sum(1 for r in rows if r[3] is None)} placed nowhere"
              + (f", {took} free address(es) taken by the stub whose "
                 f"operands map there" if took else ""),
              file=sys.stderr)
        if os.environ.get("PROGRESS_SHAPE_LOG"):
            for r in rows:
                print(f"    {r[1]} {'-' if r[2] is None else hex(r[2])} -> "
                      f"{'-' if r[3] is None else hex(r[3])}", file=sys.stderr)


LONG_MOVED = []        # (label, symbol, from, to or None), for the report
LONG_OK = {}           # label -> the functions their relocations chose
CROWDED = {}           # label -> {function: its first hit}, the functions
                       # the exact placement left with no hit


def _map_symbols(mapfile):
    """[(address, symbol)] of our .map's public symbols, sorted."""
    out = []
    for line in open(os.path.join(REPO, mapfile), errors="replace"):
        p = line.split()
        if len(p) >= 4 and re.fullmatch(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{8}", p[0]) \
                and re.fullmatch(r"[0-9a-fA-F]{8}", p[2]):
            out.append((int(p[2], 16), p[1]))
    out.sort()
    return out


def _outside_test(mapfile):
    """outside(n, off, ov): ov, the operand of n's relocation at off, is
    the end of the symbol that relocation names (`&t[n]`, the end of a
    loop), which is where the next global of our link starts. That address
    can be another global in one image and not in the other, so it is no
    evidence for a mapping of our addresses to the shipped ones: the end
    of cmap.cpp's g_VonLines is g_CmapBuildings in our link and 0x7d0a20
    in the shipped image, and it refuted the stub that sets
    g_CmapBuildings. It is no evidence against a placement either: the
    passes read it as unknown. The end of STLport's prime list
    (`__stl_prime_list + 28`, in each hashtable's resize and
    _M_initialize_buckets) is a float constant of our link, which the
    mapping has from that constant's own uses, and it refuted every hit of
    Tron 2.0 Object.lto's ten hashtable members."""
    syms = _map_symbols(mapfile) if mapfile else []
    addr = [a for a, _s in syms]
    at = {}
    for a, sy in syms:
        at.setdefault(sy, a)

    def outside(n, off, ov):
        # only the address just after the symbol, where the next global of
        # our link starts: an offset further out names the same thing in
        # both images often enough to be evidence (DrawViewLine's tables)
        b = at.get(RELOC_TARGETS.get(n, {}).get(off, (None, 0))[0])
        if b is None:
            return False
        j = bisect.bisect_right(addr, b)
        return j < len(addr) and ov == addr[j]
    return outside


def _verify_long_hits(tgt, label, matched, placed, funcs, from_lib, rkinds,
                      all_hits, mapfile, pe, text, tva, start_set=()):
    """IDENTICAL BY SHAPE, CHOSEN BY WHAT ITS RELOCATIONS NAME. Some long
    functions have the same masked bytes at several addresses: they are
    different only in their relocated operands. Object.lto has seven
    371-byte `_Rb_tree::insert_unique` copies, one for each map type, and
    each one calls the `_M_create_node` of its own type. It has 24
    79-byte constructor thunks (`Default<Class>Constructor`), and each one
    calls the constructor of its base and stores the vtables of its own
    class. The masked comparison sees one shape, and name order chose the
    address: Tron 2.0's DefaultAIVolumeStairsConstructor was identical at
    0x101553d0, which calls ClientLightFX's constructor, not AIVolume's.
    (_verify_shape_hits does this for the stubs, under 16 bytes the mask
    leaves.)

    Where our image is linked, each operand is resolved. A mapping of our
    addresses to the shipped addresses comes from the functions placed
    without that ambiguity (one hit, the address their name gives, or a
    stub whose operands checked out): their own addresses, their relocated
    operands, and the import slots. One of our addresses with two shipped
    addresses, or the reverse, maps nothing. At a hit, an operand of ours
    that maps to a different shipped address REFUTES the hit. A string
    literal with different content refutes it. A vtable of ours (??_7)
    refutes it when a slot of ours maps to a function other than the one
    in the same slot of the shipped table; a slot that maps to the same
    function is evidence for it. A slot nothing maps refutes it when our
    function there is a short body with no relocation and the shipped
    slot's bytes are other (AIVolume::GetVolumeType returns 4 for Stairs, 8
    for Ledge). An address of ours that our link's /OPT:ICF gave to several
    functions is unknown. Anything else (an operand nothing maps) says
    nothing.

    The copies of one COMDAT (the same symbol in several objects) are one
    function. Each function takes one hit where no operand refutes it, and
    each hit goes to one function: a matching, in which a function with
    fewer such hits goes first, and a hit where operands agree, then an
    enumerated start, then the nearest to where it was. A function whose
    only unrefuted hit is one address is proven there and joins the
    mapping; the pass repeats until nothing more is proven. Chosen hits
    that overlap (a byte run inside another function, or a function
    longer than its row) are not both kept: the shorter function's hit is
    banned for it, and the matching runs again. One left
    with no hit, whose bytes and relocation targets are those of one that
    got a hit, is folded onto it (/OPT:ICF), not refuted. A function
    that every hit refutes is identical NOWHERE: the same bytes name other
    things (returned, so the near pairing sees it), as are the copies of
    it. Nothing becomes identical here that the masked bytes do not match.

    Returns (the functions identical nowhere, the hits no function took)."""
    LONG_MOVED[:] = [r for r in LONG_MOVED if r[0] != label]
    LONG_OK[label] = set()
    outside = _outside_test(mapfile)
    our_img = built_image(tgt)
    layout = _our_layout(mapfile) if mapfile else None
    if not our_img or not layout:
        return set(), set()
    ope = Pe(os.path.join(REPO, our_img))
    o_secs = [(sva, sva + vs) for sva, vs, _rp in ope.secs.values()]
    otva, otvs, _otrp = ope.secs[".text"]
    s_lo, s_hi = tva, tva + len(text)

    def dword(p, va):
        if p is pe and s_lo <= va < s_hi - 3:
            return struct.unpack_from("<I", text, va - tva)[0]
        o = p.va2off(va)
        return struct.unpack_from("<I", p.d, o)[0] \
            if o is not None and o + 4 <= len(p.d) else None

    ours_at = _ours_at(funcs, from_lib, layout, ope)

    def operand(which, fa, off, kind, n=None):
        v = dword(which, fa + off)
        if v is None:
            return None
        if kind == 0x14:                    # REL32
            r = (fa + off + 4 + v) & 0xFFFFFFFF
        elif kind == 0x06:                  # DIR32
            r = v
        elif kind == 0x07:                  # DIR32NB, an RVA
            r = (v + which.base) & 0xFFFFFFFF
        else:
            return None
        # (an unresolved symbol of a /FORCE link is the image base: unknown)
        if which is ope and not any(lo <= r < hi for lo, hi in o_secs):
            return None
        # (one of our addresses that our link's /OPT:ICF gave to several
        # functions is no one function. A call of n's names one, though:
        # (the address, the symbol) is the key, which the calls of that
        # symbol in the proven functions map. Tron 2.0 CShell.dll: our
        # ??1ACTIVATETYPE is ??1CSnowFXParticleMgr's address; the three
        # functions of CActivateTypeMgr that call it prove it at
        # 0x1016ef40, and ??_GACTIVATETYPE then calls it there, not at
        # 0x1010ff90, a destructor of several FX classes.)
        if which is ope and r in folded:
            sym = RELOC_TARGETS.get(n, {}).get(off, (None,))[0] \
                if n is not None and kind == 0x14 else None
            return (r, sym) if sym else None
        return r

    def relocs(n):
        end = len(funcs[n][0])
        return [(o, k) for o, k in sorted(rkinds.get(n, {}).items())
                if o + 4 <= end]

    def long_(n):
        return len(funcs[n][0].rstrip(b"\x90\xcc")) - len(funcs[n][1]) >= 16

    at = {}
    for (lb, a), n in PLACED_SYMS.items():
        if lb == label and a in matched:
            at[n] = a
    ambiguous = {n for n in at if n in ours_at and n not in placed and
                 n not in from_lib and relocs(n) and long_(n) and
                 len(all_hits.get(n, ())) > 1}
    # A look-alike that the exact placement crowded out (each hit taken
    # first, in name order) is one of the shapes too, and is in the
    # matching: where a placement that took its address is refuted, it can
    # be the one that fits. Without it, the address of a COMDAT copy that
    # our link does not keep, given to a displaced function of our link
    # that is then refuted there, stayed empty: Tron 2.0's CShell.dll
    # 0x1009c7a0, the ??_G whose ??1 is at 0x1009c890. And the ??_G of
    # CDisc, which calls the ??1 at Object.lto 0x100373d0, was never
    # placed at 0x100373b0.
    held = {n for (lb, _a), n in PLACED_SYMS.items() if lb == label}
    crowded = {n: h for n, h in CROWDED.get(label, {}).items()
               if n not in held and n in ours_at and n not in placed and
               n not in from_lib and relocs(n) and long_(n) and
               len(all_hits.get(n, ())) > 1}
    ambiguous |= set(crowded)
    if not ambiguous:
        return set(), set()
    # the functions that prove the mapping: placed without a choice
    shape_ok = SHAPE_OK.get(label, set())
    base = [n for n in at if n in ours_at and n not in ambiguous and (
        n in placed or n in shape_ok or len(all_hits.get(n, ())) <= 1)]

    o_imp, s_imp = {}, {}
    for p, out in ((ope, o_imp), (pe, s_imp)):
        dup = set()
        for slot, nm in p.imports().items():
            if not nm or nm.endswith("…") or nm.endswith("!None"):
                continue
            if nm in out:
                dup.add(nm)
            out[nm] = slot
        for nm in dup:
            out.pop(nm)

    def mapping(proven):
        fwd, rev = {}, {}
        for n in proven:
            oa, sa = ours_at[n], at[n]
            pairs = [] if oa in folded else [(oa, sa)]
            for off, kind in relocs(n):
                ov, sv = ours(n, oa, off, kind), operand(pe, sa, off, kind)
                if ov is not None and sv is not None:
                    pairs.append((ov, sv))
            for ov, sv in pairs:
                fwd.setdefault(ov, set()).add(sv)
                rev.setdefault(sv, set()).add(ov)
        for nm, slot in o_imp.items():
            if nm in s_imp:
                fwd.setdefault(slot, set()).add(s_imp[nm])
                rev.setdefault(s_imp[nm], set()).add(slot)

        def one(ovs):
            # (the symbols our link folded at one address are one of ours)
            return len({o[0] if isinstance(o, tuple) else o
                        for o in ovs}) == 1
        return {o: next(iter(ss)) for o, ss in fwd.items()
                if len(ss) == 1 and one(rev[next(iter(ss))])}

    syms = _map_symbols(mapfile)
    saddr = [a for a, _s in syms]
    # Our link folds identical functions too (/OPT:ICF, with /OPT:REF):
    # Object.lto's ~LTObjRefNotifier is ~LineSystem::SystemEntry's address
    # in our image, and a separate function in the shipped one. An operand
    # that names such an address, or a function placed there, proves
    # nothing about which shipped function it is.
    names_at = {}
    for a, sym in syms:
        if otva <= a < otva + otvs:
            names_at.setdefault(a, set()).add(sym)
    folded = {a for a, ns in names_at.items() if len(ns) > 1}
    # our short functions with no relocation, by address (where our link
    # folded several, they are the same bytes)
    plain = {}
    for n, oa in ours_at.items():
        code = funcs[n][0].rstrip(b"\x90\xcc")
        if not rkinds.get(n) and 0 < len(code) <= 16:
            plain[oa] = bytes(code)
    vtab_slots = {}            # our vtable's address -> its slot count
    for i, (a, s) in enumerate(syms):
        if s.startswith("??_7"):
            end = syms[i + 1][0] if i + 1 < len(syms) else a + 4 * 256
            vtab_slots[a] = min((end - a) // 4, 1024)

    def cstring(which, va):
        if which is pe and s_lo <= va < s_hi:
            return None
        o = which.va2off(va)
        if o is None:
            return None
        end = which.d.find(b"\0", o, o + 512)
        if end < o + 4:
            return None
        t = which.d[o:end]
        if any(c < 0x20 and c not in (9, 10, 13) or c > 0x7e for c in t):
            return None
        return bytes(t)

    _vt, _cs, _ops = {}, {}, {}

    def vtable(ov, sv, m):
        """'ok', 'refuted' or None: our vtable at ov against the shipped
        table at sv, slot by slot, through the mapping."""
        if (ov, sv) not in _vt:
            k = vtab_slots.get(ov)
            slots, bad = [], False
            for i in range(k or 0):
                od, sd = dword(ope, ov + 4 * i), dword(pe, sv + 4 * i)
                if od is None or sd is None or not otva <= od < otva + otvs:
                    break
                slots.append((od, sd))
                # a slot whose function nothing maps: when ours is one
                # short body with no relocation (`mov eax, 7; ret`, the
                # GetType of one class), the shipped slot's bytes are that
                # body, or the slot is another class's function
                body = plain.get(od)
                if body is not None and s_lo <= sd and \
                        sd + len(body) <= s_hi and \
                        bytes(text[sd - tva:sd - tva + len(body)]) != body:
                    bad = True
            _vt[(ov, sv)] = (k, slots, bad)
        k, slots, bad = _vt[(ov, sv)]
        if not k:
            return None
        res = None
        for od, sd in slots:
            if od in m:
                if m[od] != sd:
                    return "refuted"
                res = "ok"
        return "refuted" if bad else res

    def same_string(ov, sv):
        """True or False when both are strings, else None."""
        if (ov, sv) not in _cs:
            a, b = cstring(ope, ov), cstring(pe, sv)
            # (two build trees' paths of one source file say nothing)
            _cs[(ov, sv)] = None if a is None or b is None or \
                _build_path(a, b) else a == b
        return _cs[(ov, sv)]

    def ours(n, oa, off, kind):
        # (an array's end is no evidence against a placement either, only
        # unknown: it is where our link's next global starts, which the
        # mapping can have from that global's own uses)
        ov = operand(ope, oa, off, kind, n)
        return None if isinstance(ov, int) and outside(n, off, ov) else ov

    def operands(n, sa):
        if (n, sa) not in _ops:
            oa = ours_at[n]
            _ops[(n, sa)] = [(kind, ours(n, oa, off, kind),
                              operand(pe, sa, off, kind))
                             for off, kind in relocs(n)]
        return _ops[(n, sa)]

    def state(n, sa, m):
        """('ok' | 'unmapped' | 'refuted', how many operands agree)."""
        ok, unknown = 0, False
        for kind, ov, sv in operands(n, sa):
            if ov is None or sv is None:
                unknown = True
                continue
            if ov in m:
                if m[ov] != sv:
                    return "refuted", ok
                ok += 1
                continue
            if kind == 0x06:
                v = vtable(ov, sv, m)
                if v == "refuted":
                    return "refuted", ok
                if v == "ok":
                    ok += 1
                    continue
                same = same_string(ov, sv)
                if same is False:
                    return "refuted", ok
                if same:
                    ok += 1
                    continue
            unknown = True
        return ("unmapped" if unknown or not ok else "ok"), ok

    def why(n, sa, m):
        """The first operand that refutes n at sa: (offset, ours, what it
        maps to, the shipped operand), or None."""
        oa = ours_at[n]
        for off, kind in relocs(n):
            ov, sv = ours(n, oa, off, kind), operand(pe, sa, off, kind)
            if ov is None or sv is None:
                continue
            if (ov in m and m[ov] != sv) or (ov not in m and kind == 0x06 and (
                    vtable(ov, sv, m) == "refuted" or (
                        cstring(ope, ov) is not None and
                        cstring(pe, sv) is not None and
                        cstring(ope, ov) != cstring(pe, sv) and
                        not _build_path(cstring(ope, ov),
                                        cstring(pe, sv))))):
                oa_ = ov[0] if isinstance(ov, tuple) else ov
                j = bisect.bisect_right(saddr, oa_) - 1
                return (hex(off), syms[j][1] if j >= 0 else "?",
                        hex(oa_ - syms[j][0]) if j >= 0 else "",
                        hex(m.get(ov, 0)), hex(sv))
        return None

    first = {n: at[n] if n in at else crowded[n] for n in ambiguous}

    # A COMDAT that several objects carry is one function: one copy (the
    # one our link keeps) stands for the others. (Not the names that the
    # compiler makes for each object, `_$E12`, ??__E/??__F, and statics.)
    def key(n):
        sym = n.split(":", 1)[-1]
        return n if re.match(r"_?\$E|\?\?__[EF]", sym) or \
            re.search(r"@[^@]+\.obj$", sym) else sym
    groups = {}
    for n in sorted(ambiguous, key=lambda n: (
            (n.split(":", 1)[0].lower(), n.split(":", 1)[-1]) not in layout,
            n)):
        groups.setdefault(key(n), []).append(n)
    reps = sorted(ns[0] for ns in groups.values())
    for n in ambiguous:
        if n in crowded:
            continue
        sa = at.pop(n)
        del matched[sa]
        PLACED_SYMS.pop((label, sa), None)

    def size(n):
        return len(funcs[n][0])

    fixed = sorted(matched)          # (what the matching cannot move)
    longest = max(matched.values(), default=0)

    def usable(n, h):
        """h free of what is placed without a choice (a copy our link does
        not have counts as free). Placements made after this pass began
        are checked too, as they go into `matched`."""
        if len(matched) != len(fixed):
            return usable_slow(n, h)
        lo = bisect.bisect_left(fixed, h - longest)
        hi = bisect.bisect_left(fixed, h + size(n))
        for b in fixed[lo:hi]:
            sz = matched[b]
            if b < h + size(n) and h < b + sz:
                hn = PLACED_SYMS.get((label, b))
                if b == h and hn is not None and hn not in from_lib and \
                        hn not in ours_at and hn not in placed:
                    continue
                return False
        return True

    def usable_slow(n, h):
        for b, sz in matched.items():
            if b < h + size(n) and h < b + sz:
                hn = PLACED_SYMS.get((label, b))
                if b == h and hn is not None and hn not in from_lib and \
                        hn not in ours_at and hn not in placed:
                    continue
                return False
        return True

    pick = {}
    good, nowhere = set(), set()
    good_at = {}       # proven: function -> (the copy, its hit)
    choice = {}
    banned = set()     # (function, hit): the hit overlaps a chosen one
    for _fix in range(8):
        for _round in range(16):
            m = mapping(base + sorted(good_at[g][0] for g in good))
            # each function's hits where no operand refutes it, those whose
            # operands agree first, then the most operands that agree, then
            # an enumerated start, then the nearest to where it was
            edges = {}
            for n in reps:
                # (any copy's hits: one object's copy can have compiled to
                # other bytes; at a hit, the longest copy that is there)
                ss = {}
                for c in groups[key(n)]:
                    for h in all_hits.get(c, ()):
                        if (n, h) in banned:
                            continue
                        if h not in ss or size(c) > size(pick[(n, h)]):
                            pick[(n, h)] = c
                            ss[h] = None
                for h in ss:
                    ss[h] = state(pick[(n, h)], h, m)
                edges[n] = sorted(
                    (h for h, (st, _k) in ss.items()
                     if st != "refuted" and usable(pick[(n, h)], h)),
                    key=lambda h: (ss[h][0] != "ok", -ss[h][1],
                                   h not in start_set, abs(h - first[n])))
            # one function for each address (a bipartite matching, by
            # augmenting paths): a function that fits at one address only gets
            # it, and one whose operands agree goes before one that only fits
            owner = {}

            def augment(n, seen):
                for h in edges[n]:
                    if h in seen:
                        continue
                    seen.add(h)
                    if h not in owner or augment(owner[h], seen):
                        owner[h] = n
                        return True
                return False
            lim = sys.getrecursionlimit()
            sys.setrecursionlimit(max(lim, 4 * len(reps) + 1000))
            for n in sorted(reps, key=lambda n: (len(edges[n]), n)):
                augment(n, set())
            sys.setrecursionlimit(lim)
            choice = {n: h for h, n in owner.items()}
            owner_last = dict(owner)
            # (a function proven before that the evidence since moves or
            # leaves with no hit is proven no more: a proof can take an
            # address of ours from the mapping, where two hits now map it)
            dropped = [g for g in good if choice.get(g) != good_at[g][1]]
            for g in dropped:
                good.discard(g)
                at.pop(good_at.pop(g)[0], None)
            # proven: the only address where nothing refutes it
            new = {n for n in reps if len(edges[n]) == 1 and
                   choice.get(n) == edges[n][0]} - good
            if not new and not dropped:
                break
            good |= new
            for n in new:
                good_at[n] = (pick[(n, choice[n])], choice[n])
                at[pick[(n, choice[n])]] = choice[n]
        # Two chosen hits must not overlap (a hit inside another function,
        # or a function longer than its row): the longer one keeps its
        # hit, the other's is banned, and the matching runs again.
        taken_spans = []
        clash = False
        for n in sorted(choice, key=lambda n: (-size(pick[(n, choice[n])]),
                                               n)):
            h, z = choice[n], size(pick[(n, choice[n])])
            if any(b < h + z and h < e for b, e in taken_spans):
                banned.add((n, h))
                clash = True
                continue
            taken_spans.append((h, h + z))
        if not clash:
            break
        for g in [g for g in good if (g, choice.get(g)) in banned]:
            good.discard(g)
            at.pop(good_at.pop(g)[0], None)
    for g in [g for g in good if choice.get(g) != good_at[g][1]]:
        good.discard(g)
        at.pop(good_at.pop(g)[0], None)
    for n in good:
        del at[good_at[n][0]]
    # A function the shipped link's /OPT:ICF folds into another of ours
    # (the same bytes, each relocation naming the same thing in our image)
    # needs no hit of its own: NOLF2's CLTClient::GetOccluderID and
    # CLTServer::GetOccluderID are one function at Lithtech.exe 0x472c70.
    # (Only when it has no hit of its own: where the shipped image keeps
    # such functions apart, as each object's `_$E13` in Tron 2.0's
    # SndDrv.dll, each takes its own.)
    def icf(n):
        code = funcs[n][0].rstrip(b"\x90\xcc")
        tg = tuple(ov for _k, ov, _sv in operands(n, first[n]))
        if None in tg:
            return None
        return (bytes(code), tuple(sorted(i for i in funcs[n][1]
                                          if i < len(code))), tg)
    chosen_icf = {}
    for n, h in choice.items():
        k = icf(pick[(n, h)])
        if k is not None:
            chosen_icf.setdefault(k, h)
    placed_copy = {}
    for n in sorted(reps, key=lambda n: (-size(pick[(n, choice[n])])
                                         if n in choice else 0, n)):
        h = choice.get(n)
        if h is None and icf(n) in chosen_icf:
            if os.environ.get("PROGRESS_SHAPE_LOG"):
                print("    folds", n, "onto", hex(chosen_icf[icf(n)]),
                      file=sys.stderr)
            continue
        if h is None and edges.get(n):
            # (hits where nothing refutes it, each taken by another: crowded
            # out, not identical nowhere; the join can still place it)
            continue
        if h is None or not usable(pick[(n, h)], h):
            nowhere.add(n)
            continue
        c = pick[(n, h)]
        placed_copy[n] = c
        if h in matched:
            # a copy our link does not have: nothing of our image is there
            LONG_MOVED.append((label, PLACED_SYMS.pop((label, h)), h, None))
            del matched[h]
        matched[h] = size(c)
        PLACED_SYMS[(label, h)] = c
        at[c] = h
        if os.environ.get("PROGRESS_SHAPE_LOG") and h != first[c]:
            print("    relocations move", c, hex(first[c]), "->", hex(h),
                  file=sys.stderr)
    # the other copies of a function: placed where it is, or nowhere
    for ns in groups.values():
        if ns[0] in nowhere:
            nowhere.update(ns[1:])
        c = placed_copy.get(ns[0])
        if os.environ.get("PROGRESS_SHAPE_LOG"):
            for n in ns:
                if n != c and n in first:
                    print("    a copy of", ns[0], "leaves", hex(first[n]),
                          "for", "-" if c is None else hex(at[c]),
                          file=sys.stderr)
    # PROGRESS_LONG_WHY=<hex address>: each function of ours whose bytes
    # match there, and what refutes it there
    if os.environ.get("PROGRESS_LONG_WHY"):
        m = mapping(base + sorted(good_at[g][0] for g in good))
        for w in os.environ["PROGRESS_LONG_WHY"].split(","):
            wa = int(w, 16)
            for n in sorted(ambiguous):
                if wa in all_hits.get(n, ()):
                    print("    at", hex(wa), n, state(n, wa, m),
                          why(n, wa, m), "usable" if usable(n, wa) else
                          [(hex(b), PLACED_SYMS.get((label, b)))
                           for b, sz in matched.items()
                           if b < wa + size(n) and wa < b + sz],
                          "taken by", owner_last.get(wa), file=sys.stderr)
    LONG_OK[label] = {pick[(n, choice[n])] for n in good
                      if placed_copy.get(n) is not None}
    if os.environ.get("PROGRESS_SHAPE_LOG"):
        m = mapping(base + sorted(good_at[g][0] for g in good))
        for n in sorted(nowhere):
            for h in all_hits.get(n, ())[:4]:
                print("    identical nowhere", n, hex(h),
                      why(n, h, m), file=sys.stderr)
    for n in reps:
        c = placed_copy.get(n)
        if c is None and n in crowded:
            continue
        if c is None or at.get(c) != first[n]:
            LONG_MOVED.append((label, n, first[n],
                               None if c is None else at[c]))
    rows = [r for r in LONG_MOVED if r[0] == label]
    if rows or good:
        print(f"  {label}: long look-alikes their relocations chose: "
              f"{len(LONG_OK[label])} proven, "
              f"{sum(1 for r in rows if r[3] is not None)} moved, "
              f"{len(nowhere & set(reps))} identical nowhere",
              file=sys.stderr)
        if os.environ.get("PROGRESS_SHAPE_LOG"):
            for r in rows:
                print(f"    {r[1]} {'-' if r[2] is None else hex(r[2])} -> "
                      f"{'-' if r[3] is None else hex(r[3])}", file=sys.stderr)
    # the hits no function took: the masked bytes of a function of ours,
    # whose operands name other things. The content pairing leaves them
    # (a function of other bytes is no better there), and the position
    # join can still place there.
    left = {h for n in ambiguous for h in all_hits.get(n, ())
            if h not in matched}
    return nowhere, left


# label -> {"checked", "contradicted", "unproven", "equivalent"}: what
PAIR_SWAPPED = []      # (label, symbol, from, to), for the report


def pair_swaps_on(tgt):
    """The target's `pair_swaps` key, else PAIR_SWAPS in targets.py (off by
    default: it moves names between identical rows, which the recorded
    hashes name)."""
    if "pair_swaps" in tgt:
        return bool(tgt["pair_swaps"])
    return bool(getattr(cfg, "PAIR_SWAPS", False))


def _verify_pair_swaps(tgt, label, matched, funcs, from_lib, rkinds, objs,
                       mapfile, pe, text, tva):
    """LOOK-ALIKES CHECKED BY WHAT THEY NAME, IN A CHAIN (a target's
    `pair_swaps`; tools/pairverify.py). Two functions of ours with the same
    masked bytes take each other's shipped address when nothing proves
    either placement: Shogo's ci_CompareStrings and ci_CompareStringsUpper
    each call one of str_CompareStrings and str_CompareStringsUpper, which
    are look-alikes too, and those call _mbscmp and _mbsicmp, C runtime
    functions that nothing here places. _verify_shape_hits and
    _verify_long_hits keep name order where no operand maps, so the whole
    chain stayed the wrong way round (and DosFileStream::Release and
    RezFileStream::Release, whose banks are statics that the map does not
    list).

    Here every identical row's operands are judged in both linked images
    (pairverify.Judge): a callee through the placements, or by its body
    (the same bytes, with what its own operands name checked two levels
    down: _mbscmp is not _mbsicmp); a datum through the votes of the
    identical rows (statics placed from our objects); an import by name;
    a string by text. The callers' evidence counts too: an identical row
    whose shipped call names another of the group's addresses. A group of
    look-alikes is reassigned within its own addresses only when the new
    assignment has no contradiction and the present one has one; the
    rows stay identical (the same bytes at the same addresses), and only
    the names move. Repeats until nothing moves, so that a corrected callee
    corrects its callers."""
    import shutil
    import pairverify as pv
    PAIR_SWAPPED[:] = [r for r in PAIR_SWAPPED if r[0] != label]
    our_img = built_image(tgt)
    layout = _our_layout(mapfile) if mapfile else None
    if not our_img or not layout:
        return
    ope = Pe(os.path.join(REPO, our_img))
    ours_at = _ours_at(funcs, from_lib, layout, ope)
    ours = pv.Image(os.path.join(REPO, our_img))
    ship = pv.Image(pe.path, text_override=(tva, text))
    omap = pv.Map(os.path.join(REPO, mapfile))
    tmp = tempfile.mkdtemp(prefix="pairswaps-")
    try:
        coffs = pv.load_objs([os.path.join(REPO, o) for o in objs], tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    extent = pv.data_layout(coffs, omap)
    fpair, ident = {}, []
    for (lb, sa), n in sorted(PLACED_SYMS.items()):
        if lb != label or sa not in matched or n not in ours_at or n not in funcs:
            continue
        oa = ours_at[n]
        fpair.setdefault(oa, set()).add(sa)
        code, mask = funcs[n][0], funcs[n][1]
        rl = sorted((o, k) for o, k in rkinds.get(n, {}).items()
                    if o + 4 <= len(code) and k in (0x14, 0x06, 0x07))
        ident.append([n, None, oa, sa, rl, pv.masked(code, mask)])
    for r in NEAR_PAIRS:
        if r[0] == label and r[3] in ours_at:
            fpair.setdefault(ours_at[r[3]], set()).add(r[1])
    import collections as _c
    fpair = _c.defaultdict(set, fpair)
    J = pv.Judge(ours, ship, omap, fpair, extent)
    moved, _contra = pv.check_pairs(J, ident, fpair)
    for n, _oa, old, new in moved:
        PLACED_SYMS[(label, new)] = n
        matched[new] = len(funcs[n][0])
        PAIR_SWAPPED.append((label, n, old, new))
    if moved:
        print(f"  {label}: {len(moved)} look-alike placement(s) swapped by what "
              f"they name (pair_swaps)", file=sys.stderr)
        if os.environ.get("PROGRESS_SHAPE_LOG"):
            for n, _oa, old, new in moved:
                print("    swapped", n, hex(old), "->", hex(new), file=sys.stderr)


# _verify_datarefs found, for the summary
DATAREF_COUNTS = {}
# (label, shipped address, ours, offset, verdict, our symbol+offset, our
# operand, the shipped address it maps to or None, the shipped operand,
# the evidence): each operand of an identical row that is not proven, for
# out/progress/datarefs.csv
DATAREF_ROWS = []


def _verify_datarefs(tgt, label, matched, paired, funcs, from_lib, rkinds,
                     all_hits, placed, verified, mapfile, pe, text, tva,
                     sizes, rebased):
    """IDENTICAL ONLY WHERE EACH OPERAND NAMES THE SAME THING. The masked
    comparison masks every relocated operand. Thus a function that reads
    the WRONG global is byte-identical to one that reads the right one:
    Tron 2.0's CTronWeaponChooser::Close (CShell.dll 0x100afde0) called
    SetWeapon on g_pHUDWeapon (retail 0x1026da80) where retail uses
    g_pWeaponItem (0x1026edd8). It scored identical, and a quick load
    crashed the game. Where our image is linked, this pass compares each
    relocated operand of each identical row with the shipped operand at
    the same offset, through the map that the evidence proves:

      * a function, or a place inside one: the shipped address of an
        identical function of ours that is placed without a choice (one
        hit, the address its name gives, operands or literals that
        agree, or a verified small function), plus the offset. A shipped
        operand that is a `jmp rel32` thunk to that address agrees. A
        shipped function with the same bytes and the same operands
        (another copy, which the shipped link did not fold) is
        `equivalent`.
      * an import slot, or a `jmp [slot]` thunk: the same import name.
      * a string literal or a floating-point constant (??_C@, __real@):
        the same bytes. (Literals pooled or not pooled are compared by
        content, not by address.)
      * a vtable (??_7): each slot whose function the map proves names
        the same function.
      * anything else (a global, a table): the other identical rows that
        name the same address of ours. A shipped address that a strict
        majority of them gives, from at least two functions, maps it. One
        of our addresses that is named only by this row maps through the
        reverse: a shipped address that the other rows prove is another
        global of ours refutes it, unless the two are the same read-only
        bytes (const data that the shipped link folded).

    An operand whose proven shipped address is different from the shipped
    operand is a CONTRADICTION: the row is near, not identical. An operand
    with no proof (nothing else names it, the evidence disagrees with
    itself, or it is outside our image) is UNPROVEN: the row stays
    identical, and is counted apart (`identical_unproven`). Rows in a
    target's `readable` pages (another build's addresses) are not checked
    and give no evidence. A demoted row gives no evidence, and the pass
    repeats until nothing changes. Nothing becomes identical here.

    Returns {shipped address: (ours, the first contradiction)} for the
    rows it made near."""
    DATAREF_ROWS[:] = [r for r in DATAREF_ROWS if r[0] != label]
    DATAREF_COUNTS[label] = {"checked": 0, "contradicted": 0,
                             "unproven": 0, "equivalent": 0}
    our_img = built_image(tgt)
    layout = _our_layout(mapfile) if mapfile else None
    if not our_img or not layout:
        return {}
    ope = Pe(os.path.join(REPO, our_img))
    ours_at = _ours_at(funcs, from_lib, layout, ope)
    o_secs = [(sva, sva + vs) for sva, vs, _rp in ope.secs.values()]
    otva, otvs, _r = ope.secs[".text"]
    s_lo, s_hi = tva, tva + len(text)
    ro = [(sva, sva + vs) for nm, (sva, vs, _rp) in ope.secs.items()
          if nm in (".rdata", ".text")]

    def dword(p, va):
        if p is pe and s_lo <= va < s_hi - 3:
            return struct.unpack_from("<I", text, va - tva)[0]
        o = p.va2off(va)
        return struct.unpack_from("<I", p.d, o)[0] \
            if o is not None and o + 4 <= len(p.d) else None

    def raw(p, va, n):
        if p is pe and s_lo <= va and va + n <= s_hi:
            return bytes(text[va - tva:va - tva + n])
        o = p.va2off(va)
        if o is None or o + n > len(p.d):
            return None
        return bytes(p.d[o:o + n])

    def operand(which, fa, off, kind):
        v = dword(which, fa + off)
        if v is None:
            return None
        if kind == 0x14:                    # REL32
            r = (fa + off + 4 + v) & 0xFFFFFFFF
        elif kind == 0x06:                  # DIR32
            r = v
        elif kind == 0x07:                  # DIR32NB, an RVA
            r = (v + which.base) & 0xFFFFFFFF
        else:
            return None
        # (an unresolved symbol of a /FORCE link is the image base: unknown)
        if which is ope and not any(lo <= r < hi for lo, hi in o_secs):
            return None
        return r

    syms = _map_symbols(mapfile)
    saddr = [a for a, _s in syms]

    def sym_of(ov):
        j = bisect.bisect_right(saddr, ov) - 1
        return (syms[j][1], syms[j][0]) if j >= 0 else ("?", ov)

    def sym_end(a):
        j = bisect.bisect_right(saddr, a)
        return saddr[j] if j < len(saddr) else a + 4

    addr_of = {}
    for a, s in syms:
        addr_of.setdefault(s, a)

    def outside(sym, ov):
        """ov is outside the symbol a relocation names: an array's end
        (`&t[n]`), or an index that the compiler folded below the start
        (`t[i - 1]`). Such an address can be another global's in one
        image and not in the other: it is no evidence of what it is.
        A VC6 map has no static data: there the object says it."""
        b = addr_of.get(sym)
        if b is None:
            return (sym, ov) in past_ends
        return not b <= ov < sym_end(b)

    # our link's /OPT:ICF: one address, several functions
    names_at = {}
    for a, s in syms:
        if otva <= a < otva + otvs:
            names_at.setdefault(a, set()).add(s)
    folded = {a for a, ns in names_at.items() if len(ns) > 1}

    def imports_by_slot(p):
        out, seen, dup = {}, {}, set()
        for slot, nm in p.imports().items():
            if not nm or nm.endswith("…") or nm.endswith("!None"):
                continue
            if nm in seen:
                dup.add(nm)
            seen[nm] = slot
            out[slot] = nm
        return {s: nm for s, nm in out.items() if nm not in dup}
    o_imp, s_imp = imports_by_slot(ope), imports_by_slot(pe)

    def import_of(p, va):
        """The import that va is (a slot), or that a `jmp [slot]` at va
        reaches."""
        imp = o_imp if p is ope else s_imp
        if va in imp:
            return imp[va]
        b = raw(p, va, 6)
        if b and b[:2] == b"\xff\x25":
            return imp.get(struct.unpack_from("<I", b, 2)[0])
        return None

    def jmp_target(va):
        b = raw(pe, va, 5)
        if b and b[0] == 0xE9:
            return (va + 5 + struct.unpack_from("<i", b, 1)[0]) & 0xFFFFFFFF
        return None

    def relocs(n):
        end = len(funcs[n][0].rstrip(b"\x90\xcc"))
        selfs = getattr(funcs[n][1], "selfrefs", {})
        return [(o, k) for o, k in sorted(rkinds.get(n, {}).items())
                if o + 4 <= end and o not in selfs and k in (6, 7, 0x14)]

    shape_ok = SHAPE_OK.get(label, set())
    long_ok = LONG_OK.get(label, set())
    lit_ok = LITERAL_OK.get(label, {})

    def unambiguous(n, sa):
        return how(n, sa) is not None

    def how(n, sa):
        """What placed n at sa without a choice, or None."""
        return "name" if n in placed else \
            "operands" if n in shape_ok or n in long_ok else \
            "literals" if lit_ok.get(n) == sa else \
            "relocations" if n in verified else \
            "only hit" if len(all_hits.get(n, ())) == 1 else \
            "no anchor" if not all_hits.get(n) else None

    rows = {}
    for sa in sorted(matched):
        n = PLACED_SYMS.get((label, sa))
        if n is None or n not in ours_at or n not in funcs or \
                n in from_lib or rebased(sa):
            continue
        rows[sa] = n
    sites = {}
    for sa, n in rows.items():
        oa = ours_at[n]
        sites[sa] = [(off, kind, operand(ope, oa, off, kind),
                      operand(pe, sa, off, kind)) for off, kind in relocs(n)]

    def code_len(n):
        return len(funcs[n][0].rstrip(b"\x90\xcc"))

    ours_fn = {}               # our address -> a function of ours there
    for m, a in sorted(ours_at.items()):
        if m in funcs and a not in folded:
            ours_fn.setdefault(a, m)
    # (and a library's, by its name in the map: its code, for same_code)
    by_leaf = {}
    for m in sorted(funcs):
        if m in from_lib:
            by_leaf.setdefault(m.split(":", 1)[-1], m)
    for a, sym in syms:
        if a not in folded and a not in ours_fn and sym in by_leaf:
            ours_fn[a] = by_leaf[sym]
    _eq = {}

    def target(n, off):
        """(the symbol our relocation at off names, its addend)."""
        return RELOC_TARGETS.get(n, {}).get(off) or ("?", 0)

    def own_part(n, off):
        """The relocation names a part that the compiler makes for the
        function itself (its exception handler and tables, its unwind
        funclets, a local label): each copy of the function has its own."""
        sym = target(n, off)[0] or ""
        return sym.startswith(("__ehhandler$", "__ehfuncinfo$",
                               "__unwindfunclet$", "__unwindtable$",
                               "__tryblocktable$", "__catchsym$",
                               "__catch$", "$L"))

    def same_code(a, b, n, depth=4):
        """True when the shipped functions at a and b are copies of one
        function, n's: the same bytes over n's length but for its
        relocations, and each operand the same address, or (a call) the
        same function in turn, or a place in each copy that is at the same
        offset. The shipped image keeps several copies of some COMDATs
        (CShell.dll's basic_string::append, one for each of several
        objects), each calling its own copies of the helpers."""
        if a == b:
            return True
        ta, tb = jmp_target(a), jmp_target(b)
        a, b = ta if ta is not None else a, tb if tb is not None else b
        if a == b:
            return True
        key = (a, b, n)
        if key in _eq:
            return _eq[key]
        _eq[key] = False        # (a cycle proves nothing)
        ln = code_len(n)
        x, y = raw(pe, a, ln), raw(pe, b, ln)
        if x is None or y is None or depth <= 0:
            return False
        rk = {o: k for o, k in rkinds.get(n, {}).items() if o + 4 <= ln}
        cover = {o + i for o in rk for i in range(4)}
        if any(x[i] != y[i] for i in range(ln) if i not in cover):
            return False
        oa = ours_at.get(n)
        for o, k in rk.items():
            va, vb = operand(pe, a, o, k), operand(pe, b, o, k)
            if va == vb:
                continue
            if va is None or vb is None:
                return False
            if a <= va < a + ln and va - a == vb - b:
                continue
            if own_part(n, o):
                continue
            ov = operand(ope, oa, o, k) if oa is not None else None
            h = ours_fn.get(ov)
            if h is None or not (s_lo <= va < s_hi and s_lo <= vb < s_hi) \
                    or not same_code(va, vb, h, depth - 1):
                return False
        _eq[key] = True
        return True

    hits_by_leaf = {}
    for m, hs in all_hits.items():
        hits_by_leaf.setdefault(m.split(":", 1)[-1], set()).update(hs)

    def lookalike(h, b):
        """The shipped function at b has the masked bytes of our function
        h, and each literal that h names has the same content there: one
        more copy of h's shape (the shipped image keeps several copies
        of some template functions, and our source has one symbol for
        them). Not proof that it is h, and not proof that it is not."""
        if b not in hits_by_leaf.get(h.split(":", 1)[-1], ()):
            return False
        oa = ours_at.get(h)
        for o, k in rkinds.get(h, {}).items():
            sym, add = target(h, o)
            size = _literal_size(sym or "") if k == 6 and add == 0 else None
            if not size or oa is None:
                continue
            ov, sv = operand(ope, oa, o, k), operand(pe, b, o, k)
            if ov is None or sv is None or raw(ope, ov, size) != raw(pe, sv,
                                                                    size):
                return False
        return True

    seen_ro = {}
    s_ro = [(sva, sva + vs) for nm, (sva, vs, _rp) in pe.secs.items()
            if nm == ".rdata"]

    def same_ship_data(ov, a, b):
        """Our constant at ov (read-only, up to 64 bytes), and the shipped
        bytes at a and at b: the same (the shipped link, or the compiler,
        used another copy of one constant)."""
        if not any(lo <= ov < hi for lo, hi in ro) or \
                not all(any(lo <= v < hi for lo, hi in s_ro) for v in (a, b)):
            return False
        ln = sym_end(ov) - ov
        if not 0 < ln <= 64:
            return False
        x, y, z = raw(ope, ov, ln), raw(pe, a, ln), raw(pe, b, ln)
        return x is not None and x == y == z

    def same_ours_data(a, b):
        """Our data at a and at b: the same read-only bytes."""
        if (a, b) not in seen_ro:
            ok = False
            if any(lo <= a < hi for lo, hi in ro) and \
                    any(lo <= b < hi for lo, hi in ro):
                la, lb = sym_end(a) - a, sym_end(b) - b
                ln = min(la, lb, 4096)
                if la == lb and ln > 0:
                    x, y = raw(ope, a, ln), raw(ope, b, ln)
                    ok = x is not None and x == y
            seen_ro[(a, b)] = ok
        return seen_ro[(a, b)]

    def build(live):
        """The map the live rows prove: the code intervals of the rows
        placed without a choice, and the votes of every operand."""
        iv = []
        for sa, n in live.items():
            if unambiguous(n, sa) and ours_at[n] not in folded:
                iv.append((ours_at[n], ours_at[n] + code_len(n), sa, n))
        iv.sort()
        fwd, rev = {}, {}
        for sa, n in live.items():
            for off, _kind, ov, sv in sites[sa]:
                if ov is None or sv is None:
                    continue
                k = vkey(n, off, ov)
                fwd.setdefault(k, {}).setdefault(sv, set()).add(sa)
                rev.setdefault(sv, {}).setdefault(k, set()).add(sa)
        return iv, [a for a, _e, _s, _n in iv], fwd, rev

    def vkey(n, off, ov):
        """What the votes are kept by: a place in our code, or (for data)
        the symbol our relocation names and the address. (Two symbols can
        reach one address: a constant, and a table's end.)"""
        if otva <= ov < otva + otvs:
            return ov
        return (target(n, off)[0], ov)

    past_ends = {vkey(n, off, ov) for sa, n in rows.items()
                 for off, _kind, ov, _sv in sites[sa]
                 if ov is not None and off in RELOC_PAST.get(n, ())}

    def code_at(iv, ivs, ov):
        j = bisect.bisect_right(ivs, ov) - 1
        if j >= 0 and iv[j][0] <= ov < iv[j][1]:
            return iv[j][2] + (ov - iv[j][0]), iv[j][3]
        return None

    def vote(fwd, ov, me):
        """The shipped address that a strict majority of the rows naming
        ov give, from two rows or more, and whether rows other than `me`
        name ov at all; None when the votes disagree."""
        vs = fwd.get(ov, {})
        tot = sum(len(s) for s in vs.values())
        others = any(s - {me} for s in vs.values())
        for sv, rs in vs.items():
            if 2 * len(rs) > tot and len(rs) >= 2:
                return sv, others
        return None, others

    def judge(sa, n, off, kind, ov, sv, iv, ivs, fwd, rev):
        """('ok' | 'equivalent' | 'unproven' | 'contradiction', the shipped
        address ov maps to or None, the evidence)."""
        if ov is None:
            # (an absolute symbol, `__except_list` the offset of fs:[0]:
            # the same value in both images)
            if kind == 6 and sv is not None and \
                    dword(ope, ours_at[n] + off) == sv and \
                    not any(lo <= sv < hi for lo, hi in o_secs):
                return "ok", sv, "absolute"
            return "unproven", None, "outside our image"
        if sv is None:
            return "unproven", None, "shipped operand unreadable"
        oi = import_of(ope, ov)
        if oi is not None:
            si = import_of(pe, sv)
            if si is not None and si.lower() == oi.lower():
                return "ok", sv, "import"
            if si is not None and "#" not in si + oi:
                return "contradiction", None, "import " + oi + " / " + si
            # (a slot the shipped import table does not name, as a copy
            # protection's: the other rows' votes can prove it. They do
            # not refute it: a protection sends calls of several imports
            # through one slot of its own, AvP2's AVP2.exe 0x4492f8)
            key = vkey(n, off, ov)
            want, others = vote(fwd, key, sa)
            if want is not None and others and want == sv:
                return "ok", want, "import %s, votes" % oi
            return "unproven", want, "import " + oi
        oa = ours_at[n]
        if oa <= ov < oa + code_len(n):
            want = sa + (ov - oa)
            return ("ok" if want == sv else "contradiction"), want, "itself"
        sym, addend = target(n, off)
        sym = sym or "?"
        if otva <= ov < otva + otvs:
            if ov in folded:
                return ("ok" if sv in ship_of.get(ov, ()) else "unproven"), \
                    None, "our /OPT:ICF fold"
            c = code_at(iv, ivs, ov)
            if c is not None:
                want, g = c
                if want == sv or jmp_target(sv) == want:
                    return "ok", want, "placed " + g
                if ov == ours_at[g] and same_code(want, sv, g):
                    return "equivalent", want, "a copy of " + g
                if ov == ours_at[g] and lookalike(g, sv):
                    return "unproven", want, "a look-alike of " + g
                return "contradiction", want, "placed (%s) %s%s" % (
                    how(g, want), g, owner(sv))
        else:
            size = _literal_size(sym) if kind == 6 and addend == 0 \
                else None
            if size:
                a, b = raw(ope, ov, size), raw(pe, sv, size)
                if a is None or b is None:
                    return "unproven", None, "literal unreadable"
                if a != b and _build_path(a, _cstring_at(pe, sv)):
                    # (the same source file's path in another build tree:
                    # the code is the same, only the data differs, which
                    # the project's data check reports)
                    return "equivalent", None, "build path %r / %r" % (
                        a[:24], _cstring_at(pe, sv)[:24])
                return ("ok" if a == b else "contradiction"), None, \
                    "literal %r / %r" % (a[:24], b[:24])
            if sym.startswith("??_7") and kind == 6 and addend == 0:
                agree = 0
                for k in range(min((sym_end(ov) - ov) // 4, 1024)):
                    od, sd = dword(ope, ov + 4 * k), dword(pe, sv + 4 * k)
                    if od is None or sd is None or \
                            not otva <= od < otva + otvs:
                        break
                    c = code_at(iv, ivs, od)
                    if c is None:
                        continue
                    want, g = c
                    if want == sd or jmp_target(sd) == want or (
                            od == ours_at[g] and same_code(want, sd, g)):
                        agree += 1
                        continue
                    return "contradiction", None, \
                        "vtable slot %d: %s is 0x%x, the shipped slot 0x%x" % (
                            k, g, want, sd)
                if agree:
                    return "ok", None, "vtable, %d slots" % agree
        key = vkey(n, off, ov)
        want, others = vote(fwd, key, sa)
        if want is not None:
            if want == sv:
                return ("ok" if others else "unproven"), want, "votes"
            h = ours_fn.get(ov)
            if h is not None and s_lo <= want < s_hi and \
                    same_code(want, sv, h):
                return "equivalent", want, "votes, a copy of " + h
            if h is not None and lookalike(h, sv):
                return "unproven", want, "votes, a look-alike of " + h
            if h is None and same_ship_data(ov, want, sv):
                return "equivalent", want, "votes, the same constant"
            return "contradiction", want, "votes %d of %d%s" % (
                len(fwd[key][want]), sum(len(x) for x in fwd[key].values()),
                owner(sv))
        if others:
            return "unproven", None, "the rows that name it disagree"
        # named by this row only: the reverse (another of ours is there).
        # Not for an operand outside its symbol, nor against one (outside).
        if not otva <= ov < otva + otvs and not outside(sym, ov):
            for y, rs in rev.get(sv, {}).items():
                if y == key or not rs - {sa}:
                    continue
                if isinstance(y, tuple) and outside(y[0], y[1]):
                    continue
                w, _o = vote(fwd, y, sa)
                ya = y[1] if isinstance(y, tuple) else y
                if w == sv and ya != ov and not same_ours_data(ov, ya):
                    return "contradiction", None, \
                        "the shipped operand is our 0x%x (%s)" % (
                            ya, sym_of(ya)[0])
        else:
            g = rows_live.get(sv)
            if g is not None:
                h = ours_fn.get(ov)
                if unambiguous(g, sv) and ours_at[g] != ov and \
                        ov not in ship_of and not same_ours_code(ov, g) \
                        and not (h is not None and lookalike(h, sv)):
                    return "contradiction", None, \
                        "the shipped operand is placed (%s) %s" % (
                            how(g, sv), g)
        return "unproven", None, "named by this row only"

    def same_ours_code(ov, g):
        """Our code at ov has g's bytes, and names what g names in our
        image (the shipped link folded them: /OPT:ICF)."""
        ln = code_len(g)
        x, y = raw(ope, ov, ln), raw(ope, ours_at[g], ln)
        if x is None or y is None:
            return False
        rk = {o: k for o, k in rkinds.get(g, {}).items() if o + 4 <= ln}
        cover = {o + i for o in rk for i in range(4)}
        if any(x[i] != y[i] for i in range(ln) if i not in cover):
            return False
        return all(operand(ope, ov, o, k) == operand(ope, ours_at[g], o, k)
                   for o, k in rk.items())

    def owner(sv):
        """What the shipped address sv is of ours, by the evidence: '' or
        '; the shipped operand is ...'."""
        g = rows_live.get(sv)
        if g is not None:
            return "; the shipped operand is placed %s" % g
        for y in rev.get(sv, {}):
            w, _o = vote(fwd, y, None)
            if w == sv:
                ya = y[1] if isinstance(y, tuple) else y
                return "; the shipped operand is our 0x%x (%s)" % (
                    ya, sym_of(ya)[0])
        return ""

    def kind_of(n, off):
        return rkinds.get(n, {}).get(off)

    demoted = {}
    rows_live = dict(rows)
    verdicts = {}
    for _round in range(6):
        iv, ivs, fwd, rev = build(rows_live)
        ship_of = {}           # our address -> the shipped rows of it
        for a, m in rows_live.items():
            ship_of.setdefault(ours_at[m], set()).add(a)
        new = {}
        verdicts = {}
        # A placement that two rows or more refute: they call our function
        # (its start) at one other shipped address, and no other row calls
        # it where it is placed. The masked bytes matched there, and the
        # callers say that the function there is another one (Tron 2.0
        # CShell.dll: CWeaponChooser's constructor matched only at the
        # address that CHUDAnnouncementMsgQueue's constructor calls).
        for sa, n in rows_live.items():
            if how(n, sa) not in ("only hit", "no anchor"):
                continue
            vs = {}
            for sv, rs in fwd.get(ours_at[n], {}).items():
                rs = rs - {sa}
                if not rs:
                    continue
                if sv == sa or jmp_target(sv) == sa:
                    vs = None
                    break
                vs[sv] = rs
            if not vs or len(vs) != 1:
                continue
            (b, rs), = vs.items()
            if len(rs) >= 2 and not same_code(sa, b, n) and \
                    not lookalike(n, b):
                new[sa] = (n, ("contradiction", 0, ours_at[n], sa, b,
                               "%d rows call it at 0x%x" % (len(rs), b)))
        if new:
            iv = [x for x in iv if x[2] not in new]
            ivs = [x[0] for x in iv]
        for sa, n in rows_live.items():
            if sa in new:
                continue
            out = []
            for off, kind, ov, sv in sites[sa]:
                st, want, ev = judge(sa, n, off, kind, ov, sv, iv, ivs,
                                     fwd, rev)
                out.append((st, off, ov, want, sv, ev))
            verdicts[sa] = out
            bad = [v for v in out if v[0] == "contradiction"]
            if bad:
                new[sa] = (n, bad[0])
        if not new:
            break
        for sa, v in new.items():
            demoted[sa] = v
            del rows_live[sa]

    # A DEMOTED ROW TAKES THE LOOK-ALIKE THAT FITS IT. A row demoted here
    # held one of several functions of ours with the same masked bytes,
    # chosen before the evidence that tells them apart was placed: each
    # ??_G of a shape calls its own ??1, which only the small pass places
    # (by relocation), after the long look-alike pass chose. Tron 2.0
    # Object.lto 0x1022a510 held ??_GAINodeView, and calls
    # ??1CAIHumanStateLaunch; ??_GCAIHumanStateLaunch was near at
    # 0x1022d4a0. The row is then given the look-alike (a function of ours
    # with a hit there) that fits it best:
    #
    #   * no operand refutes it, and no unproven call of it names a
    #     function of ours whose bytes are not where the shipped one calls;
    #   * a proven operand (beyond its own code) counts 2, an unproven call
    #     whose callee's bytes are where the shipped one calls counts 1, and
    #     it needs at least 1;
    #   * of the best, the first by name: when several fit as well, the
    #     evidence does not tell them apart (the operands they share prove
    #     them all alike), and the row is identical to each, with an
    #     operand unproven, as a row the long pass placed is.
    #
    # A look-alike identical at another row moves here only when it fits
    # this row better than that one. That row is then demoted in turn, and
    # takes the look-alike that fits it; when none does, the move is
    # undone (the shipped image can keep two copies of one function: an
    # identical row is not given up for another one).
    def bare(n):
        sym = n.split(":", 1)[-1]
        return n if re.match(r"_?\$E|\?\?__[EF]", sym) else sym
    hit_of = {}
    if demoted:
        for n2, hs in all_hits.items():
            for h in hs:
                hit_of.setdefault(h, []).append(n2)
    fns_at = {}
    for m_, a_ in ours_at.items():
        if m_ in funcs:
            fns_at.setdefault(a_, []).append(m_)

    def callee_fits(ov, sv):
        """True, False (none of our functions at ov has its masked bytes at
        sv), or None (no function of ours starts at ov)."""
        ns = fns_at.get(ov)
        if not ns:
            return None
        for m_ in ns:
            code, mask = funcs[m_]
            ln = code_len(m_)
            b = raw(pe, sv, ln)
            if b is not None and all(i in mask or b[i] == code[i]
                                     for i in range(ln)):
                return True
        return False

    repaired = {}
    stolen = []                # (row emptied, row given, its old entry)
    why = {int(w, 16) for w in os.environ.get("PROGRESS_LONG_WHY", "")
           .split(",") if w}
    for _round in range(6):
        if not demoted:
            break
        iv, ivs, fwd, rev = build(rows_live)
        ship_of = {}
        for a, m in rows_live.items():
            ship_of.setdefault(ours_at[m], set()).add(a)
        live = {bare(m): a for a, m in rows_live.items()}

        def fit(n2, at):
            """(n2's score at `at`, its verdicts there), or (None, ...)
            when an operand refutes it. A proven operand counts 2, an
            unproven call whose callee of ours has its bytes where the
            shipped one calls 1; such a call whose callee's bytes are not
            there refutes it."""
            oa2 = ours_at[n2]
            out = []
            for off, kind in relocs(n2):
                ov, sv = operand(ope, oa2, off, kind), \
                    operand(pe, at, off, kind)
                st, want, ev = judge(at, n2, off, kind, ov, sv, iv, ivs,
                                     fwd, rev)
                out.append((st, off, ov, want, sv, ev))
            if any(v[0] == "contradiction" for v in out):
                return None, out
            calls = [callee_fits(v[2], v[4]) for v in out
                     if v[0] != "ok" and kind_of(n2, v[1]) == 0x14 and
                     v[2] is not None and v[4] is not None]
            if False in calls:
                return None, out
            return 2 * sum(1 for v in out if v[0] == "ok" and
                           v[5] not in ("itself", "absolute")) + \
                calls.count(True), out

        took = 0
        for sa in sorted(demoted):
            if sa not in demoted:
                continue
            fits = {}
            for n2 in sorted(hit_of.get(sa, ())):
                if n2 not in ours_at or n2 not in funcs or n2 in from_lib:
                    continue
                held = live.get(bare(n2))
                if held == sa:
                    continue
                sc, out = fit(n2, sa)
                if sa in why:
                    print("    look-alike at", hex(sa), n2, sc,
                          "held at %#x" % held if held is not None else "",
                          [(v[0], hex(v[1]), v[5]) for v in out],
                          file=sys.stderr)
                if not sc:
                    continue
                if held is not None:
                    # (identical at another row: it moves here only when
                    # its operands are proven better here than there)
                    sc2, _o = fit(rows_live[held], held)
                    if sc2 is not None and sc2 >= sc:
                        continue
                fits.setdefault(ours_at[n2], (sc, n2, out, held))
            if not fits:
                continue
            best = max(f[0] for f in fits.values())
            _sc, n2, out, held = min(f for f in fits.values()
                                     if f[0] == best)
            if held is not None:
                old = rows_live.pop(held)
                repaired.pop(held, None)
                demoted[held] = (old, ("moved", 0, None, None, None,
                                       "proven better at 0x%x" % sa))
                stolen.append((held, sa, demoted[sa]))
            del demoted[sa]
            rows_live[sa] = rows[sa] = repaired[sa] = n2
            verdicts[sa] = out
            live[bare(n2)] = sa
            took += 1
        if not took:
            break
    # (a move that left its old row with nothing that fits there is
    # undone: the shipped image can keep two copies of one function, and
    # an identical row is not given up for another one)
    for held, sa, ent in reversed(stolen):
        if held not in demoted or held in repaired:
            continue
        n2 = rows_live.get(sa)
        old = demoted.pop(held)[0]
        rows_live[held] = rows[held] = old
        if n2 is not None:
            del rows_live[sa]
            repaired.pop(sa, None)
            rows[sa] = ent[0]
            demoted[sa] = ent
    cnt = DATAREF_COUNTS[label]
    cnt["checked"] = len(rows)
    why = {int(w, 16) for w in os.environ.get("PROGRESS_LONG_WHY", "")
           .split(",") if w}
    for sa in sorted(rows):
        n = rows[sa]
        out = verdicts.get(sa)
        if sa in demoted:
            # (its verdicts from the round that demoted it)
            out = [demoted[sa][1]]
        for st, off, ov, want, sv, ev in out or ():
            if st == "ok":
                continue
            ys, add = target(n, off)
            DATAREF_ROWS.append((label, sa, n, off, st,
                                 "%s+0x%x" % (ys, add) if kind_of(n, off) == 6
                                 else ys, ov, want, sv, ev))
        if sa in why:
            for st, off, ov, want, sv, ev in verdicts.get(sa) or out or ():
                print("    datarefs at", hex(sa), n, "+%#x" % off, st,
                      "ours", "-" if ov is None else hex(ov),
                      target(n, off)[0],
                      "maps to", "-" if want is None else hex(want),
                      "shipped", "-" if sv is None else hex(sv), ev,
                      file=sys.stderr)
        if sa in demoted:
            continue
        sts = {v[0] for v in out or ()}
        if "unproven" in sts:
            cnt["unproven"] += 1
        if "equivalent" in sts:
            cnt["equivalent"] += 1
    moved = {bare(n) for n in repaired.values()}
    for sa, n in sorted(repaired.items()):
        PLACED_SYMS[(label, sa)] = n
        for b in [b for b, m in paired.items() if bare(m) == bare(n)]:
            # (paired near before: identical here now)
            del paired[b]
            NEAR_PAIRS[:] = [r for r in NEAR_PAIRS
                             if not (r[0] == label and r[1] == b)]
        if sa in why or os.environ.get("PROGRESS_SHAPE_LOG"):
            print("    repaired", hex(sa), "with", n, file=sys.stderr)
    for sa, (n, (st, off, ov, want, sv, ev)) in sorted(demoted.items()):
        del matched[sa]
        PLACED_SYMS.pop((label, sa), None)
        if bare(n) in moved:
            # (its function is identical at another row now)
            continue
        paired[sa] = n
        NEAR_PAIRS.append((label, sa, sizes.get(sa, 0), n, sa + code_len(n)))
        if sa in why or os.environ.get("PROGRESS_SHAPE_LOG"):
            print("    contradicted", n, hex(sa), "+%#x" % off, "ours",
                  hex(ov), target(n, off)[0], "maps to",
                  "-" if want is None else hex(want), "shipped", hex(sv), ev,
                  file=sys.stderr)
    cnt["contradicted"] = len(demoted)
    cnt["repaired"] = len(repaired)
    print(f"  {label}: operands of identical rows: {len(rows)} checked, "
          f"{len(demoted)} contradicted (near), {cnt['unproven']} with an "
          f"unproven operand, {cnt['equivalent']} naming an equivalent copy"
          + (f", {len(repaired)} given the look-alike that fits"
             if repaired else ""),
          file=sys.stderr)
    return demoted


def _rows_for_image(tgt, objs, mapfile, linked_path):
    """A PE image under reconstruction (exe or dll, no symbols).

    Denominator = every enumerated function inside the image's own code
    (`app`); functions elsewhere are emitted with the status of their
    region (crt, middleware, encrypted) so they stay visible but do not
    count. identical = an exematch hit for one of our objects.
    """
    label = tgt["label"]
    # (an image scored twice, for its remainders: the second run starts
    # from nothing. A name left at an address by the first run displaced
    # whatever the second run put there, and the function of that name
    # then took a second address.)
    for d in (PLACED_SYMS, SMALL_SYMS, LINKED_AT):
        for k in [k for k in d if k[0] == label]:
            del d[k]
    icl = bool(tgt.get("icl"))
    p = os.path.join(REPO, tgt["shipped"])
    # A target's `readable`: a copy of the shipped image whose `encrypted`
    # pages are filled in from another build of the same code (a demo's
    # unprotected engine, tools/demoimports.py plain). The image is read
    # and enumerated from it, so functions of ours whose counterparts lie
    # in those pages can be placed there; the rows stay `encrypted`
    # (region()), listed and not counted. The project's build makes it
    # before scoring; without it the target scores as before.
    readable = bool(tgt.get("readable")) and \
        os.path.exists(os.path.join(REPO, tgt["readable"]))
    if readable:
        p = os.path.join(REPO, tgt["readable"])
    # The pages `readable` fills in are another build's code, copied to
    # the shipped addresses: an absolute operand in them that names a
    # place of its own function (a jump table's entry) is that build's
    # address, so there the function's self-references hold when all of
    # them are off by one amount (exematch.selfrefs_hold). Everywhere else
    # they hold exactly.
    def rebased(a, _r=readable):
        return _r and region(tgt, a) == "encrypted"

    def find(text, tva, code, mask, _find=_exematch_find):
        return _find(text, tva, code, mask, rebased)
    pe = Pe(p)
    tva, tvs, trp = pe.secs[".text"]
    text = _restore_iat_calls(tgt, pe.d[trp : trp + tvs], tva)
    img, starts, sizes = _enum_with_sizes(p, label)

    graphs = {}
    funcs, unpadded, from_lib, rkinds = _load_objs(
        objs, icl, graphs, bool(tgt.get("icl_stack_entries")))

    # A scoring driver (DRIVER_OBJS) exists in no shipped image: the inline
    # and template functions it makes the compiler emit are real candidates,
    # but its own per-object artifacts -- the `_$E` initializers and
    # ??__E/??__F thunks of its globals -- are not, and left in they match
    # by coincidence (nolfsrc's sdkforce.obj `_$E46` was credited with 71
    # bytes inside sm_ResetProfileCounters). Dropped before any placement.
    for n in [n for n in funcs if n not in from_lib and
              n.split(":", 1)[0].lower() in DRIVER_OBJS and
              re.match(r"_?\$E\d|\?\?__[EF]", n.split(":", 1)[-1])]:
        funcs.pop(n)
        unpadded.pop(n, None)

    # A target's `unreadable` (a regex on `module:symbol`) names functions
    # of ours whose shipped counterparts lie where the image cannot be
    # read, its `encrypted` pages (a copy protection's encrypted exception
    # funclets, or a library linked among them): set aside before any
    # placement, so they neither pair with readable code of their size nor
    # count as unplaced. Listed below as `encrypted`, once each, when our
    # own link has them.
    unreadable = {}
    if tgt.get("unreadable"):
        for n in sorted(funcs):
            if n not in from_lib and re.search(tgt["unreadable"], n):
                unreadable[n] = len(funcs.pop(n)[0])
                unpadded.pop(n, None)

    # A target's `discarded` (a regex on `module:symbol`) names out-of-line
    # definitions of ours that the shipped object had too but the shipped
    # link's /OPT:REF removed, nothing calling them (proven per entry in
    # progress/targets.py: what the shipped image keeps of that object
    # shows the function was compiled into it). The reference walk roots
    # every out-of-line definition, as its callers may be shipped code not
    # yet written; for these the image says there are none. Set aside
    # before any placement, so they pair with nothing, and they keep
    # nothing in the walk (_referenced): listed below as `unreferenced`.
    discarded = {}
    if tgt.get("discarded"):
        for n in sorted(funcs):
            if n not in from_lib and re.search(tgt["discarded"], n):
                discarded[n] = len(funcs.pop(n)[0])
                unpadded.pop(n, None)

    # Several of our functions compile to identical code, and the shipped
    # linker folded some of those into one address while emitting others
    # separately. Assign greedily so each of our functions claims a distinct
    # shipped address rather than all of them crediting the first hit.
    #
    # A library function with more than one hit takes the fresh hit nearest
    # the addresses its library's single-hit functions anchored: a library
    # is linked as a block, so its own copy is the one beside its siblings,
    # not the first one in .text.
    matched = {}
    tiny = {}          # our functions with too few unmasked bytes to anchor
    lib_hits = {}
    # (keyed by library, `StdLith` or `StdLith.lib`, any case)
    lib_range = {re.sub(r"\.lib$", "", k.lower()): v for k, v in tgt.get("lib_range", {}).items()}
    for n, (code, mask) in funcs.items():
        if n in from_lib and len(code) - len(mask) >= 8:
            lib_hits[n] = list(find(text, tva, code, mask))
            rng = lib_range.get(_lib_of(n))
            if rng:
                # outside the library's established block: not the library
                lib_hits[n] = [h for h in lib_hits[n] if rng[0] <= h < rng[1]]
    start_set = set(starts)
    anchors = {}
    for n, h in lib_hits.items():
        if len(h) == 1:
            anchors.setdefault(_lib_of(n), []).append(h[0])
    placed = set()
    # A generic shape (a thiscall thunk can recur at 19 addresses) otherwise
    # claims the FIRST free hit and leaves the address it was written for
    # unscored, or a same-shape neighbour takes it first. A symbol named for
    # its address (`sub_<addr>`) whose bytes match AT that address is placed
    # there before anything else.
    for n, (code, mask) in sorted(funcs.items()):
        a = _own_addr(tgt, n, funcs)
        if a is None or n in from_lib or len(code) - len(mask) < 8:
            continue
        off = a - tva
        for c, m in [(code, mask)] + ([unpadded[n]] if n in unpadded else []):
            if a in matched or off < 0 or off + len(c) > len(text):
                continue
            if all(i in m or text[off + i] == c[i] for i in range(len(c))) \
                    and selfrefs_hold(text, tva, off, m, None, rebased(a)):
                matched[a] = len(c)
                PLACED_SYMS[(label, a)] = n
                placed.add(n)
    # Every placeable function's hits, found once. An object, like a
    # library, is linked as one block, so its functions found at a single
    # address anchor it: a function of it with several hits (identical
    # initializer and destructor COMDATs recur all over an image) takes the
    # free one nearest those, not whichever comes first in .text.
    all_hits = {}
    for n, (code, mask) in sorted(funcs.items()):
        if n in placed or len(code) - len(mask) < 8:
            continue
        hits = lib_hits[n] if n in lib_hits else list(find(text, tva, code, mask))
        if not hits and n in unpadded:
            # icl pads a COMDAT with multi-byte lea-nops; where the shipped
            # image has different bytes after the function the padded body
            # is found nowhere. Try the body without it.
            ucode, umask = unpadded[n]
            if len(ucode) - len(umask) >= 8:
                hits = list(find(text, tva, ucode, umask))
        all_hits[n] = hits
    def _obj_local(n):
        # Template instances and deleting destructors are emitted by every
        # object that uses them and the linker keeps any one copy: they are
        # not where their object is.
        sym = n.split(":", 1)[-1]
        return "?$" not in sym and not sym.startswith(("??_G", "??_E", "??_D"))
    obj_anchors = {}
    for n, hits in all_hits.items():
        if n not in from_lib and len(hits) == 1 and _obj_local(n):
            obj_anchors.setdefault(_lib_of(n), []).append(hits[0])
    # The functions our link keeps: those our .map names (all of them when
    # there is no map). A COMDAT copy of another object, or a body /OPT:ICF
    # folded into another object's identical one, is not in our image.
    _lay = {(m.lower(), s) for (m, s) in (_our_layout(mapfile) or {})}

    def _linked(n):
        if not _lay or ":" not in n:
            return True
        mod, sym = n.split(":", 1)
        return (mod.lower(), sym) in _lay

    displaced = []
    CROWDED[label] = {}
    for n, (code, mask) in sorted(funcs.items()):
        if n in placed:
            continue
        if len(code) - len(mask) < 8:
            tiny[n] = (code, mask)
            continue
        hits = all_hits.get(n, [])
        if not hits:
            continue
        if n in unpadded and not list(find(text, tva, code, mask)):
            code, mask = unpadded[n]
        fresh = [h for h in hits if h not in matched]
        # A hit that is not an enumerated function start is a byte-run
        # inside some other function (a short body's masked shape recurring
        # in a neighbour's tail): only take it when nothing better exists.
        if len(fresh) > 1:
            at_start = [h for h in fresh if h in start_set]
            if at_start:
                fresh = at_start
        if n in from_lib:
            anc = anchors.get(_lib_of(n))
        else:
            anc = obj_anchors.get(_lib_of(n)) if _obj_local(n) else None
        if anc and len(fresh) > 1:
            fresh.sort(key=lambda h: min(abs(h - a) for a in anc))
        at = (fresh or hits)[0]
        prev = PLACED_SYMS.get((label, at))
        if prev is not None and prev != n:
            displaced.append(prev)
        matched[at] = len(code)
        PLACED_SYMS[(label, at)] = n
    # A function with no free hit takes its first hit even where an earlier
    # one (in name order) was placed, and that one was dropped without a
    # trace: a masked shape that fits two addresses (GetAddress's `mov eax,
    # <string>` beside GetPing's `mov eax, 9999`, the rest the same) took
    # the one only its sibling fits, and lost it. The displaced function
    # takes its next free hit, chosen as above.
    #
    # A displaced function that our link keeps, with no free hit, takes a
    # hit that a copy our link does not keep holds (that copy is then
    # given the next free hit of its own, if it has one): three
    # functions of one shape (dfbhd.exe: the vbase
    # destructors ??_D of basic_ifstream in particle.obj and of strstream
    # in particle.obj and tiles.obj) at two shipped addresses, where the
    # name order put the unlinked copy of particle.obj at the address of
    # basic_ifstream, and dropped basic_ifstream. Placed, a wrong one of
    # these is then moved by what it calls (_verify_shape_hits); an
    # unlinked copy is never checked so.
    for n in displaced:
        code, mask = funcs[n]
        fresh = [h for h in all_hits.get(n, []) if h not in matched]
        if not fresh and _linked(n):
            fresh = [h for h in all_hits.get(n, [])
                     if PLACED_SYMS.get((label, h)) not in (None, n) and
                     not _linked(PLACED_SYMS[(label, h)])]
        if len(fresh) > 1:
            at_start = [h for h in fresh if h in start_set]
            if at_start:
                fresh = at_start
        if n in from_lib:
            anc = anchors.get(_lib_of(n))
        else:
            anc = obj_anchors.get(_lib_of(n)) if _obj_local(n) else None
        if anc and len(fresh) > 1:
            fresh.sort(key=lambda h: min(abs(h - a) for a in anc))
        if fresh:
            if n in unpadded and not list(find(text, tva, code, mask)):
                code, mask = unpadded[n]
            prev = PLACED_SYMS.get((label, fresh[0]))
            if prev is not None and prev != n:
                displaced.append(prev)  # (an unlinked copy, above)
            matched[fresh[0]] = len(code)
            PLACED_SYMS[(label, fresh[0])] = n
            CROWDED[label].pop(n, None)
        elif all_hits.get(n):
            # (no hit: the long look-alike pass can still give it one)
            CROWDED[label][n] = all_hits[n][0]

    # Matches may not overlap. find() admits a hit at any offset, so a short
    # body's masked shape can recur inside a longer function another of ours
    # already matched in full (an 8-byte HostSession wrapper inside
    # CClassMgr::Init): both cannot be shipped functions, and counting both
    # counts those bytes twice. Each byte of the image is credited once:
    # matches are taken in order of evidence -- placed at the address its
    # name gives, then at an enumerated function start, then anywhere --
    # longest first, and one that intersects a match already taken is
    # dropped (but see the shared tail in _resolve_overlaps); its function
    # then takes its next free hit that intersects nothing, if it has one.
    _resolve_overlaps(label, matched, placed, start_set, funcs, all_hits,
                      unpadded, find, text, tva)

    # A library linked into an image is one contiguous block of it, so a
    # library function's hit strictly inside another matched function is a
    # coincidence. Drop those, and let the library's unanchorable functions
    # claim addresses by shape only inside the span its anchored functions
    # occupy.
    lib_span = {}
    for at in [a for a in matched if PLACED_SYMS.get((label, a)) in from_lib]:
        if any(b < at < b + m for b, m in matched.items() if b != at):
            del matched[at]
            del PLACED_SYMS[(label, at)]
            continue
        mod, sym = _lib_of(PLACED_SYMS[(label, at)]), PLACED_SYMS[(label, at)].split(":", 1)[1]
        if "?$" in sym or sym.startswith(("??_G", "??_D")):
            # template instances, deleting dtors and the iostream classes'
            # vbase dtors are emitted by every object that uses them and fold
            # anywhere; they place nothing
            continue
        l0, h0 = lib_span.get(mod, (at, at))
        lib_span[mod] = (min(l0, at), max(h0, at + matched[at]))
    for n in [n for n in tiny if n in from_lib]:
        mod = _lib_of(n)
        if mod not in lib_span and mod not in lib_range:
            del tiny[n]
    # With lib_block, a library's block also takes in the unmatched
    # addresses around its anchored span, up to the nearest function matched
    # from anything else (or the end of .text): a library's first or last
    # function can be one too short to anchor, and the span alone leaves it
    # no address to claim.
    lib_block = dict(lib_span)
    if tgt.get("lib_block"):
        def foreign(a, mod):
            return _lib_of(PLACED_SYMS.get((label, a)) or "") != mod
        order = sorted(matched)
        for mod, (l0, h0) in lib_span.items():
            below = [a + matched[a] for a in order if a < l0 and foreign(a, mod)]
            above = [a for a in order if a >= h0 and foreign(a, mod)]
            lib_block[mod] = (max(below) if below else tva,
                              min(above) if above else tva + len(text))

    lit_nowhere = _verify_literals(
        tgt, label, matched, placed, funcs, from_lib, rkinds, all_hits,
        mapfile, pe, text, tva, start_set, unpadded,
        lambda n: obj_anchors.get(_lib_of(n), ()) if _obj_local(n) else ())
    _verify_shape_hits(tgt, label, matched, placed, funcs, from_lib, rkinds,
                       all_hits, mapfile, pe, text, tva, start_set)
    long_nowhere, long_left = _verify_long_hits(tgt, label, matched, placed, funcs,
                                     from_lib, rkinds, all_hits, mapfile, pe,
                                     text, tva, start_set)
    _verify_shape_hits(tgt, label, matched, placed, funcs, from_lib, rkinds,
                       all_hits, mapfile, pe, text, tva, start_set, again=True)
    # A function every hit of which a literal refutes, and that no later
    # pass placed, is identical nowhere too: its bytes occur, but what it
    # names is not there. Before, it was neither paired nor unplaced, and
    # the shipped function it is stayed unwritten. It pairs as near, at
    # one of its own hits first, as the long look-alikes do.
    now_placed = {n for (lb, _a), n in PLACED_SYMS.items() if lb == label}
    long_nowhere = set(long_nowhere) | {
        n for n in lit_nowhere if n not in now_placed}

    # A function of ours matched where the enumeration has no start is a
    # start it missed (a function reached only through a thunk or a table
    # it cannot see: the incremental link's jump table, an initializer
    # called through atexit): the row it lies in ends there. Left whole, the
    # row would count the matched bytes a second time, as unwritten, and
    # be too long for the function that really starts there to place.
    for m in sorted(matched):
        if m in start_set:
            continue
        i = bisect.bisect_right(starts, m) - 1
        if i < 0:
            continue
        a = starts[i]
        if a < m < a + sizes.get(a, 0) and a not in matched:
            hi = m - tva
            while hi > a - tva and text[hi - 1] in (0x90, 0xCC):
                hi -= 1
            sizes[a] = hi - (a - tva)

    # Second oracle (linked_oracle): our own whole-image link (True: the
    # bytes anywhere in it; "same-address": only at the function's own
    # address, see below). exematch has
    # to mask relocation bytes because it compares an unlinked .obj, which
    # leaves the global initializer COMDATs -- two unmasked opcodes each --
    # unverifiable. In a linked image those relocations are resolved, so a
    # function built purely from relative displacements can be compared
    # byte for byte with nothing masked at all.
    linked = None
    linked_ours = set()    # our link's addresses whose code those matches are
    if linked_path and os.path.exists(os.path.join(REPO, linked_path)):
        _li = EnumImage(os.path.join(REPO, linked_path))
        linked, ltva = _li.text, _li.tlo

    # Enumeration finds some starts that are not functions: exception-handler
    # funclets and jump islands inside a function we have already matched, and
    # the odd 1-byte fragment left by the padding carve. Anything strictly
    # inside a matched function's span is one of those, not a target.
    inside = set()
    for a, n in matched.items():
        i = bisect.bisect_right(starts, a)
        while i < len(starts) and starts[i] < a + n:
            inside.add(starts[i])
            i += 1
    starts = [a for a in starts if a not in inside]

    if linked is not None:
        # linked_oracle="same-address": the bytes must be our link's at the
        # same address, not merely somewhere in it. With the layouts agreeing
        # there, every rel32 in the function names the same target as the
        # retail one does; a copy of the bytes elsewhere proves nothing
        # (the same short body is often several functions).
        same_addr = tgt.get("linked_oracle") == "same-address"
        for a in starts:
            if a in matched or not in_app(tgt, a):
                continue
            n = sizes.get(a, 0)
            if n < 1:
                continue
            b = text[a - tva : a - tva + n]
            if same_addr:
                o = a - ltva
                if b and 0 <= o and linked[o:o + n] == b:
                    matched[a] = n
                    linked_ours.add(a)
                    LINKED_AT[(label, a)] = a
                continue
            if b and b in linked:
                matched[a] = n
                # the function of ours the bytes are: the one at the same
                # address when the layouts agree there (several functions
                # can have these bytes), else the first
                o = a - ltva
                linked_ours.add(a if linked[o:o + n] == b else ltva + linked.find(b))
                LINKED_AT[(label, a)] = a if linked[o:o + n] == b else ltva + linked.find(b)

    # Global-initializer COMDATs ($E thunks, the ??__E constructors and the
    # atexit registrations) are almost entirely relocation bytes: a `call
    # rel32; jmp rel32` pair leaves two unmasked opcodes, which anchors
    # nowhere. They cannot be verified by this oracle even when the source is
    # certainly right. Claim them by shape instead -- each of our unanchorable
    # functions takes one distinct shipped address whose bytes agree outside
    # the mask -- and score them "small": reconstructed, not verified.
    small = set()
    placed_small = set()

    def own_first(n):
        """A symbol named for its address tries that address first, as the
        exact-match placement above does -- a 6-byte `mov <g>,%eax ; ret` or
        a 1-byte `ret` fits every other one of its shape, and taking the
        first in address order steals a sibling's."""
        a0 = _own_addr(tgt, n, funcs)
        if a0 is not None and a0 in start_set:
            return [a0] + [a for a in starts if a != a0]
        return starts

    # Relocation-free functions first: those bytes are the whole function, so
    # a shape match is exact, while one with a relocation (`mov eax, <addr>;
    # ret`) fits every sibling of its shape. In name order the second kind
    # could take the address of the first.
    # A copy our link did not keep (a COMDAT duplicate, or one /OPT:ICF
    # folded into another object's identical function) is not in our image:
    # the copies the map names are tried first, so that what is placed
    # where can be verified through our image (_linked, above). Which
    # object's copy the linker keeps for a folded group changes with any
    # function added to or removed from the link.
    for n, (code, mask) in sorted(tiny.items(),
                                  key=lambda kv: (len(kv[1][1]) > 0,
                                                  not _linked(kv[0]), kv[0])):
        # a COMDAT is padded out to alignment; the function is what precedes it
        end = len(code)
        while end > 0 and code[end - 1] in (0x90, 0xCC):
            end -= 1
        for a in own_first(n):
            if a in matched or a in small or not in_app(tgt, a):
                continue
            if n in from_lib:
                mod = _lib_of(n)
                l0, h0 = lib_range.get(mod) or lib_block[mod]
                if not l0 <= a < h0:
                    continue
            if sizes.get(a) != end:            # same length, exactly
                continue
            off = a - tva
            if all(i in mask or text[off + i] == code[i] for i in range(end)) \
                    and selfrefs_hold(text, tva, off, mask, end, rebased(a)):
                small.add(a)
                placed_small.add(n)
                SMALL_SYMS[(label, a)] = n
                break

    # icl pads with multi-byte lea-nops as well as 0x90: a 1-byte `ret`
    # followed by `90 8d b4 26 ..` keeps a 16-byte extent once only
    # 0x90/0xCC are stripped, so the same-length test above can never pass
    # for it. A second pass, for the tiny functions the first one left
    # unplaced only, compares the bodies with that padding stripped on both
    # sides.
    if icl:
        for n, (code, mask) in sorted(tiny.items()):
            if n in placed_small or n in from_lib:
                continue
            end = len(strip_pad(bytes(code)))
            for a in own_first(n):
                if a in matched or a in small or not in_app(tgt, a):
                    continue
                off = a - tva
                body = strip_pad(bytes(text[off:off + sizes.get(a, 0)]))
                if len(body) != end:
                    continue
                if all(i in mask or text[off + i] == code[i]
                       for i in range(end)) and \
                        selfrefs_hold(text, tva, off, mask, end,
                                      rebased(a)):
                    small.add(a)
                    placed_small.add(n)
                    SMALL_SYMS[(label, a)] = n
                    break

    # A function we wrote that does not match still corresponds to a shipped
    # address, and leaving that address in "todo" says we have no source for it
    # when we do. Pair each unmatched object function with its best remaining
    # candidate: same length to within 15%, and at least half the unmasked
    # bytes equal. This only ever relabels todo -> near; it never claims a
    # match.
    def tail(buf, i, j):
        """The callee-pop epilogue: `ret` or `ret imm16`, whichever ends it.

        Never a relocation, and a hard ABI fact -- two functions that pop
        different argument bytes cannot be the same function however much
        of their prologue coincides. On small functions that is most of the
        discriminating signal there is, because masking removes the rest.
        """
        if j - i >= 3 and buf[j - 3] == 0xC2:
            return bytes(buf[j - 3:j])
        if j - i >= 1 and buf[j - 1] == 0xC3:
            return b"\xc3"
        return None

    paired = {}
    occurs = {}        # symbol -> its bytes occur somewhere in the image
    rejected = 0
    # A function of a separately scored library whose bytes are found
    # nowhere is one its own library's score has as near: the shipped
    # .lib's copy is what the image links, so pair it the same way, but
    # only inside its library's block and only if our own link has it.
    lib_near_ok = set()
    if tgt.get("lib_block"):
        layout_syms = {sym for (_o, sym) in (_our_layout(mapfile) or {})}
        # (a static function's name carries its object, `name@<obj>.obj`,
        # where our .map has the bare name)
        lib_near_ok = {n for n in funcs if n in from_lib and
                       _lib_of(n) in lib_block and
                       re.sub(r"@[^@]+\.obj$", "", n.split(":", 1)[1])
                       in layout_syms}

    def near_best(n, code, mask, taken=()):
        """The shipped start a function of ours whose bytes occur nowhere
        pairs with as near, by content (see below): (address or None,
        whether the pairing holds, our length without padding)."""
        nonlocal rejected
        end = len(code)
        while end > 0 and code[end - 1] in (0x90, 0xCC):
            end -= 1
        best, best_rank, best_ok = None, 0.0, False
        # A symbol named for its address is tried THERE first, as own_first
        # does for the exact and small placements -- a large function whose
        # bytes differ mostly by register choice can agree with its own
        # address on fewer bytes than with an unrelated one.
        a0 = _own_addr(tgt, n, funcs)
        cand = starts
        if a0 is not None and a0 in start_set:
            cand = [a0] + [a for a in starts if a != a0]
        blk = lib_block.get(_lib_of(n)) if n in from_lib else None
        for a in cand:
            if a in matched or a in paired or a in taken or \
                    not in_app(tgt, a):
                continue
            if blk and not blk[0] <= a < blk[1]:
                continue
            m = sizes.get(a, 0)
            if not m or abs(m - end) > 0.15 * max(m, end):
                continue
            off, k = a - tva, min(m, end)
            pfx = 0
            while pfx < k and (pfx in mask or text[off + pfx] == code[pfx]):
                pfx += 1
            same = sum(1 for i in range(k)
                       if i not in mask and text[off + i] == code[i])
            den = sum(1 for i in range(k) if i not in mask) or 1
            agree = same / den
            rank = max(agree, pfx / max(k, 1))
            if rank > best_rank:
                # either a shared 16-byte opening -- far more than two
                # unrelated functions with similar prologues manage -- or
                # most of the body agreeing, with the length lining up too.
                # Both then have to survive the epilogue and have enough
                # unmasked bytes for the ratio above to have meant
                # anything: a dozen agreeing bytes out of a dozen is a
                # calling convention, not a function.
                ok = (pfx >= 16 or agree >= 0.5) and den >= 12
                # The shipped row's extent runs to the next start, so in an
                # icl image it still carries the multi-byte nop padding:
                # `tail` would see no `ret`. Strip that padding first, as
                # `code` is.
                m_end = off + m
                if icl:
                    m_end = off + len(strip_pad(text[off:off + m]))
                ours, theirs = tail(code, 0, end), tail(text, off, m_end)
                if ok and ours is not None and ours != theirs:
                    ok = False
                    rejected += 1
                best, best_rank, best_ok = a, rank, ok
            if a == a0:
                ok0 = (pfx >= 16 or agree >= 0.5) and den >= 12
                o0, t0 = tail(code, 0, end), tail(text, off, off + m)
                if ok0 and (o0 is None or o0 == t0):
                    best, best_rank, best_ok = a, rank, True
                    break
        return best, best_ok, end

    near_todo = []
    for n, (code, mask) in sorted(funcs.items()):
        if len(code) - len(mask) < 8 or \
                (n in from_lib and n not in lib_near_ok):
            continue
        # (a long look-alike every hit of which names other things than
        # ours, _verify_long_hits, is identical nowhere: near at best)
        occurs[n] = n not in long_nowhere and (
            bool(list(find(text, tva, code, mask))) or bool(
                n in unpadded and list(find(text, tva, *unpadded[n]))))
        if not occurs[n]:
            near_todo.append(n)
    # A COMDAT (a template's member, an inline) is one function however many
    # objects carry a copy: the linker keeps one. Each object compiles its
    # own copy, though, and one object's can come out differently (another
    # inlining budget), so one copy can occur nowhere while another (the
    # one our link kept, usually) is identical. Such a copy is not some
    # other shipped function: pairing it as near only takes the slot of the
    # function that is there. (Per-object names -- `_$E12`, ??__E/??__F --
    # and statics, `name@<obj>.obj`, are distinct functions: they keep
    # their own.)
    def _shared(n):
        sym = n.split(":", 1)[-1]
        return None if re.match(r"_?\$E|\?\?__[EF]", sym) or \
            re.search(r"@[^@]+\.obj$", sym) else sym
    found_syms = {_shared(n) for n, o in occurs.items() if o} - {None}
    # Only the functions our link keeps pair here. One our link leaves out
    # (/OPT:REF removed it, as nothing of ours calls it yet, or it is the
    # copy of a COMDAT that another object supplies) has no address in our
    # image: no reference, no position and no relocation can confirm where
    # it ships, only its bytes. Paired here, it took an address that the
    # functions of our link pair with by reference or by position (below),
    # and those were then unplaced: Tron 2.0 Object.lto's
    # CLightCycleGameData::Load, not in our link, paired with 0x10039c30
    # by content, and CDisc::HandleDeadlyDeflect, which our link puts
    # there by position, stayed unplaced. So such a function pairs last
    # (unlinked_near, after the join), with an address nothing of our
    # link claims.
    unlinked_near = []
    long_paired = set()
    # An address that a function of ours names (sub_<addr>, own_symbols,
    # own_names) is that function's: a look-alike does not get it by content,
    # and the function itself does not pair somewhere else. The destructors
    # of the classes of one game are a few shapes (a vtable store, an EH
    # frame, one or two calls), and an unrelated constructor took the
    # address of one of them in the KISS object.lto: the deleting destructor
    # that calls it was then "contradicted", and both were unwritten. What
    # content does not place there, the join places by name, below.
    named_at = {}
    for n in near_todo:
        if _shared(n) in found_syms or not _linked(n):
            continue
        a = _own_addr(tgt, n, funcs)
        if a in start_set and a not in matched and a not in small and \
                in_app(tgt, a):
            named_at.setdefault(a, n)
    named = set(named_at)
    for n in sorted(near_todo):
        code, mask = funcs[n]
        if _shared(n) in found_syms:
            continue
        # (copies of one long look-alike: one pairs)
        if n in long_nowhere and _shared(n) in long_paired:
            continue
        if not _linked(n):
            unlinked_near.append(n)
            continue
        # (a long look-alike identical nowhere pairs at its own hits
        # first: those are its bytes)
        own = _own_addr(tgt, n, funcs)
        own = own if own in named and own not in paired else None
        best, best_ok, end = near_best(
            n, code, mask, taken=(long_left - set(all_hits.get(n, ()))
            if n in long_nowhere else long_left) | (named - {own}))
        if own is not None and best != own:
            continue            # the join's, by name
        if best is not None and best_ok:
            paired[best] = n
            NEAR_PAIRS.append((label, best, sizes.get(best, 0), n, end))
            if n in long_nowhere:
                long_paired.add(_shared(n))
    if rejected:
        print(f"  {label}: {rejected} candidate pairing(s) rejected on "
              f"argument-pop mismatch", file=sys.stderr)

    # THE JOIN. The passes above pair by content, so a function we wrote
    # whose bytes came out too different -- other registers, another block
    # order, a member offset -- is left with no shipped address, and the
    # shipped function it IS is left looking unwritten: one function, two
    # rows, counted on both sides. Our image links the same objects in the
    # same order as the shipped one (that is why the identical functions line
    # up), so place such functions by POSITION instead: take every function
    # already placed (identical, small or near) as an anchor -- its address
    # in our link (our .map) beside its shipped address -- keep the longest
    # chain of anchors whose order agrees in both images, and in each gap
    # between two neighbouring anchors align our unplaced functions with the
    # unpaired shipped ones in order, by size (_align: within a factor of
    # two). A function placed this way is "near": written and placed, not
    # yet identical.
    layout = _our_layout(mapfile)
    ours_at = {}       # symbol -> our address
    if layout:
        for n in funcs:
            if n in from_lib or ":" not in n:
                continue
            mod, sym = n.split(":", 1)
            a = layout.get((mod.lower(), sym))
            if a is not None:
                ours_at[n] = a
        for n in list(unreadable) + list(discarded):
            mod, sym = n.split(":", 1)
            if (mod.lower(), sym) in layout:
                ours_at[n] = layout[(mod.lower(), sym)]
    placed_at = {}     # symbol -> shipped address
    for (lb, a), n in PLACED_SYMS.items():
        if lb == label and a in matched:
            placed_at[n] = a
    for (lb, a), n in SMALL_SYMS.items():
        if lb == label and a in small:
            placed_at[n] = a
    for a, n in paired.items():
        placed_at[n] = a
    our_placed = {ours_at[n] for n in placed_at if n in ours_at} | linked_ours

    # BY REFERENCE. An identical function is the same code in both images,
    # so every relocated operand in it names the same thing in both: the
    # dword our link wrote there is a symbol's address in our image, and the
    # shipped dword at the same offset is that symbol's shipped address (a
    # rel32 call or jump: the target the displacement reaches). That pairs
    # functions whose bytes cannot: a callee that compiled to twice or half
    # the shipped size, or a one-line wrapper among a dozen of the same
    # shape. A reference to a vtable pairs it with the shipped table, and the
    # two tables then pair slot for slot -- a slot's position is fixed by the
    # class declaration, whatever its function compiled to. Evidence that
    # disagrees with itself (one of our addresses seen with two shipped
    # ones, or the reverse) is dropped. A function placed this way is
    # "near"; it takes a shipped address no function is identical or small
    # at, and displaces a near pairing only when the function paired there
    # has no reference saying so.
    by_ref = 0
    verified = {}
    icf_fold = None    # symbol -> what our code is, when /OPT:ICF would fold
    our_img = built_image(tgt) if ours_at else None
    if our_img:
        ope = Pe(os.path.join(REPO, our_img))
        otva, otvs, otrp = ope.secs[".text"]

        def dword(p, va):
            o = p.va2off(va)
            return struct.unpack_from("<I", p.d, o)[0] \
                if o is not None and o + 4 <= len(p.d) else None

        seen_o, seen_s = {}, {}
        for n, sa in placed_at.items():
            if sa not in matched or n not in ours_at:
                continue
            oa, (code, mask) = ours_at[n], funcs[n]
            i = 0
            while i + 4 <= len(code):
                if not all(j in mask for j in range(i, i + 4)):
                    i += 1
                    continue
                ov, sv = dword(ope, oa + i), dword(pe, sa + i)
                if ov is None or sv is None:
                    break
                op = code[i - 1] if i else None
                if op in (0xE8, 0xE9) or (i >= 2 and code[i - 2] == 0x0F
                                          and op is not None
                                          and 0x80 <= op <= 0x8F):
                    ov = (oa + i + 4 + ov) & 0xFFFFFFFF
                    sv = (sa + i + 4 + sv) & 0xFFFFFFFF
                seen_o.setdefault(ov, set()).add(sv)
                seen_s.setdefault(sv, set()).add(ov)
                i += 4
        ref = {ov: next(iter(svs)) for ov, svs in seen_o.items()
               if len(svs) == 1 and len(seen_s[next(iter(svs))]) == 1}

        at_ours = {}
        for n, a in ours_at.items():
            at_ours.setdefault(a, []).append(n)
        start_ok = set(starts) | set(matched)
        claimed_by = {}           # shipped address -> symbol, from evidence
        claimed_names = set()

        def evidence(oa, sa):
            if sa not in start_ok or not (in_app(tgt, sa) or _in(
                    tgt.get("compiler_output") or (), sa)):
                return
            if sa in matched or sa in small:
                return
            names = [n for n in at_ours.get(oa, ())
                     if n not in from_lib and n not in discarded]
            if not names:
                return
            if any(n in placed_at and placed_at[n] in matched or
                   n in placed_at and placed_at[n] in small for n in names):
                return
            n = sorted(names)[0]
            if sa in claimed_by or n in claimed_names:
                return
            # a name that says where it ships (sub_<addr>, own_symbols,
            # own_names) outranks a reference: look-alike callers, paired
            # among themselves by position, refer to each other's callees
            pin = _own_addr(tgt, n, funcs)
            if pin is not None and pin != sa:
                return
            claimed_by[sa] = n
            claimed_names.add(n)

        for ov, sv in sorted(ref.items()):
            if otva <= ov < otva + otvs:
                evidence(ov, sv)
        # the vtables: our ??_7 symbols' extents from the map, slot by slot
        vt = []
        if mapfile:
            allsyms = []
            for line in open(os.path.join(REPO, mapfile), errors="replace"):
                p = line.split()
                if len(p) >= 4 and re.fullmatch(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{8}",
                                                p[0]) and \
                        re.fullmatch(r"[0-9a-fA-F]{8}", p[2]):
                    allsyms.append((int(p[2], 16), p[1]))
            allsyms.sort()
            addrs = [a for a, _s in allsyms]
            # A table nothing identical refers to (its constructor inlined
            # into an initializer, say) is found by its slots instead: the
            # shipped table is where the functions of ours already placed
            # identical stand at the same slots -- at least two of them, and
            # more agreeing than disagreeing.
            where_s = None
            for a, s in allsyms:
                if not s.startswith("??_7"):
                    continue
                j = bisect.bisect_right(addrs, a)
                end = addrs[j] if j < len(addrs) else a + 4 * 4096
                nslots = (end - a) // 4
                if a in ref:
                    vt.append((a, ref[a], nslots))
                    continue
                if where_s is None:
                    where_s = {}
                    for sname, (sva, svs, srp) in pe.secs.items():
                        if sname == ".text":
                            continue
                        raw = pe.rawsz.get(sname, svs)
                        for o in range(0, min(svs, raw) - 3, 4):
                            v = struct.unpack_from("<I", pe.d, srp + o)[0]
                            if tva <= v < tva + tvs:
                                where_s.setdefault(v, []).append(sva + o)
                slot_ident = []
                for k in range(nslots):
                    ov = dword(ope, a + 4 * k)
                    if ov is None or not (otva <= ov < otva + otvs):
                        break
                    sas = {placed_at[n] for n in at_ours.get(ov, ())
                           if n in placed_at and placed_at[n] in matched}
                    if len(sas) == 1:
                        slot_ident.append((k, sas.pop()))
                votes = {}
                for k, sa in slot_ident:
                    for p in where_s.get(sa, ()):
                        votes[p - 4 * k] = votes.get(p - 4 * k, 0) + 1
                if not votes:
                    continue
                base = max(sorted(votes), key=lambda b: votes[b])
                bad = sum(1 for k, sa in slot_ident
                          if dword(pe, base + 4 * k) != sa)
                # Slots a class inherits unchanged are the same functions in
                # every sibling's table: when another table gets as many
                # votes, the slots cannot say which is ours (Primal Hunt's
                # CProjectile subclasses, once CProjectile's own virtuals
                # are identical, all vote alike), so nothing is placed.
                tied = sum(1 for b in votes if votes[b] == votes[base]) > 1
                if votes[base] >= 2 and votes[base] > bad and not tied:
                    vt.append((a, base, nslots))
        for oa, sa, nslots in vt:
            for k in range(nslots):
                ov, sv = dword(ope, oa + 4 * k), dword(pe, sa + 4 * k)
                if ov is None or sv is None or \
                        not (otva <= ov < otva + otvs) or \
                        not (tva <= sv < tva + tvs):
                    break
                evidence(ov, sv)
        displaced_near = []
        for sa, n in sorted(claimed_by.items()):
            if n in placed_at and placed_at[n] == sa:
                continue
            old = paired.get(sa)
            if old is not None and old in claimed_names:
                continue
            if old is not None:
                del paired[sa]
                placed_at.pop(old, None)
                displaced_near.append(old)
            if n in placed_at:
                b = placed_at.pop(n)
                if paired.get(b) == n:
                    del paired[b]
            NEAR_PAIRS[:] = [r for r in NEAR_PAIRS if not (
                r[0] == label and (r[1] == sa or r[3] == n))]
            paired[sa] = n
            placed_at[n] = sa
            NEAR_PAIRS.append((label, sa, sizes.get(sa, 0), n,
                               len(bytes(funcs[n][0]).rstrip(b"\x90\xcc"))))
            by_ref += 1
        # A content pairing a reference displaced was the best of equals as
        # often as not: a function whose shape recurs (CMarineWepChooser's
        # NextWeapon and PrevWeapon differ only in the table they index, a
        # masked operand) took the first look-alike, and the reference
        # gives that one to its own function. The displaced function pairs
        # again, by content, among the addresses nothing is placed at yet
        # (by content, by position or by reference).
        taken_now = set(placed_at.values())
        for old in displaced_near:
            # (not a template instance or deleting destructor: emitted by
            # every object that uses it, its look-alikes are anywhere, and
            # the position join below places it better)
            # (and only one our own link puts in our image: a function our
            # link leaves out has no address of ours, and pairing it would
            # place code that isn't in the image)
            if old in placed_at or not _obj_local(old) or old not in ours_at:
                continue
            best, best_ok, end = near_best(old, *funcs[old],
                                           taken=taken_now)
            if best is not None and best_ok:
                taken_now.add(best)
                paired[best] = old
                placed_at[old] = best
                NEAR_PAIRS.append((label, best, sizes.get(best, 0), old, end))
        our_placed = {ours_at[n] for n in placed_at if n in ours_at} | \
            linked_ours
        if by_ref:
            print(f"  {label}: placed {by_ref} by reference", file=sys.stderr)

        # VERIFYING THE SMALL ONES. A `small` function's bytes are almost
        # all relocations, so the masked comparison says nothing -- but in
        # the two LINKED images the relocations are resolved, and what each
        # one names can be compared through a mapping of our addresses to
        # the shipped ones. The mapping is built only from what is already
        # proven: the relocated operands of the identical functions (the
        # COFF relocation's type says what the dword is: an address, or a
        # rel32 displacement whose target is the address), the identical
        # functions' own addresses, the slots of the vtables those operands
        # pair, and the import slots, which both images name. One of our
        # addresses seen with two shipped ones, or the reverse, is a
        # contradiction and maps nothing. A short function of ours whose
        # unmasked bytes match a shipped function of exactly its length,
        # and whose EVERY relocated operand maps to the shipped operand at
        # the same offset, is identical. Its own address then maps too, so
        # the pass repeats until nothing new is proven (an initializer
        # thunk calls a constructor that is itself small).
        #
        # Where it is tried: at the shipped address its own address maps to
        # (a call from identical code, a vtable slot), at the address the
        # shape placed it, and, when every operand maps, at any shipped
        # function of its length -- a shape recurring a dozen times was
        # placed at an arbitrary one of them, and the operands say which.
        # A function placed small that verifies nowhere is REFUTED if one
        # of its operands at its placement maps elsewhere (the shipped
        # operand is a different thing of ours, or ours names something
        # else in the shipped image): a real difference, or the wrong
        # placement. Otherwise it stays small: not everything it names is
        # known.
        s_lo, s_hi = tva, tva + len(text)
        # (an image scored twice, for its remainders: the second run's)
        SMALL_REFUTED[:] = [r for r in SMALL_REFUTED if r[0] != label]

        # An operand of OUR image outside its sections names nothing: a link
        # made with /FORCE (one of an engine still missing functions) gives
        # every unresolved symbol the address of the image's base, RVA 0
        # (VC6's link 6.00.8447: our lithtech.exe's calls to unresolved
        # functions all reach 0x00400000), so the operand is the base or the
        # base plus the relocation's addend (a DIR32 to `sym+8`), in the
        # headers. Taken as an address, every unresolved symbol would be
        # one and the same thing: an identical function's call to one of
        # them would map the base to its shipped callee, and then any small
        # function calling ANY unresolved symbol there would "verify" (or
        # be refuted by a symbol that is merely missing). Such an operand
        # is unknown -- never noted in the mapping, never proof.
        o_secs = [(sva, sva + vs) for sva, vs, _rp in ope.secs.values()]

        def operand(which, fa, off, kind):
            if which is pe and s_lo <= fa + off < s_hi - 3:
                v = struct.unpack_from("<I", text, fa + off - tva)[0]
            else:
                v = dword(which, fa + off)
            if v is None:
                return None
            if kind == 0x14:                    # REL32
                r = (fa + off + 4 + v) & 0xFFFFFFFF
            elif kind == 0x06:                  # DIR32
                r = v
            elif kind == 0x07:                  # DIR32NB, an RVA
                r = (v + which.base) & 0xFFFFFFFF
            else:
                return None
            if which is ope and not any(lo <= r < hi for lo, hi in o_secs):
                return None
            return r

        def blen(n):
            code = funcs[n][0]
            end = len(code)
            while end > 0 and code[end - 1] in (0x90, 0xCC):
                end -= 1
            return len(strip_pad(bytes(code[:end]))) if icl else end

        def imports_by_name(p):
            out, dup = {}, set()
            for slot, nm in p.imports().items():
                if not nm or nm.endswith("…") or nm.endswith("!None"):
                    continue
                if nm in out:
                    dup.add(nm)
                out[nm] = slot
            return {k: v for k, v in out.items() if k not in dup}

        o_imp, s_imp = imports_by_name(ope), imports_by_name(pe)

        # IDENTICAL CODE FOLDING. The shipped links fold functions whose
        # code is the same, byte for byte with every relocation naming the
        # same thing (/OPT:ICF): the trivial destructors of a dozen
        # CSpecialFX classes are one function at CShell.dll 0x10111590.
        # Our scoring links do not fold. So one shipped address stands for
        # several of ours, and is seen with each of them: as a
        # contradiction, it mapped nothing. It maps when those functions of
        # ours are one function by that rule -- the same bytes, the same
        # relocations at the same offsets, and every relocation's target in
        # our image the same. (A relocation whose target is not in our
        # image's sections proves nothing: not the same.)
        def icf_fold_key(n):
            if n not in ours_at or n not in funcs:
                return None
            code, mask = funcs[n]
            end = blen(n)
            rk = rkinds.get(n, {})
            tgts = []
            for off, kind in sorted(rk.items()):
                if off >= end:
                    continue
                v = operand(ope, ours_at[n], off, kind)
                if v is None:
                    return None
                tgts.append((off, kind, v))
            return (bytes(code[:end]),
                    tuple(sorted(i for i in mask if i < end)), tuple(tgts))
        icf_fold = icf_fold_key
        # Our address of each function, for the verification below, also
        # of a copy the map lists under another object: a COMDAT another
        # object's copy stands for, or a body /OPT:ICF folded into another
        # object's identical one (_ours_at: where our image's bytes are
        # this copy's). DEdit's PrePoly.obj GenRemoveAll<CPolyVert> is
        # EditBrush.obj's GenRemoveAll<CEditVert> in our image, and has a
        # shipped copy of its own.
        ours_v = dict(_ours_at(funcs, from_lib, layout, ope))
        ours_v.update(ours_at)
        # (the addresses our map gives several names: /OPT:ICF)
        _names_at = {}
        for _a, _s in _map_symbols(mapfile) if mapfile else ():
            _names_at.setdefault(_a, set()).add(_s)
        map_folded = {a for a, ns in _names_at.items() if len(ns) > 1}
        _icf_seen = {}

        def icf_same(ovs):
            key = frozenset(ovs)
            if key not in _icf_seen:
                ks = set()
                for ov in ovs:
                    ns = [n for n in at_ours.get(ov, ()) if n in funcs]
                    k = icf_fold_key(ns[0]) if ns else None
                    ks.add(k)
                _icf_seen[key] = None not in ks and len(ks) == 1
            return _icf_seen[key]
        verified = {}          # shipped address -> ours, verified here
        outside_sym = _outside_test(mapfile)
        ident_n = {n: sa for n, sa in placed_at.items()
                   if sa in matched and n in ours_at}

        def mapping():
            fwd, rev, cnt = {}, {}, {}

            def note(ov, sv):
                fwd.setdefault(ov, set()).add(sv)
                rev.setdefault(sv, set()).add(ov)
                cnt[(ov, sv)] = cnt.get((ov, sv), 0) + 1

            for n, sa in ident_n.items():
                oa = ours_v[n]
                note(oa, sa)
                for off, kind in rkinds.get(n, {}).items():
                    ov = operand(ope, oa, off, kind)
                    sv = operand(pe, sa, off, kind)
                    if ov is not None and sv is not None and \
                            not outside_sym(n, off, ov):
                        note(ov, sv)
            for nm, slot in o_imp.items():
                if nm in s_imp:
                    note(slot, s_imp[nm])

            def unique(f, r):
                return {o: next(iter(ss)) for o, ss in f.items()
                        if len(ss) == 1 and (len(r[next(iter(ss))]) == 1 or
                                             icf_same(r[next(iter(ss))]))}
            m = unique(fwd, rev)
            # the vtables the operands pair, slot by slot
            for oa, sa, nslots in vt:
                if m.get(oa) != sa:
                    continue
                for k in range(nslots):
                    ov, sv = dword(ope, oa + 4 * k), dword(pe, sa + 4 * k)
                    if ov is None or sv is None or \
                            not (otva <= ov < otva + otvs) or \
                            not (tva <= sv < tva + tvs):
                        break
                    note(ov, sv)
            m = _Mapping(unique(fwd, rev))
            m.names = _name_map(ident_n.items())
            m.inv = {sv: ov for ov, sv in sorted(m.items())}
            m.fwd, m.rev, m.cnt = fwd, rev, cnt
            return m, set(m.values())

        def check(n, sa, m, seen_s):
            """'ok', 'refuted' (with the offset), 'unmapped' or 'bytes'."""
            r = _check(n, sa, m, seen_s)
            if sa in small_why:
                print("    small at", hex(sa), n, r, file=sys.stderr)
            return r

        small_why = {int(w, 16) for w in os.environ.get(
            "PROGRESS_LONG_WHY", "").split(",") if w}

        def _check(n, sa, m, seen_s):
            if not fits_at(n, sa):
                return "bytes", None
            end = blen(n)
            oa, res = ours_v[n], ("ok", None)
            for off, kind in sorted(rkinds.get(n, {}).items()):
                if off >= end:
                    continue
                ov = operand(ope, oa, off, kind)
                sv = operand(pe, sa, off, kind)
                if ov is None or sv is None or outside_sym(n, off, ov):
                    # (an array's end: no evidence, either way)
                    res = ("unmapped", None)
                    continue
                if ov not in m and folded_o(ov):
                    # (an address our /OPT:ICF gave to several functions:
                    # the function the relocation names, where it is
                    # placed identical)
                    v = _by_name(m, RELOC_TARGETS.get(n, {}).get(
                        off, (None,))[0], _names_at[ov], sv)
                    if v is None and (icf_there(m, ov, sv, seen_s) or
                                      voted(m, ov, sv)):
                        continue
                    if v is None:
                        res = ("unmapped", None)
                    elif v == "refuted":
                        return "refuted", (off, ov, None, sv)
                    continue
                if ov in m:
                    if m[ov] != sv:
                        return "refuted", (off, ov, m[ov], sv)
                elif sv in seen_s:
                    if not icf_there(m, ov, sv, seen_s):
                        return "refuted", (off, ov, None, sv)
                elif not voted(m, ov, sv):
                    res = ("unmapped", None)
            return res

        def folded_o(ov):
            return ov in map_folded

        def icf_there(m, ov, sv, seen_s):
            """Another function of ours is placed at sv, and it is ov's
            function by /OPT:ICF's rule: the shipped link folded them, so
            sv is ov's too. Tron 2.0 CShell.dll 0x1010ff90 is one trivial
            destructor for several FX classes: SFXMgr's _$E103 calls
            ??1CBaseLineSystemFX, and the long look-alikes placed
            ??1CDynamicOccluderVolumeFX there."""
            inv = getattr(m, "inv", None)
            if inv is None:
                inv = {s_: o for o, s_ in sorted(m.items())}
            o2 = inv.get(sv) if sv in seen_s else None
            return o2 is not None and icf_same((ov, o2))

        def voted(m, ov, sv):
            """ov maps to sv by a vote, where the mapping has no pair (another
            of ours is seen at sv too): every row that names ov names sv
            there, at least two do, and more than name all the others of
            ours seen at sv. (One look-alike placed by position names its
            own destructor at the shipped destructor that SFXMgr's
            _$E103 calls, Tron 2.0 CShell.dll 0x1010ff90.)"""
            fwd, rev, cnt = (getattr(m, k, None) for k in ("fwd", "rev",
                                                            "cnt"))
            if fwd is None or fwd.get(ov) != {sv}:
                return False
            n_ = cnt.get((ov, sv), 0)
            rest = sum(cnt.get((o, sv), 0) for o in rev.get(sv, ())
                       if o != ov)
            return n_ >= 2 and n_ > rest

        holder = {a: n for (lb, a), n in SMALL_SYMS.items()
                  if lb == label and a in small}
        small_at = {n: a for a, n in holder.items()}
        tiny_ours = sorted(n for n in tiny if n in ours_v and n not in from_lib)
        by_len = {}
        for a in starts:
            if in_app(tgt, a) and a not in matched and sizes.get(a, 0) > 0:
                body = text[a - tva:a - tva + sizes[a]]
                by_len.setdefault(len(strip_pad(bytes(body))) if icl
                                  else sizes[a], []).append(a)
        def fits_at(n, a):
            """n's shape at a, as the small placement above requires."""
            code, mask = funcs[n]
            end = blen(n)
            if icl:
                body = strip_pad(bytes(text[a - tva:a - tva + sizes.get(a, 0)]))
                if len(body) != end:
                    return False
            elif sizes.get(a) != end:
                return False
            return all(i in mask or text[a - tva + i] == code[i]
                       for i in range(end)) and \
                selfrefs_hold(text, tva, a - tva, mask, end, rebased(a))

        def refill(a):
            """An address a verified function moved away from: given, by
            shape, to a short function of ours placed nowhere yet."""
            # (any of them, as the shape placement above takes)
            for n in sorted(tiny):
                if n not in placed_small and n not in placed_at and \
                        n not in from_lib and fits_at(n, a):
                    holder[a], small_at[n] = n, a
                    small.add(a)
                    SMALL_SYMS[(label, a)] = n
                    placed_small.add(n)
                    placed_at[n] = a
                    return

        moved = 0
        while True:
            m, seen_s = mapping()
            new = 0
            for n in tiny_ours:
                if n in ident_n:
                    continue
                oa = ours_v[n]
                cand = []
                if oa in m:
                    cand.append(m[oa])
                if n in small_at:
                    cand.append(small_at[n])
                rel = rkinds.get(n, {})
                # (an operand counts when the mapping has it, or when every
                # row that names it names one shipped address: check
                # weighs that one by its votes)
                if rel and all(operand(ope, oa, o, k) in m or (
                        folded_o(operand(ope, oa, o, k)) and
                        _names_at[operand(ope, oa, o, k)] & set(m.names)) or
                        len(m.fwd.get(operand(ope, oa, o, k), ())) == 1
                        for o, k in rel.items()):
                    cand += by_len.get(blen(n), [])
                for sa in dict.fromkeys(cand):
                    if sa in matched or not in_app(tgt, sa):
                        continue
                    if paired.get(sa, n) != n:
                        continue
                    # A function with no relocation has nothing for the
                    # mapping to prove: its bytes matched exactly already,
                    # at the address the shape placement chose among all of
                    # its shape (a 1-byte `ret`, a `mov eax,[ecx+8]; ret`).
                    # Only its own address mapping there -- identical code
                    # calls it, or a paired vtable holds it -- says it is
                    # that function and not another of its shape.
                    if not rel and m.get(oa) != sa:
                        continue
                    # Its own address mapping there is that proof for a
                    # function with relocations too: identical code calls
                    # (or jumps to) it at sa, and its shape fits sa. Then an
                    # operand nothing has paired yet (`unmapped`) does not
                    # stand in the way -- only one that maps elsewhere
                    # (`refuted`) does. (The <string> guard pairs: the
                    # identical 25-byte initializer jumps to its 12-byte
                    # atexit registration, whose pushed destructor is paired
                    # by nothing else.)
                    st = check(n, sa, m, seen_s)[0]
                    if st != "ok" and not (st == "unmapped" and
                                           m.get(oa) == sa):
                        continue
                    # proven: identical at sa
                    s0 = small_at.pop(n, None)
                    if s0 is not None and s0 != sa:
                        moved += 1
                        # what was at sa takes n's old address if its
                        # shape fits there, else it is placed nowhere
                        n2 = holder.pop(sa, None)
                        del holder[s0]
                        small.discard(s0)
                        SMALL_SYMS.pop((label, s0), None)
                        if n2 is not None:
                            small_at.pop(n2, None)
                            if fits_at(n2, s0):
                                holder[s0], small_at[n2] = n2, s0
                                small.add(s0)
                                SMALL_SYMS[(label, s0)] = n2
                                placed_at[n2] = s0
                            else:
                                placed_small.discard(n2)
                                placed_at.pop(n2, None)
                                refill(s0)
                        else:
                            refill(s0)
                    elif s0 is None and sa in holder:
                        n2 = holder.pop(sa)
                        small_at.pop(n2, None)
                        placed_small.discard(n2)
                        placed_at.pop(n2, None)
                    else:
                        holder.pop(sa, None)
                    small.discard(sa)
                    SMALL_SYMS.pop((label, sa), None)
                    if paired.get(sa) == n:
                        del paired[sa]
                        NEAR_PAIRS[:] = [r for r in NEAR_PAIRS
                                         if not (r[0] == label and r[1] == sa)]
                    matched[sa] = sizes[sa]
                    PLACED_SYMS[(label, sa)] = n
                    placed_at[n] = sa
                    placed_small.add(n)
                    ident_n[n] = sa
                    verified[sa] = n
                    new += 1
                    break
            if not new:
                break
        # What is left was placed by shape alone, and a shape that recurs
        # (an initializer thunk, a one-store destructor) was given an
        # arbitrary one of its addresses. Where an operand that maps says
        # that address is another function's, move the function to an
        # address of its shape where nothing that maps disagrees: a free
        # one, or one whose own holder is refuted there and fits here.
        # Still small -- not everything it names is known -- but no longer
        # refuted by what is.
        def state(n, a):
            return check(n, a, m, seen_s)[0]

        def put(n, a):
            holder[a], small_at[n] = n, a
            small.add(a)
            SMALL_SYMS[(label, a)] = n
            placed_at[n] = a

        reseated = 0
        for _round in range(4):
            again = 0
            for n, s0 in sorted(small_at.items(), key=lambda kv: kv[1]):
                if small_at.get(n) != s0 or n not in ours_v or \
                        state(n, s0) != "refuted":
                    continue
                for a in by_len.get(blen(n), ()):
                    if a == s0 or a in matched or paired.get(a, n) != n or \
                            state(n, a) != "unmapped":
                        continue
                    h = holder.get(a)
                    if h is None:
                        del holder[s0]
                        small.discard(s0)
                        SMALL_SYMS.pop((label, s0), None)
                        put(n, a)
                        refill(s0)
                    elif h in ours_v and state(h, a) == "refuted" and \
                            fits_at(h, s0):
                        put(n, a)
                        put(h, s0)
                    else:
                        continue
                    again += 1
                    break
            reseated += again
            if not again:
                break

        refuted = 0
        for n, s0 in sorted(small_at.items(), key=lambda kv: kv[1]):
            if n not in ours_v:
                # (a copy our own link did not keep: nothing to read)
                continue
            st, why = check(n, s0, m, seen_s)
            if st == "refuted":
                refuted += 1
                off, ov, want_s, got_s = why
                j = bisect.bisect_right(addrs, ov) - 1
                what = "%s+0x%x" % (allsyms[j][1], ov - allsyms[j][0]) \
                    if j >= 0 else "?"
                SMALL_REFUTED.append((label, s0, n, off, ov,
                                      what.replace("+0x0", ""), want_s, got_s))
        print(f"  {label}: small verified by relocation {len(verified)} "
              f"({moved} moved to the address their operands name), "
              f"refuted {refuted}, unmapped {len(small_at) - refuted} "
              f"({reseated} moved off an address an operand refuted)",
              file=sys.stderr)
        our_placed = {ours_at[n] for n in placed_at if n in ours_at} | \
            linked_ours

    # An inline function from a header is a COMDAT in every object that
    # includes it, and every copy is the same function: the linker keeps one.
    # Placing any copy places them all. Not so the names the compiler makes
    # up per object -- `_$E12` (a global initializer) and the ??__E/??__F
    # initializer/atexit thunks: the same name in two objects is two
    # functions -- so those keep their object.
    def fname(n):
        mod, sym = n.split(":", 1)
        return n if re.match(r"_?\$E|\?\?__[EF]", sym) else sym

    placed_names = {fname(n) for n in placed_at if ":" in n}

    def is_driver(n):
        return n.split(":", 1)[0].lower() in DRIVER_OBJS

    def unplaced_sym(n):
        """Ours, linked into our image, and placed nowhere in the shipped
        one (nor folded, in our own link, onto a function that is)."""
        if n in from_lib or n in placed_at or n not in ours_at or is_driver(n):
            return False
        if fname(n) in placed_names or ours_at[n] in our_placed:
            return False
        code, mask = funcs[n]
        if len(code) - len(mask) < 8:
            return n not in placed_small
        return not occurs.get(n, True)

    def body_len(code):
        end = len(code)
        while end > 0 and code[end - 1] in (0x90, 0xCC):
            end -= 1
        return len(strip_pad(bytes(code[:end]))) if icl else end

    def chain_of(anchors):
        """The longest run of (ours, shipped) anchors, in our order, whose
        shipped addresses rise too."""
        anchors = sorted(anchors)
        idx, prev = [], [-1] * len(anchors)
        tails = []
        for k, (_o, r) in enumerate(anchors):
            j = bisect.bisect_left(tails, r)
            if j > 0:
                prev[k] = idx[j - 1]
            if j == len(idx):
                idx.append(k)
                tails.append(r)
            else:
                idx[j] = k
                tails[j] = r
        out, k = [], idx[-1] if idx else -1
        while k >= 0:
            out.append(anchors[k])
            k = prev[k]
        return out[::-1]

    # (the split tails of what is paired so far: before the join, which
    # would otherwise pair a tail as a function of its own)
    SPLIT_TAILS[:] = [r for r in SPLIT_TAILS if r[0] != label]
    starts = _merge_split_tails(tgt, label, text, tva, starts, sizes,
                                matched, paired, small, funcs, icl)

    # A target's `compiler_output` ranges hold the shipped image's
    # initializers, terminators and exception funclets: ours of those
    # (by their compiler-given names) are placed there and nowhere else,
    # and nothing else of ours is placed there.
    co_ranges = tgt.get("compiler_output") or ()

    def co_sym(n):
        sym = n.split(":", 1)[-1]
        return bool(re.match(r"_?\$E\d|\?\?__[EF]|__ehhandler\$", sym))

    def co_long(n):
        # (the short ones are not placed there at all: those are a count of
        # shapes, below)
        code, mask = funcs[n]
        return co_sym(n) and len(code) - len(mask) >= 8

    def fits(n, a):
        if not co_ranges:
            return True
        return co_long(n) if _in(co_ranges, a) else not co_sym(n)

    if ours_at:
        app = [r for r in tgt.get("app", ())] + list(co_ranges)
        lo = min(r[0] for r in app) if app else img.tlo
        hi = max(r[1] for r in app) if app else img.thi
        free = {a for a in starts
                if (in_app(tgt, a) or _in(co_ranges, a))
                and a not in matched and a not in paired
                and a not in small and sizes.get(a, 0) > 0}
        joined = {"name": 0, "object": 0, "image": 0}

        def place(n, a, how):
            paired[a] = n
            placed_at[n] = a
            placed_names.add(fname(n))
            # ... and every other name at its address in our own link, as
            # for the placements above: icl's /Qip `X$$1` is a second label
            # at X's own offset, so once X is joined its $$1 is that same
            # placed function, not a surplus one -- and must not take a free
            # address of its own.
            if n in ours_at:
                our_placed.add(ours_at[n])
            free.discard(a)
            NEAR_PAIRS.append((label, a, sizes.get(a, 0), n,
                               body_len(funcs[n][0])))
            joined[how] += 1

        # 1. By name: a function named for the shipped address it was
        # written as (`sub_<addr>`) is that function, however differently it
        # compiled -- a partial rebuild of a large function can be half its
        # size.
        for n in sorted(funcs):
            if not unplaced_sym(n):
                continue
            a = _own_addr(tgt, n, funcs)
            if a in free and fits(n, a):
                place(n, a, "name")

        def mine_now(keep=lambda n: True):
            out, seen = [], set()
            for o, n in sorted((ours_at[n], n) for n in funcs
                               if unplaced_sym(n) and keep(n)):
                if fname(n) not in seen:            # one per function
                    seen.add(fname(n))
                    out.append((o, n))
            return out

        def align_gap(mine, o1, r1, o2, r2, how):
            u = [(n, body_len(funcs[n][0])) for o, n in mine
                 if o1 < o < o2 and n not in placed_at]
            w = [(a, sizes[a]) for a in sorted(free) if r1 < a < r2]
            for co in ((False, True) if co_ranges else (None,)):
                uu = [x for x in u if co is None or
                      (co_long(x[0]) if co else not co_sym(x[0]))]
                ww = [x for x in w if co is None or _in(co_ranges, x[0]) == co]
                if not uu or not ww or len(uu) * len(ww) > 250000:
                    continue
                for n, a in _align(uu, ww):
                    place(n, a, how)

        # 2. Within each object, by neighbourhood: a shipped function no one
        # is placed at, whose nearest placed neighbours (below or above) are
        # functions of object X, is one of X's -- the linker lays an
        # object's functions out together. Our own order within an object
        # need not follow the shipped one, so X's unplaced functions are
        # matched to those shipped ones by size, closest first, within a
        # factor of two.
        import math
        owner = sorted((a, n.split(":", 1)[0]) for n, a in placed_at.items()
                       if ":" in n)
        owner_r = [a for a, _o in owner]
        cand = {}
        for a in sorted(free):
            i = bisect.bisect_left(owner_r, a)
            objs_near = set()
            if i:
                objs_near.add(owner[i - 1][1])
            if i < len(owner):
                objs_near.add(owner[i][1])
            for obj in objs_near:
                cand.setdefault(obj, []).append(a)
        for obj, ws in sorted(cand.items()):
            us = [n for _o, n in mine_now(
                lambda n, obj=obj: n.split(":", 1)[0] == obj)]
            # ... but where it does, order says more than size: between
            # two of X's placed functions whose order agrees in both
            # images, X's unplaced ones there are aligned with the shipped
            # ones there in order first (_align), and only what that leaves
            # is matched by size.
            # (anchors: X's own functions, not the per-object initializer
            # names nor the COMDATs any object may supply, which are placed
            # by shape wherever one fits)
            mine_o = sorted((ours_at[n], n) for n in us if n in ours_at)
            ch = [(-1, lo)] + chain_of(
                (ours_at[n], a) for n, a in placed_at.items()
                if n in ours_at and n.split(":", 1)[0] == obj
                and not co_sym(n) and _obj_local(n)) + [(1 << 40, hi)]
            for (o1, r1), (o2, r2) in zip(ch, ch[1:]):
                u = [(n, body_len(funcs[n][0])) for o, n in mine_o
                     if o1 < o < o2 and n not in placed_at]
                w = [(a, sizes[a]) for a in ws if r1 < a < r2 and a in free]
                if not u or not w or len(u) * len(w) > 250000:
                    continue
                for n, a in _align(u, w):
                    if fits(n, a):
                        place(n, a, "object")
            us = [n for n in us if n not in placed_at]
            pairs = []
            for n in us:
                su = body_len(funcs[n][0])
                for a in ws:
                    sw = sizes.get(a, 0)
                    if su > 0 and sw > 0 and 0.5 <= su / sw <= 2 and \
                            fits(n, a):
                        pairs.append((abs(math.log(su / sw)), n, a))
            for _d, n, a in sorted(pairs):
                if n not in placed_at and a in free:
                    place(n, a, "object")

        # 3. Across the image: what is left, between neighbouring anchors of
        # any object in our whole link.
        # (anchors as in 2: not the per-object initializer names, which are
        # placed by shape -- <string>'s guard pair recurs in every object
        # that includes it and takes whichever free one fits)
        ch = [(-1, lo)] + chain_of((ours_at[n], a) for n, a in placed_at.items()
                                   if n in ours_at and not co_sym(n)) + \
            [(1 << 40, hi)]
        mine = mine_now()
        for (o1, r1), (o2, r2) in zip(ch, ch[1:]):
            align_gap(mine, o1, r1, o2, r2, "image")
        if any(joined.values()):
            print(f"  {label}: placed {joined['name']} by name, "
                  f"{joined['object']} by object order, {joined['image']} by "
                  f"link order", file=sys.stderr)
        # The functions our link leaves out (above) pair last, by content,
        # with an address that nothing of our link took by content, by
        # reference or by position. Not a copy of a function that is placed
        # already: that copy is the same function.
        late_near = 0
        for n in unlinked_near:
            if fname(n) in placed_names or n in placed_at:
                continue
            code, mask = funcs[n]
            best, best_ok, end = near_best(n, code, mask, taken=small)
            if best is not None and best_ok:
                paired[best] = n
                placed_at[n] = best
                placed_names.add(fname(n))
                NEAR_PAIRS.append((label, best, sizes.get(best, 0), n, end))
                late_near += 1
        if unlinked_near:
            print(f"  {label}: {late_near} of {len(unlinked_near)} "
                  f"function(s) our link leaves out paired after the join",
                  file=sys.stderr)
        # (and of what the join paired)
        starts = _merge_split_tails(tgt, label, text, tva, starts, sizes,
                                    matched, paired, small, funcs, icl)

    # Look-alikes paired the wrong way round, put right by what they name
    # (a target's `pair_swaps`, or PAIR_SWAPS in targets.py)
    if mapfile and pair_swaps_on(tgt):
        _verify_pair_swaps(tgt, label, matched, funcs, from_lib, rkinds, objs,
                           mapfile, pe, text, tva)

    # Each operand of an identical row must name what the shipped operand
    # names (a function that reads the wrong global is byte-identical)
    if mapfile:
        _verify_datarefs(tgt, label, matched, paired, funcs, from_lib,
                         rkinds, all_hits, placed, set(verified.values()),
                         mapfile, pe, text, tva, sizes, rebased)

    rows = []
    seen_unreadable = set()
    for n, size in sorted(unreadable.items()):
        if (not layout or n in ours_at) and fname(n) not in seen_unreadable:
            seen_unreadable.add(fname(n))
            rows.append((label, n, size, "encrypted"))
    for n, size in sorted(discarded.items()):
        if n in ours_at and fname(n) not in seen_unreadable:
            seen_unreadable.add(fname(n))
            rows.append((label, n, size, "unreferenced"))
    # Functions we wrote that did NOT match: instruction-equivalent
    # near-matches, or code simply not linked into this image. Keyed by symbol
    # since we have no address for them.
    claimed = set(paired.values())
    unplaced_named = set()

    # UNREFERENCED: an unplaced function of ours that the retail link's
    # /OPT:REF would have discarded (_referenced): nothing that link keeps
    # references it, so no shipped counterpart is to be expected and its
    # being placed nowhere is no evidence of anything. Only an unplaced one
    # is reclassified; whatever is placed (or folded onto, or a copy of,
    # something placed) is a root of the walk, so never unreferenced.
    reach = _referenced(tgt, graphs, mapfile,
                        set(placed_at) | claimed | set(placed_small) |
                        {n for n in funcs if fname(n) in placed_names}) \
        if ours_at else None

    def unreferenced(n):
        return reach is not None and n not in reach

    # A short function placed by its shape alone proves nothing about the
    # retail link: a shape that recurs (a 19-byte ~CMoArray storing its
    # vtable and calling SetSize2, a GenRemoveAll stub) has as many shipped
    # copies as the image's arrays, and the shape placement hands them out
    # in name order, to whichever of ours sorts first. So what such a
    # placement keeps alive is not evidence either: the surplus below
    # counts against a shape only the functions retail's /OPT:REF would
    # keep on the strength of what is proven -- placed identical, verified
    # by relocation, or paired. One that only a shape-placed function (or
    # its own placement) keeps -- an explicitly instantiated stand-in's
    # destructor that nothing calls -- is no more shipped than an
    # unreferenced one, and does not push a referenced one out.
    shape_only = {n for (lb, a), n in SMALL_SYMS.items()
                  if lb == label and a in small}
    strict = reach
    if reach is not None and shape_only:
        proven = {n for n in placed_at if n not in shape_only} | claimed
        proven_f = {fname(n) for n in proven}
        strict = _referenced(tgt, graphs, mapfile, proven |
                             {n for n in funcs if fname(n) in proven_f})

    unreferenced_named = set()

    # The short functions (fewer than 8 unmasked bytes: `mov eax,8 / ret`,
    # an initializer thunk that is one jmp) cannot be told apart: a dozen
    # GetType()s return the same constant, so which shipped copy is whose is
    # arbitrary, and placing them one by one leaves an arbitrary few over.
    # For them coverage is a COUNT: of each exact shape, ours are short of
    # the shipped image only by as many as we link more of than it has.
    def shape(code, mask):
        end = body_len(code)
        return bytes(0 if i in mask else code[i] for i in range(end)), \
            frozenset(i for i in mask if i < end)

    short_over = {}    # shape -> how many of ours have no shipped copy
    if ours_at:
        mine_by_shape = {}
        seen = set()
        for n, (code, mask) in funcs.items():
            # a scoring driver's own short functions are not shipped code:
            # counted here they would inflate the surplus of their shape
            # an unreferenced one (above) is no more shipped than a
            # driver's: it is not in the surplus either
            if len(code) - len(mask) >= 8 or n in from_lib or \
                    n not in ours_at or fname(n) in seen or is_driver(n) or \
                    (unreferenced(n) and unplaced_sym(n)) or \
                    (strict is not None and n not in strict):
                continue
            seen.add(fname(n))
            mine_by_shape.setdefault(shape(code, mask), []).append(n)
        by_len = {}
        for key in mine_by_shape:
            by_len.setdefault(len(key[0]), []).append(key)
        theirs_count = dict.fromkeys(mine_by_shape, 0)
        # The short functions in a target's `compiler_output` ranges are
        # what ours of the same shape compiled to: they count against our
        # surplus as the image's own code does (their rows stay `crt`). So
        # do the `encrypted` pages' when the target is `readable`.
        for a in starts:
            if not (in_app(tgt, a) or _in(co_ranges, a) or
                    (readable and _in(tgt.get("encrypted"), a))):
                continue
            off = a - tva
            body = text[off:off + sizes.get(a, 0)]
            body = strip_pad(bytes(body)) if icl else \
                bytes(body).rstrip(b"\x90\xcc")
            for key in by_len.get(len(body), ()):
                b, m = key
                if all(i in m or body[i] == b[i] for i in range(len(b))):
                    theirs_count[key] += 1
        for key, ns in mine_by_shape.items():
            # functions, not names: several names can share one address in
            # our own link
            # (and functions our link keeps apart that the shipped link's
            # /OPT:ICF would fold into one, as above, are one function)
            n_ours = len({(icf_fold(n) if icf_fold else None) or ours_at[n]
                          for n in ns})
            short_over[key] = max(0, n_ours - theirs_count[key])

    for n, (code, mask) in sorted(funcs.items()):
        if is_driver(n) and n not in claimed and n not in placed_at:
            rows.append((label, n, len(code), "driver"))
            continue
        if ours_at and n not in from_lib and unplaced_sym(n) and \
                unreferenced(n):
            if fname(n) not in unreferenced_named:
                unreferenced_named.add(fname(n))
                rows.append((label, n, len(code), "unreferenced"))
            continue
        if ours_at and len(code) - len(mask) < 8 and n not in from_lib \
                and unplaced_sym(n):
            key = shape(code, mask)
            if short_over.get(key, 0) > 0 and fname(n) not in unplaced_named:
                short_over[key] -= 1
                unplaced_named.add(fname(n))
                rows.append((label, n, len(code), "unplaced"))
            continue
        if ours_at and unplaced_sym(n):
            # written, linked into our image, and placed nowhere in the
            # shipped one even by the join: WRITTEN BUT UNPLACED (once per
            # function, however many objects carry a copy)
            if fname(n) not in unplaced_named:
                unplaced_named.add(fname(n))
                rows.append((label, n, len(code), "unplaced"))
            continue
        if len(code) - len(mask) < 8 or n in from_lib:
            # lib functions are scored in their own row; the linker drops the
            # ones this image never calls, and a dropped function is not a
            # near-match
            continue
        if n in claimed:
            # already counted once, at the shipped address it pairs with
            continue
        if not list(find(text, tva, code, mask)) and not (
                n in unpadded and list(find(text, tva, *unpadded[n]))):
            # UNPLACED, not "near". This function's bytes occur NOWHERE in
            # the image, so it is not a shipped function missed by a little
            # -- it is usually code this image never links (a library
            # member the link did not pull). Reported in its own column and
            # excluded from funcs/bytes_total -- as "unlinked" when our own
            # link leaves it out too (or there is no map to say).
            rows.append((label, n, len(code),
                         "unlinked" if ours_at else "unplaced"))
    touched = _touched_index(tgt)
    inlined = _inlined_index(label)
    for a in sorted(set(starts) | set(matched)):
        size = matched.get(a, sizes.get(a, 0))
        if not size:
            # a start whose extent is all padding: not a function
            continue
        where = region(tgt, a)
        # The region decides first: a match outside `app` does not make an
        # address counted. A target's `compiler_output` ranges are the one
        # exception the target declares (its .text$x, .text$yc and .text$yd:
        # the exception funclets, initializers and terminators the compiler
        # made of OUR source, among the runtime's own): a row there counts
        # where a function of ours is placed or paired, and stays `crt`
        # otherwise. Anywhere else outside `app` -- the runtime, the import
        # thunks, a library's tail -- nothing counts, whatever matches.
        if where == "crt":
            if not (_in(co_ranges, a) and (a in matched or a in paired or
                                           a in small)):
                rows.append((label, "sub_%x" % a, size, "crt"))
                continue
        if where in ("encrypted", "middleware"):
            rows.append((label, "sub_%x" % a, size, where))
        elif a in matched:
            rows.append((label, "sub_%x" % a, size, "identical"))
            n = PLACED_SYMS.get((label, a))
            IDENTICAL_HOW[(label, a)] = (
                "linked image" if a in linked_ours else
                "relocations" if a in verified else
                "operands" if n in SHAPE_OK.get(label, ()) or
                n in LONG_OK.get(label, ()) else
                "name" if n in placed else
                "literals" if LITERAL_OK.get(label, {}).get(n) == a else
                "only hit" if len(all_hits.get(n, ())) == 1 else
                "masked match")
        elif a in paired:
            rows.append((label, "sub_%x" % a, size, "near"))
        elif a in small:
            rows.append((label, "sub_%x" % a, size, "small"))
        elif where == "app":
            # SPLIT: "todo" now means nobody has looked at it. An address we
            # have evidence of working on -- written and unplaceable, decoded,
            # or recorded as not-work -- is "attempted" and counted apart.
            # A row of inlined.csv counts only while its size is the
            # enumerated one: a changed extent needs a new proof.
            rows.append((label, "sub_%x" % a, size,
                         "inlined" if inlined.get(a) == size else
                         "attempted" if a in touched else "todo"))
        else:
            rows.append((label, "sub_%x" % a, size, "crt"))
    # Invariant: no byte of the image is counted twice.
    end = 0
    over = []
    for _l, n, size, st in rows:
        if not n.startswith("sub_") or st in ("crt", "middleware", "encrypted"):
            continue
        a = int(n[4:], 16)
        if a < end:
            over.append(n)
        end = max(end, a + size)
    if over:
        print(f"  {label}: WARNING: {len(over)} counted row(s) overlap the "
              f"one before: {', '.join(over[:8])}", file=sys.stderr)
    if HASHES is not None:
        HASHES[label] = _hash_rows(tgt, rows, funcs, unpadded, text, tva, layout)
    return rows


def _hash_rows(tgt, rows, funcs, unpadded, text, tva, layout):
    """The C rows of tools/hashcheck.py for the identical rows of an image:
    where each is in our link, what its comparison masks, and the hash of
    the shipped bytes with that masked. Each row is checked here against
    our build first, as the check will read it: a row that would not pass
    is left out, and counted in HASH_LOST."""
    import hashcheck
    label = tgt["label"]
    ours = built_image(tgt)
    HASH_LOST[label] = []
    if not ours:
        return []
    # (no map: an image linked incrementally, as a Debug DLL is; its rows
    # are then its objects' own code, the `obj:` locator below)
    ope = Pe(os.path.join(REPO, ours))
    lay = hashcheck.Layout(layout)
    otva, otvs, otrp = ope.secs[".text"]
    our_text = ope.d[otrp:otrp + otvs]
    out = []

    def at(va, length, mask, want):
        oo = ope.va2off(va)
        return oo is not None and \
            hashcheck.masked_sha(ope.d[oo:oo + length], mask) == want

    for _l, name, size, st in rows:
        if st != "identical" or not name.startswith("sub_"):
            continue
        a = int(name[4:], 16)
        n = PLACED_SYMS.get((label, a))
        o = a - tva
        if (label, a) in LINKED_AT:
            # the linked oracle: our image's bytes, nothing masked
            va, length, mask = LINKED_AT[(label, a)], size, set()
            want = hashcheck.sha(text[o:o + length])
            loc = lay.locator(va, n)
            if loc and lay.resolve(loc) == va and at(va, length, mask, want):
                out.append(("C", label, "%08x" % a, length, loc, "-", want))
            else:
                HASH_LOST[label].append(name)
            continue
        code = None
        for c, m in ([funcs[n]] + ([unpadded[n]] if n in unpadded else [])) \
                if n in funcs else []:
            if 0 <= o and o + len(c) <= len(text) and all(
                    i in m or text[o + i] == c[i] for i in range(len(c))):
                code, mask = c, set(m)
                break
        if code is None:
            HASH_LOST[label].append(name)
            continue
        length = len(code)
        want = hashcheck.masked_sha(text[o:o + length], mask)
        # where it is in our link: by its name in our map; by its name in
        # another module, if only one has it; or, folded there by our link
        # (/OPT:ICF), at the start of another function of the same bytes
        mod, sym = n.split(":", 1)
        named = [layout.get((mod.lower(), sym))] if layout else []
        if len(lay.by_sym.get(sym, ())) == 1:
            named.append(next(iter(lay.by_sym[sym])))
        loc = None
        for va in itertools.chain(named, (h for h in find(our_text, otva, code, mask)
                                          if h in lay.at)):
            if va is not None and at(va, length, mask, want):
                loc = lay.locator(va, n)
                if loc and lay.resolve(loc) == va:
                    break
                loc = None
        if loc is None and hashcheck.masked_sha(code, mask) == want:
            # not in our link (our link dropped it, or linked another
            # object's copy of the name): the object's own code, as the
            # scoring compares it
            loc = "obj:" + n
        if loc is None:
            HASH_LOST[label].append(name)
            continue
        out.append(("C", label, "%08x" % a, length, loc, hashcheck.fmt_mask(mask), want))
    return out

def _resources(path):
    """{(type, name, language): data} of a PE image's resources."""
    d = open(path, "rb").read()
    pe = struct.unpack_from("<I", d, 0x3C)[0]
    nsec = struct.unpack_from("<H", d, pe + 6)[0]
    optsz = struct.unpack_from("<H", d, pe + 20)[0]
    rva = struct.unpack_from("<I", d, pe + 24 + 96 + 2 * 8)[0]
    if not rva:
        return {}
    secs = []
    for i in range(nsec):
        s = pe + 24 + optsz + i * 40
        vs, va, rs, rp = struct.unpack_from("<IIII", d, s + 8)
        secs.append((va, max(vs, rs), rp))

    def off(r):
        for va, sz, rp in secs:
            if va <= r < va + sz:
                return r - va + rp
        raise ValueError("resource RVA 0x%x outside every section" % r)

    base = off(rva)

    def name(v):
        if v & 0x80000000:
            o = base + (v & 0x7FFFFFFF)
            n = struct.unpack_from("<H", d, o)[0]
            return d[o + 2:o + 2 + 2 * n].decode("utf-16-le")
        return v

    def walk(o, path):
        out = {}
        n = sum(struct.unpack_from("<HH", d, o + 12))
        for i in range(n):
            nm, ptr = struct.unpack_from("<II", d, o + 16 + 8 * i)
            key = path + (name(nm),)
            if ptr & 0x80000000:
                out.update(walk(base + (ptr & 0x7FFFFFFF), key))
            else:
                drva, dsz = struct.unpack_from("<II", d, base + ptr)
                out[key] = d[off(drva):off(drva) + dsz]
        return out

    return walk(base, ())


def rows_for_resources(tgt, ours):
    """A resource-only image: one row per shipped resource, `type/name/lang`,
    sized by its data. identical = our resource has the same bytes; near =
    we have it, but its bytes differ; todo = we have none by that key."""
    label = tgt["label"]
    theirs = _resources(os.path.join(REPO, tgt["shipped"]))
    mine = _resources(os.path.join(REPO, ours)) if ours else {}
    rows = []
    for key in sorted(theirs, key=str):
        data = theirs[key]
        if key not in mine:
            status = "todo"
        elif mine[key] == data:
            status = "identical"
        else:
            status = "near"
        rows.append((label, "rsrc:" + "/".join(str(k) for k in key), len(data), status))
        if HASHES is not None and status == "identical":
            import hashcheck
            HASHES.setdefault(label, []).append(
                ("R", label, rows[-1][1], len(data), hashcheck.sha(data)))
    return rows


def rows_for_unbuilt(tgt):
    """A binary with no build of ours yet: the same enumeration as the built
    ones, so the denominators are directly comparable -- call targets + data
    pointers (vtables) + exports + code after a ret that nothing references
    -- with every function of its own code `todo` (or `attempted`, where
    there is evidence of work on it) and the rest in its region's status."""
    label = tgt["label"]
    img, starts, sizes = _enum_with_sizes(os.path.join(REPO, tgt["shipped"]), label)
    touched = _touched_index(tgt)
    rows = []
    for a in starts:
        if not sizes.get(a):
            continue            # all padding: not a function
        where = region(tgt, a)
        if where == "app":
            where = "attempted" if a in touched else "todo"
        rows.append((label, "sub_%x" % a, sizes.get(a, 0), where))
    return rows


# ---------------------------------------------------------------------------
# TOUCHED: is there evidence in the tree that THIS shipped address has been
# worked on? `todo` only ever meant "no exact match and no successful
# pairing", so a function we have written whose bytes drifted past the
# pairing tolerance was counted identically to code nobody has ever looked
# at.
#
# Evidence accepted, cheapest first: the address is cited anywhere in our
# sources (CITED_SRC), or a decoded map places a symbol there, or a
# screen-exclude row records it as not-work.
_TOUCHED = {}

_PHANTOM = {}


def _phantom_index(label):
    """Addresses PROVEN not to be functions, to be dropped from the count.

    The enumeration is wrong in both directions. A row that is an operand
    byte, an interior jump target, alignment padding or an ASCII accident is
    not code, and leaving it in the denominator makes 100% unreachable BY
    CONSTRUCTION rather than by any fact about the source.

    Only rows whose screen-exclude reason opens with an explicit NOT A
    FUNCTION / NOT GAME CODE marker are dropped. "Already written" rows are
    NOT dropped -- those are real functions that happen to be credited at a
    sibling address, and removing them would flatter the figure. The marker
    has to be at the START of the reason so that a reason merely MENTIONING
    the phrase cannot silently delete a row.
    """
    if label in _PHANTOM:
        return _PHANTOM[label]
    out = set()
    for f in _exclude_files(label):
        try:
            for r in csv.DictReader(open(f)):
                a = (r.get("addr") or "").strip().lower()
                why = (r.get("reason") or "").strip()
                if not a.startswith("0x"):
                    continue
                if re.match(r"(?i)^(not a function|not game code)\b", why):
                    try:
                        out.add(int(a, 16))
                    except ValueError:
                        pass
        except OSError:
            pass
    _PHANTOM[label] = out
    return out


_CITED = {}


def _cited_addrs(bases=None):
    """Every 0x... cited in these source trees (CITED_SRC by default, or a
    target's own `cited_src`): one scan per set of trees."""
    bases = tuple(bases or cfg.CITED_SRC)
    if bases in _CITED:
        return _CITED[bases]
    blob = []
    for base in bases:
        for root, _, fs in os.walk(os.path.join(REPO, base)):
            for f in fs:
                if f.endswith((".cpp", ".h", ".c")) and "NAMEMAP" not in f:
                    try:
                        blob.append(open(os.path.join(root, f),
                                         errors="ignore").read())
                    except OSError:
                        pass
    text = "\n".join(blob)
    _CITED[bases] = set(re.findall(r"0x[0-9a-fA-F]{6,8}", text))
    return _CITED[bases]


def _inlined_index(label):
    """progress/inlined.csv: the address and the size of each function of
    image `label` that our compiler expands in all its callers."""
    try:
        with open(DATA + "/inlined.csv") as f:
            return {int(r["addr"], 16): int(r["size"])
                    for r in csv.DictReader(f) if r["image"] == label}
    except OSError:
        return {}


def _touched_index(tgt):
    label = tgt["label"]
    if label in _TOUCHED:
        return _TOUCHED[label]
    # Only an image whose addresses our sources cite: the DLLs all share the
    # 0x10000000 range, so an address cited for one would mark another's
    # functions "attempted" by coincidence.
    if not tgt.get("cites"):
        _TOUCHED[label] = set()
        return _TOUCHED[label]
    addrs = set(_cited_addrs(tgt.get("cited_src")))
    for extra in glob.glob(DATA + "/%s-decoded-map.csv" % tgt["stem"]) + \
            _exclude_files(label):
        try:
            for r in csv.DictReader(open(extra)):
                a = (r.get("addr") or "").strip().lower()
                if a.startswith("0x"):
                    addrs.add(a)
        except OSError:
            pass
    # normalise to a set of ints so 0x456400 and 0x00456400 are one key
    out = set()
    for a in addrs:
        try:
            out.add(int(a, 16))
        except ValueError:
            pass
    _TOUCHED[label] = out
    return out


def image_objs(tgt, ours):
    """Our side of an image target: what our link of it read (its .rsp), or
    the target's `objs` globs; less its `third_party` inputs."""
    objs = link_inputs(ours)
    if objs is None:
        objs = sorted({os.path.relpath(p, REPO) for g in tgt.get("objs", ())
                       for p in glob.glob(os.path.join(REPO, g), recursive=True)})
    skip = {s.lower() for s in tgt.get("third_party", ())}
    return [o for o in objs if os.path.basename(o).lower() not in skip]


def score_target(tgt):
    """(rows, our build or None) for one target."""
    ours = built_image(tgt)
    if tgt["kind"] == "resources":
        return rows_for_resources(tgt, ours), ours
    if not ours and tgt.get("partial_objs"):
        # A build that does not link yet (talon's Processor while its
        # sources are reconstructed module by module): score the objects
        # it has compiled, with no map or image of ours to place them by.
        objs = sorted({os.path.relpath(p, REPO) for g in tgt["partial_objs"]
                       for p in glob.glob(os.path.join(REPO, g), recursive=True)})
        if objs:
            return rows_for_image(tgt, objs, None), None
    if not ours:
        return rows_for_unbuilt(tgt), None
    objs = image_objs(tgt, ours)
    if not objs:
        sys.exit("progress.py: %s: %s has no link response file (%s.rsp) and "
                 "the target lists no objs" % (tgt["label"], ours, ours))
    linked = ours if tgt.get("linked_oracle") else None
    rows = rows_for_image(tgt, objs, our_map(ours), linked)
    if whole_image_identical(tgt, ours):
        # The strongest evidence there is: our whole image is the retail
        # one, but for the link's time stamps and checksum. Every function
        # in it is identical, however little of it the masked match could
        # prove (a short function, or one whose relocations alone differ).
        WHOLE_IMAGE.add(tgt["label"])
        if HASHES is not None:
            _hash_whole(tgt, ours, rows)
        rows = [(l, n, size, "identical" if st in ("near", "small", "todo",
                                                    "attempted", "inlined") else st)
                for l, n, size, st in rows]
    return rows, ours


def _hash_whole(tgt, ours, rows):
    """C rows for the functions only the whole image's identity makes
    identical: at the same address in our image, nothing masked."""
    import hashcheck
    label = tgt["label"]
    pe = Pe(os.path.join(REPO, tgt["shipped"]))
    for _l, n, size, st in rows:
        if st in ("near", "small", "todo", "attempted", "inlined") and \
                n.startswith("sub_"):
            a = int(n[4:], 16)
            o = pe.va2off(a)
            HASHES.setdefault(label, []).append(
                ("C", label, "%08x" % a, size, "@0x%08x" % a, "-",
                 hashcheck.sha(pe.d[o:o + size])))


WHOLE_IMAGE = set()     # the labels of targets whose image is retail's


def whole_image_identical(tgt, ours):
    """True when our build of an image target equals the shipped image with
    only buildcmp.py's normalisation (link time stamps, checksum, the debug
    directory's time and signature): no address masked, nothing moved."""
    from buildcmp import norm_pe
    if tgt.get("readable") or tgt.get("encrypted"):
        return False
    with open(os.path.join(REPO, tgt["shipped"]), "rb") as f:
        a = bytearray(f.read())
    with open(os.path.join(REPO, ours), "rb") as f:
        b = bytearray(f.read())
    if len(a) != len(b):
        return False
    norm_pe(a)
    norm_pe(b)
    return a == b


def main():
    global HASHES
    os.chdir(REPO)
    if "--hashes" in sys.argv[1:]:
        # the identical rows as hashes too (tools/hashcheck.py), into
        # out/progress/hashes/
        sys.argv.remove("--hashes")
        HASHES = {}

    # A missing reference image would silently drop its target from the
    # totals; refuse instead.
    missing = [t["shipped"] for t in TARGETS if not os.path.exists(t["shipped"])]
    if missing:
        sys.exit("progress.py: %s missing -- run build/reference.sh "
                 "(`make progress` does)" % ", ".join(missing))
    # ... and so would a missing build: every function would read "todo".
    unbuilt = [t["built"] for t in TARGETS
               if t.get("built") and not t.get("optional") and not built_image(t)]
    if unbuilt:
        sys.exit("progress.py: no build output %s -- run `make` first"
                 % ", ".join(unbuilt))

    libdir = shipped_lib_dir()
    all_rows = []
    started = set()
    if LIBS:
        if libdir:
            for label, ours in LIBS:
                all_rows += rows_for_lib(label, ours, libdir)
                started.add(label)
        else:
            print("progress.py: %s not set -- the %d shipped libraries are not "
                  "scored (see progress/README.md)" % (cfg.SHIPPED_ENV, len(LIBS)),
                  file=sys.stderr)

    for tgt in TARGETS:
        rows, ours = score_target(tgt)
        all_rows += rows
        if ours:
            started.add(tgt["label"])
        else:
            print("progress.py: %s: no build of ours (%s), scored as unwritten"
                  % (tgt["label"], tgt.get("built") or "no source yet"),
                  file=sys.stderr)

    # --todo[=<target>] (or --attempted, --near, --small): the rows of one
    # status. The table gives a number and the number alone is not a
    # worklist.
    want_cls = None
    for a in sys.argv[1:]:
        for cls in ("todo", "attempted", "inlined", "near", "small", "unplaced",
                    "unreferenced", "unlinked", "driver"):
            if a == "--" + cls or a.startswith("--" + cls + "="):
                want_cls = cls
    if want_cls:
        pick = ""
        for a in sys.argv[1:]:
            if a.startswith("--" + want_cls + "="):
                pick = a.split("=", 1)[1]
        sel = [r for r in all_rows
               if r[3] == want_cls and (not pick or r[0].startswith(pick))]
        sel.sort(key=lambda r: (r[0], -r[2]))
        print(f"{'target':<14} {'symbol':<16} {'bytes':>7}")
        for r in sel:
            print(f"{r[0]:<14} {r[1]:<16} {r[2]:>7}")
        print(f"\n{len(sel)} row(s), {sum(r[2] for r in sel)} bytes")
        return

    for a in sys.argv[1:]:
        if a == "--refuted" or a.startswith("--refuted="):
            pick = a.split("=", 1)[1] if "=" in a else ""
            sel = [r for r in SMALL_REFUTED if r[0].startswith(pick)]
            for label, sa, n, off, ov, what, want_s, got_s in sel:
                print(f"{label:<14} 0x{sa:08x} {n}\n{'':<14} +{off}: ours "
                      f"0x{ov:08x} {what}, maps to "
                      + (f"0x{want_s:08x}" if want_s is not None
                         else "nothing (the shipped one is another of ours)")
                      + f"; shipped 0x{got_s:08x}")
            print(f"\n{len(sel)} refuted small function(s)")
            return

    want = None
    for a in sys.argv[1:]:
        if a == "--nears":
            want = ""
        elif a.startswith("--nears="):
            want = a.split("=", 1)[1]
    if want is not None:
        sel = [r for r in NEAR_PAIRS if not want or r[0].startswith(want)]
        sel.sort(key=lambda r: (abs(r[4] - r[2]), r[2]))
        print(f"{'target':<14} {'shipped':<12} {'ship':>6} {'ours':>6} "
              f"{'delta':>6}  symbol")
        for label, addr, ssize, sym, osize in sel:
            print(f"{label:<14} 0x{addr:08x} {ssize:>6} {osize:>6} "
                  f"{osize - ssize:>+6}  {sym}")
        print(f"\n{len(sel)} near-matches"
              f" ({sum(1 for r in sel if r[4] == r[2])} already size-exact)")
        return

    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "functions.csv"), "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["target", "function", "size", "status"])
        for r in sorted(all_rows, key=lambda r: (r[0], r[1])):
            w.writerow(r)

    # pairs.csv: the shipped address and our symbol of every placed function
    # (identical: PLACED_SYMS; near: NEAR_PAIRS), for tools that compare a
    # pair instruction by instruction (nearcheck.py)
    with open(os.path.join(OUT, "pairs.csv"), "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["target", "shipped", "status", "symbol"])
        prs = [(l, a, "identical", n) for (l, a), n in PLACED_SYMS.items() if n]
        prs += [(r[0], r[1], "near", r[3]) for r in NEAR_PAIRS]
        for l, a, st, n in sorted(prs):
            w.writerow([l, "0x%08x" % a, st, n])

    # aggregate: every target has an entry, rows or not (an empty resource
    # directory)
    def blank():
        return {"identical": 0, "near": 0, "todo": 0, "attempted": 0,
                "small": 0, "inlined": 0, "crt": 0, "crt_bytes": 0,
                "middleware": 0, "middleware_bytes": 0,
                "encrypted": 0, "encrypted_bytes": 0,
                "unplaced": 0, "unplaced_bytes": 0,
                "unreferenced": 0, "unreferenced_bytes": 0,
                "unlinked": 0, "unlinked_bytes": 0,
                "driver": 0, "driver_bytes": 0,
                "unwritten": 0, "unwritten_bytes": 0,
                "bytes_identical": 0, "bytes_total": 0,
                "funcs": 0}
    targets = {t["label"]: blank() for t in TARGETS}
    for label, name, size, status in all_rows:
        t = targets.setdefault(label, blank())
        t[status] += 1
        if status in ("crt", "middleware", "encrypted"):  # not Monolith's,
            t[status + "_bytes"] += size                   # or not readable:
            continue                                       # visible, not a target
        if status in ("unplaced", "unreferenced", "unlinked",  # ours, no
                      "driver"):                # shipped
            t[status + "_bytes"] += size        # address: not a shipped
            continue                            # function, not a denominator
        if status in ("todo", "attempted"):     # nothing of ours placed there
            t["unwritten"] += 1
            t["unwritten_bytes"] += size
        t["funcs"] += 1
        t["bytes_total"] += size
        if status == "identical":
            t["bytes_identical"] += size

    # what _verify_datarefs found: the identical rows that rest on an
    # operand nothing proves, and the rows an operand made near
    for label, c in DATAREF_COUNTS.items():
        if label in targets:
            targets[label]["identical_unproven"] = c["unproven"]
            targets[label]["near_contradicted"] = c["contradicted"]
    with open(os.path.join(OUT, "datarefs.csv"), "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["target", "shipped", "function", "offset", "verdict",
                    "ours", "our operand", "maps to", "shipped operand",
                    "evidence"])
        for r in sorted(DATAREF_ROWS, key=lambda r: (
                r[0], r[4] != "contradiction", r[1], r[3])):
            w.writerow([r[0], "0x%08x" % r[1], r[2], "0x%x" % r[3], r[4],
                        r[5], "" if r[6] is None else "0x%08x" % r[6],
                        "" if r[7] is None else "0x%08x" % r[7],
                        "" if r[8] is None else "0x%08x" % r[8], r[9]])

    kinds = {t["label"]: t["kind"] for t in TARGETS}
    kinds.update({label: "lib" for label, _p in LIBS})
    for label, t in targets.items():
        t["started"] = label in started
        t["kind"] = kinds.get(label, "image")

    summary = {"libraries_scored": not LIBS or bool(libdir), "targets": targets}
    # the total: code, every binary (resources are data, and left out)
    tot = {"identical": 0, "near": 0, "todo": 0, "attempted": 0,
           "small": 0, "inlined": 0, "funcs": 0,
           "unplaced": 0, "unplaced_bytes": 0,
           "unwritten": 0, "unwritten_bytes": 0,
           "bytes_identical": 0, "bytes_total": 0}
    for label, t in targets.items():
        if t["kind"] != "resources":
            for k in tot:
                tot[k] += t[k]
    summary["total"] = tot

    with open(os.path.join(OUT, "summary.json"), "w") as f:
        json.dump(summary, f, indent=2, sort_keys=True)
        f.write("\n")
    if HASHES is not None:
        import hashcheck
        hrows = [r for label in sorted(HASHES) for r in HASHES[label]]
        hashcheck.write(os.path.join(OUT, "hashes", hashcheck.FILE), hrows)
        print(f"wrote {OUT}/hashes/{hashcheck.FILE} ({len(hrows)} rows)")
        for label, lost in sorted(HASH_LOST.items()):
            if lost:
                print(f"  {label}: WARNING: {len(lost)} identical row(s) not "
                      f"hashed: {', '.join(lost[:8])}")

    print(f"{'target':<18} {'ident':>6} {'near':>5} {'small':>6} "
          f"{'attem':>6} {'todo':>5} "
          f"{'funcs':>6} {'unwr':>5} {'unpl':>5} {'bytes id':>10} "
          f"{'bytes tot':>10}  {'%':>5}")
    print("-" * 105)

    def line(label, t, note=""):
        pct = 100 * t["bytes_identical"] / max(t["bytes_total"], 1)
        print(f"{label:<18} {t['identical']:>6} {t['near']:>5} {t['small']:>6} "
              f"{t.get('attempted', 0):>6} {t['todo']:>5} "
              f"{t['funcs']:>6} {t['unwritten']:>5} {t['unplaced']:>5} "
              f"{t['bytes_identical']:>10} "
              f"{t['bytes_total']:>10}  {pct:>4.1f}%{note}")

    order = ([l for l, _ in LIBS] if libdir else []) + \
        [t["label"] for t in TARGETS if t["kind"] != "resources"]
    for label in order:
        line(label, targets[label],
             "" if targets[label]["started"] else "  (no build yet)")
        if label in WHOLE_IMAGE:
            print(f"{'':<18} (the whole image is retail's but for the link's "
                  f"time stamps: every function identical)")
    for t in TARGETS:
        if t["kind"] == "resources":
            line(t["label"], targets[t["label"]],
                 "  (resources, not code: not in ALL)")
    print("-" * 105)
    line("ALL", tot)
    if tot["inlined"]:
        print("inlined (written, proven by a copy, expanded in our image): " +
              ", ".join("%s %d" % (l, targets[l]["inlined"]) for l in order
                        if targets[l]["inlined"]))
    if LIBS and not libdir:
        print("(the shipped libraries are not included: %s is not set)"
              % cfg.SHIPPED_ENV)
    print(f"wrote {OUT}/functions.csv, {OUT}/summary.json")


if __name__ == "__main__":
    main()
