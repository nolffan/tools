#!/usr/bin/env python3
"""Take what the build needs from the installed retail game.

  retailextract.py resources    <retaildir> <gamedir>  game DATA only (no binary)
  retailextract.py thirdparty   <retaildir> <gamedir> [open]
                                                       Bink and the Microsoft
                                                       runtime, nothing else
                                                       ("open": the Microsoft
                                                       runtime only)
  retailextract.py openruntime  <extdir> <gamedir>     the modern build's
                                                       replacements for the
                                                       rest (build/ext.sh's
                                                       output)
  retailextract.py reference    <retaildir> <refdir>   the retail binaries, for
                                                       scoring only
  retailextract.py audit        <gamedir>              every PE file in a game
                                                       directory, with its
                                                       origin
  retailextract.py art          <retaildir> <image> <resdir> <file>=<kind>:<id> ...
                                                       an image's icons,
                                                       cursors and bitmaps,
                                                       as the files a
                                                       resource script
                                                       compiles

<retaildir> is the retail game as the project installs it from your own disc
images (build/retail.sh: out/retail/<release>/, for example
out/retail/nolf2-eu-1.3/, No One Lives Forever 2 (Europe) with the English
1.3 update). Its list of files is <retaildir>/MANIFEST.txt
(`<path>\\t<origin>`), or, if there is no MANIFEST.txt, the `F` rows of
<retaildir>/.retail-files, the copy of build/retail-files.txt that the
project's build/discs.py writes (`F\\t<path>\\t...`). It is only read:
nothing in it is run, and the build never writes to it.

`resources` is build/all.sh's first step. It copies the game's data: the
.rez archives, the movies, and the shipped autoexec.cfg and default player
profile (as autoexec.cfg.retail and Default.prf.retail, which build/all.sh
starts a game directory's autoexec.cfg and Profiles/Default.prf from, and
build/package.sh packages: the game rewrites both). A movie or an archive
that holds no binary is hard-linked rather than copied when it can be (the
same filesystem): it is the retail file unchanged, and four game
directories would otherwise take 7 GB. Nothing writes to it; were it
changed, build/retail.sh's check of the retail game would say so. A data
file that the game can write again (REWRITTEN: .ini and .cfg, for example
the iMusic.ini that the Interactive Music Architecture writes) is a copy of
each game directory's own, never a link. No file is
copied that is a Windows executable image (recognised by its "MZ" header,
not its name). Two archives carry the retail game DLLs -- GAMEDLL.REZ the
1.0 ones and Update_v1x3.rez the 1.3 ones (CSHELL.dll, OBJECT.lto,
CLIENTFX.fxd, CRES.dll, SRES.dll) -- and those entries are overwritten with
zeros in our copy: the archive stays valid, the binary is gone, and the only
game code in the directory is what we compiled (in the custom/ rez
directory, last in the rez stack: build/nolf2cmds.sh). The setup's other
files (the Sierra updater, web links) are not copied.

`thirdparty` copies the licensed middleware we have no source for: Bink
(binkw32.dll), and the Microsoft C, C++ and MFC runtime DLLs setup installs
(MFC42.DLL, MFC42U.DLL, MSVCP60.DLL, Msvcrt.dll), which the engine and the
launcher import. With "open" (the modern build, NOLF2SRC_MIDDLEWARE=open) it
leaves out what `openruntime` replaces.

`openruntime` is the modern build's other half of step 2: our Bink player,
binkw32.dll, which build/ext.sh built from src/modern/binkw32/ and
ext/ffmpeg into <extdir>, in place of RAD's (MANIFEST.txt origin `EXT`).
The Microsoft runtime DLLs stay the retail ones in both builds.
A layout that sets DIRECTMUSIC_MANIFESTS also gets Microsoft's DirectMusic
there: the nine DLLs of DirectX 9.0c's, from
ext/toolchains/directmusic-5.3.1.904/ (checked against its SHA256SUMS), as
ms_<name>.dll, and each of the layout's registration-free COM manifests
beside the engine, which map DirectMusic's classes to those files -- so the
music plays under Wine and Proton, whose own DirectMusic cannot play it,
with no prefix set up (THIRD-PARTY rows; nolfsrc's
src/modern/directmusic/README.md). Without that directory the build warns
and installs neither, removing an earlier build's.

No engine binary is copied: Lithtech.exe, server.dll, snddrv.dll,
ServerDir.dll and ltmsg.dll are built from our source (src/Engine/,
src/Game/Libs/ServerDir/) and build/all.sh assembles them.

`reference` copies the retail engine images, launcher and dedicated server,
and the 1.3 game DLLs out of Update_v1x3.rez, to a reference directory
(build/reference.sh: out/reference/). They are what tools/progress.py and
the reconstruction tools compare our objects against; the build never reads
them, and nothing in that directory is ever run or goes into a game
directory.

Every file the steps write is recorded in <gamedir>/MANIFEST.txt
(`<origin>\\t<path>`); build/all.sh adds the binaries it built, and `audit`
lists every PE file in the directory with its origin, failing on any that
is neither built here, nor third-party runtime, nor the modern build's
open-source replacement (EXT) -- or on any PE file still
inside a .rez archive that the build did not make of its own binaries
(a .rez whose MANIFEST.txt origin is `built ...`). A project that has no source yet for some of its
binaries (Shogo's engine and launcher) may copy the retail ones with the
origin `INTERIM <release>:<file>`: the audit lists and counts them apart,
and does not fail on them.

`art` reads resources out of one retail image (<image>, its path in the
retail install) and writes them into <resdir> as the files a resource
script compiles back into the same resources: `icon` an RT_GROUP_ICON and
its RT_ICON images as an .ico, `cursor` an RT_GROUP_CURSOR and its
RT_CURSOR images as a .cur, `bitmap` an RT_BITMAP as a .bmp, and `raw:<type>`
any other resource's data as it is. <id> is the group's (or resource's)
number or name. The .ico/.cur lists the images in the group's order, with
the group entry's fields, so rc.exe gives each image the same place, numbered
in that order (it numbers icon and cursor images from 1 up, in the order the
script names them, across all of its icons and cursors). For art that is
the retail game's and not ours to commit: the build writes it, the
repository ignores it. A file already right is left untouched, so a
rebuild sees no change. E.g. an engine's icon:
  art <retaildir> Lithtech.exe src/.../res lithtech.ico=icon:128
"""
import filecmp
import os
import shutil
import struct
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rezextract import Rez  # noqa: E402

# The archives of the retail install, under their installed names (the rez
# stack is build/nolf2cmds.sh's).
REZ = ["Engine.REZ", "GAME.REZ", "GAME2.REZ", "GAMEDLL.REZ", "SOUND.REZ", "Update_v1x3.rez"]

# Data outside the archives, and the two files the game rewrites -- its
# settings and the default player profile -- kept as the retail copies
# (<name>.retail), which build/all.sh starts a new game directory from and
# build/package.sh packages.
DATA_DIRS = ["Movies"]
# Data files that the game can write again at run time: each game directory
# has its own copy, never a hard link to the retail file (through a link,
# the write would change the retail game). The Interactive Music
# Architecture writes the iMusic.ini of the music it plays.
REWRITTEN = (".ini", ".cfg")
RETAIL_COPIES = [("autoexec.cfg", "autoexec.cfg.retail"), ("Profiles/Default.prf", "Default.prf.retail")]

# THIRD-PARTY RUNTIME: Bink, which the engine loads for the movies, and the
# Microsoft runtime DLLs setup installs beside the game.
THIRD_PARTY_NAMES = {"binkw32.dll", "mfc42.dll", "mfc42u.dll", "msvcp60.dll", "msvcrt.dll"}

# The engine: built from our source (src/Engine/, and ServerDir.dll from
# src/Game/Libs/ServerDir/); build/all.sh assembles ours, and `reference`
# copies the retail ones to compare against.
BUILT_ENGINE = ["Lithtech.exe", "server.dll", "ServerDir.dll", "snddrv.dll", "ltmsg.dll"]

# The retail images the checks compare against (`reference`), and the 1.3
# game DLLs, which the retail game holds only inside Update_v1x3.rez (the
# copies 1.3 runs, last in its rez stack, and what Monolith's source release
# builds), under the names our build gives them.
REFERENCE = BUILT_ENGINE + ["NOLF2.exe", "NOLF2Srv.exe"]
REFERENCE_REZ = "Update_v1x3.rez"
REFERENCE_GAME = [("CSHELL.dll", "CShell.dll"), ("OBJECT.lto", "Object.lto"),
                  ("CLIENTFX.fxd", "ClientFx.fxd"), ("CRES.dll", "CRes.dll"),
                  ("SRES.dll", "SRes.dll")]


# The modern build's replacements (build/ext.sh), and where each comes from.
OPEN_RUNTIME = [
    ("binkw32.dll", "src/modern/binkw32 + ext/ffmpeg: our Bink player"),
]


# Microsoft's DirectMusic for the modern build's game directory (`openruntime`):
# [(our manifest, its installed name)], e.g.
# [("src/modern/directmusic/lithtech.exe.manifest", "lithtech.exe.manifest")]
# (paths from the repository root, where the build runs this). Empty: none.
DIRECTMUSIC_MANIFESTS = []
DIRECTMUSIC_SRC = Path("ext") / "toolchains" / "directmusic-5.3.1.904"
DIRECTMUSIC = ["dmband.dll", "dmcompos.dll", "dmime.dll", "dmloader.dll", "dmscript.dll",
               "dmstyle.dll", "dmsynth.dll", "dmusic.dll", "dswave.dll"]


# A project other than NOLF2 describes its own retail game in build/retail.py
# (beside the build/retail.sh that installs it), a plain Python file that
# sets any of the names above: REZ, DATA_DIRS, RETAIL_COPIES,
# THIRD_PARTY_NAMES, BUILT_ENGINE, REFERENCE, REFERENCE_REZ, REFERENCE_GAME,
# OPEN_RUNTIME, DIRECTMUSIC_MANIFESTS. An entry of REFERENCE_GAME may name
# its own archive as a third item, (name in the archive, our name,
# archive), where the retail game keeps its game DLLs in more than one. RETAIL_LAYOUT names the file
# instead; without either, the values above (NOLF2's) stand.
def _load_layout():
    path = os.environ.get("RETAIL_LAYOUT") or os.path.join("build", "retail.py")
    if not os.path.isfile(path):
        return
    ns = {}
    with open(path) as f:
        exec(compile(f.read(), path, "exec"), ns)
    for k in ("REZ", "DATA_DIRS", "RETAIL_COPIES", "THIRD_PARTY_NAMES", "BUILT_ENGINE",
              "REFERENCE", "REFERENCE_REZ", "REFERENCE_GAME", "OPEN_RUNTIME",
              "DIRECTMUSIC_MANIFESTS"):
        if k in ns:
            globals()[k] = ns[k]


_load_layout()


def is_third_party(name):
    return name.lower() in THIRD_PARTY_NAMES


class Retail:
    """The installed retail game, read only. Its MANIFEST.txt lists its
    files (`<path>\\t<origin>`), or else the `F` rows of its .retail-files
    (`F\\t<path>\\t...`: build/discs.py's copy of build/retail-files.txt)."""

    def __init__(self, root):
        self.root = Path(root)
        self.name = self.root.name
        self.files = []
        man, lst = self.root / "MANIFEST.txt", self.root / ".retail-files"
        if man.exists():
            for line in man.read_text().splitlines():
                if "\t" in line and not line.startswith("#"):
                    self.files.append(line.split("\t", 1)[0])
        elif lst.exists():
            for line in lst.read_text().splitlines():
                if line.startswith("F\t"):
                    self.files.append(line.split("\t")[1])
        else:
            sys.exit(f"{self.root} is not an install of the retail game (no MANIFEST.txt "
                     "or .retail-files) -- install it first (make retail, build/retail.sh)")

    def find(self, path):
        for p in self.files:
            if p.lower() == path.lower():
                return p
        sys.exit(f"{self.root}: no {path}")

    def size(self, p):
        return (self.root / p).stat().st_size

    def head(self, p, n=2):
        with open(self.root / p, "rb") as f:
            return f.read(n)

    def copy(self, p, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        shutil.copyfile(self.root / p, tmp)
        tmp.replace(dest)

    def same_bytes(self, p, dest):
        """dest has the bytes of the retail file p. The size alone does
        not tell: after a change of discs a file can keep its size and
        change its bytes (Blood II's SOUND.REZ, Shogo's SHOGO.REZ)."""
        return dest.exists() and dest.stat().st_size == self.size(p) \
            and filecmp.cmp(self.root / p, dest, shallow=False)

    def copy_if_changed(self, p, dest):
        if not self.same_bytes(p, dest):
            self.copy(p, dest)

    def copy_own(self, p, dest):
        """A copy of the game directory's own: never the retail file
        itself. A hard link to it (an earlier build's) becomes a copy."""
        if dest.exists() and not os.path.samefile(self.root / p, dest) \
                and self.same_bytes(p, dest):
            return
        self.copy(p, dest)

    def link_if_changed(self, p, dest):
        """The retail file itself in the game directory, hard-linked, or
        copied where it cannot be (another filesystem)."""
        if dest.exists() and (os.path.samefile(self.root / p, dest)
                              or self.same_bytes(p, dest)):
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        tmp.unlink(missing_ok=True)
        try:
            os.link(self.root / p, tmp)
        except OSError:
            shutil.copyfile(self.root / p, tmp)
        tmp.replace(dest)


class Manifest:
    def __init__(self, gamedir):
        self.path = Path(gamedir) / "MANIFEST.txt"
        self.rows = {}
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                if "\t" in line and not line.startswith("#"):
                    origin, p = line.split("\t", 1)
                    self.rows[p] = origin

    def add(self, relpath, origin):
        self.rows[relpath] = origin

    def save(self):
        with open(self.path, "w") as f:
            f.write("# origin<TAB>path, one row per file build/all.sh put here\n")
            for p in sorted(self.rows, key=str.lower):
                f.write(f"{self.rows[p]}\t{p}\n")


def rez_pe_entries(path):
    """(name, pos, size) of every entry in a .rez that is a PE image."""
    rez = Rez(path)
    out = []
    for name, pos, sz in list(rez.walk()):
        if sz < 2:
            continue
        rez.f.seek(pos)
        if rez.f.read(2) == b"MZ":
            out.append((name, pos, sz))
    rez.f.close()
    return out


def scrub_rez(path):
    """Overwrite every PE entry of a .rez with zeros. Idempotent."""
    hits = rez_pe_entries(path)
    with open(path, "r+b") as f:
        for _name, pos, sz in hits:
            f.seek(pos)
            f.write(b"\0" * sz)
    return hits


def cmd_resources(retaildir, gamedir):
    gamedir = Path(gamedir)
    gamedir.mkdir(parents=True, exist_ok=True)
    man = Manifest(gamedir)
    r = Retail(retaildir)
    for p in r.files:
        top = p.split("/", 1)[0]
        if top not in DATA_DIRS or "/" not in p:
            continue
        if r.head(p) == b"MZ":
            sys.exit(f"retailextract: {r.name}:{p} is a binary")
        if p.lower().endswith(REWRITTEN):
            r.copy_own(p, gamedir / p)
        else:
            r.link_if_changed(p, gamedir / p)
        man.add(p, f"data {r.name}:{p}")
    for name, copy in RETAIL_COPIES:
        p = r.find(name)
        r.copy_if_changed(p, gamedir / copy)
        man.add(copy, f"data {r.name}:{p}")
    for name in REZ:
        p = r.find(name)
        dest = gamedir / p
        # A copied rez (its retail binaries zeroed) differs from the retail
        # file on purpose, so its bytes cannot be compared. A stamp of the
        # retail file it came from (outside the game directory, so that no
        # package takes it) tells when the disc changed: same size, other
        # bytes. A linked rez is the retail file itself, or not.
        copied = bool(rez_pe_entries(r.root / p))
        st = (r.root / p).stat()
        stamp = gamedir.parent / ".retail-src" / gamedir.name / p
        want = f"{st.st_size} {st.st_mtime_ns} {st.st_ino}\n"
        have = stamp.read_text() if stamp.exists() else None
        if not dest.exists() or dest.stat().st_size != r.size(p) \
                or (copied and have != want) \
                or (not copied and not os.path.samefile(r.root / p, dest)
                    and not r.same_bytes(p, dest)):
            print(f"== {r.name}:{p} -> {p}")
            if copied:
                r.copy(p, dest)
            else:
                r.link_if_changed(p, dest)
        if copied and have != want:
            stamp.parent.mkdir(parents=True, exist_ok=True)
            stamp.write_text(want)
        for ename, _pos, sz in scrub_rez(dest):
            print(f"   {p}: retail binary {ename} ({sz} bytes) zeroed")
        man.add(p, f"data {r.name}:{p} (game binaries inside zeroed)")
    man.save()


def cmd_thirdparty(retaildir, gamedir, middleware="retail"):
    gamedir = Path(gamedir)
    man = Manifest(gamedir)
    r = Retail(retaildir)
    skip = {name for name, _ in OPEN_RUNTIME} if middleware == "open" else set()
    n = 0
    for p in r.files:
        if "/" in p or not is_third_party(p) or p.lower() in skip:
            continue
        r.copy_if_changed(p, gamedir / p)
        man.add(p, f"THIRD-PARTY {r.name}:{p}")
        n += 1
    man.save()
    print(f"== third-party runtime: {n} files ("
          + ("" if skip else "Bink, ") + "the Microsoft C++ and MFC runtime)")


def cmd_openruntime(extdir, gamedir):
    gamedir = Path(gamedir)
    gamedir.mkdir(parents=True, exist_ok=True)
    man = Manifest(gamedir)
    for name, origin in OPEN_RUNTIME:
        # (over a retail copy an earlier build left, whatever its case)
        for f in gamedir.iterdir():
            if f.is_file() and f.name.lower() == name and f.name != name:
                f.unlink()
                man.rows.pop(f.name, None)
        shutil.copyfile(Path(extdir) / name, gamedir / name)
        man.add(name, f"EXT {origin} (build/ext.sh)")
        print(f"   {name}  <-  {origin}")
    ndm = install_directmusic(gamedir, man) if DIRECTMUSIC_MANIFESTS else 0
    man.save()
    print(f"== open runtime: {len(OPEN_RUNTIME)} file(s) (Bink on FFmpeg)"
          + (f", and {ndm} for Microsoft's DirectMusic" if ndm else ""))


def install_directmusic(gamedir, man):
    """Microsoft's DirectMusic DLLs, as ms_<name>.dll, and the layout's
    manifests into the game directory; the number of files. Without
    DIRECTMUSIC_SRC, none, and an earlier build's are removed (a manifest
    naming missing files would break DirectMusic on Windows)."""
    import hashlib
    import xml.dom.minidom
    targets = ["ms_" + n for n in DIRECTMUSIC] + [dest for _src, dest in DIRECTMUSIC_MANIFESTS]
    sums = DIRECTMUSIC_SRC / "SHA256SUMS"
    if not sums.exists():
        for t in targets:
            if (gamedir / t).exists():
                (gamedir / t).unlink()
                print(f"   removed {t}")
            man.rows.pop(t, None)
        print(f"   WARNING: no {DIRECTMUSIC_SRC}/ -- no DirectMusic in the game directory, "
              "so no music under Wine or Proton unless the prefix has Microsoft's")
        return 0
    want = dict(reversed(line.split()) for line in sums.read_text().splitlines() if line.strip())
    for n in DIRECTMUSIC:
        got = hashlib.sha256((DIRECTMUSIC_SRC / n).read_bytes()).hexdigest()
        if want.get(n) != got:
            sys.exit(f"{DIRECTMUSIC_SRC / n}: SHA-256 {got} is not the one SHA256SUMS pins")
        shutil.copyfile(DIRECTMUSIC_SRC / n, gamedir / ("ms_" + n))
        man.add("ms_" + n, f"THIRD-PARTY Microsoft DirectMusic, {DIRECTMUSIC_SRC}/{n}")
        print(f"   ms_{n}  <-  {DIRECTMUSIC_SRC}/{n}")
    for src, dest in DIRECTMUSIC_MANIFESTS:
        # Windows will not start an executable whose manifest is not
        # well-formed XML (Wine is more forgiving)
        try:
            xml.dom.minidom.parse(src)
        except Exception as e:
            sys.exit(f"{src}: not well-formed XML ({e})")
        shutil.copyfile(src, gamedir / dest)
        man.add(dest, f"ours {src}")
        print(f"   {dest}  <-  {src}")
    return len(targets)


def cmd_reference(retaildir, refdir):
    refdir = Path(refdir)
    refdir.mkdir(parents=True, exist_ok=True)
    r = Retail(retaildir)
    for name in REFERENCE:
        p = r.find(name)
        r.copy(p, refdir / name)
        print(f"== {r.name}:{p} -> {refdir / name}")
    for entry in REFERENCE_GAME:
        name, out = entry[0], entry[1]
        p = r.find(entry[2] if len(entry) > 2 else REFERENCE_REZ)
        rez = Rez(str(r.root / p))
        found = {path.lower(): (pos, size) for path, pos, size in rez.walk()}
        if name.lower() not in found:
            sys.exit(f"retailextract: no {name} in {r.name}:{p}")
        pos, size = found[name.lower()]
        rez.f.seek(pos)
        (refdir / out).write_bytes(rez.f.read(size))
        rez.f.close()
        print(f"== {r.name}:{p}:{name} -> {refdir / out}")


def cmd_audit(gamedir):
    gamedir = Path(gamedir)
    man = Manifest(gamedir)
    bad = 0
    rows = []
    for root, _dirs, files in os.walk(gamedir, followlinks=True):
        for fn in files:
            full = Path(root) / fn
            rel = str(full.relative_to(gamedir))
            with open(full, "rb") as f:
                head = f.read(2)
            if head == b"MZ":
                origin = man.rows.get(rel, "UNKNOWN")
                # only what we built and the third-party runtime belong
                # in a game directory (a RETAIL row is a stale manifest's);
                # an INTERIM row is a retail binary the project has no
                # source for yet, which build/all.sh puts there knowingly
                if not origin.startswith(("built ", "THIRD-PARTY ", "EXT ", "INTERIM ")):
                    bad += 1
                rows.append((origin, rel, full.stat().st_size))
            elif fn.lower().endswith(".rez"):
                # an archive the build made of its own binaries (Shogo's
                # ShogoL.rez) holds what we built; in any other the
                # retail binaries must have been zeroed
                ours = man.rows.get(rel, "").startswith("built ")
                for ename, _pos, sz in rez_pe_entries(full):
                    if ours:
                        rows.append((man.rows[rel], f"{rel}:{ename}", sz))
                    else:
                        rows.append(("INSIDE A REZ ARCHIVE", f"{rel}:{ename}", sz))
                        bad += 1
    order = {"built": 0, "EXT": 1, "THIRD-PARTY": 2, "INTERIM": 3}
    rows.sort(key=lambda r: (order.get(r[0].split()[0], 3), r[1].lower()))
    print(f"{'size':>9}  {'file':<24} origin")
    for origin, rel, sz in rows:
        print(f"{sz:>9}  {rel:<24} {origin}")
    count = lambda kind: sum(1 for r in rows if r[0].startswith(kind))
    print(f"{len(rows)} PE files: {count('built')} built from our source, "
          + (f"{count('EXT')} open-source replacements (build/ext.sh), " if count('EXT') else "")
          + f"{count('THIRD-PARTY')} third-party runtime, "
          + (f"{count('INTERIM')} retail binaries with no source yet (INTERIM), " if count('INTERIM') else "")
          + f"{bad} unaccounted for")
    return 1 if bad else 0


RT_CURSOR, RT_BITMAP, RT_ICON, RT_GROUP_CURSOR, RT_GROUP_ICON = 1, 2, 3, 12, 14


def pe_resources(img):
    """{(type, name): data} of a PE image's resources, the first language of
    each. A string type or name is upper case, as rc.exe stores it."""
    pe = struct.unpack_from("<I", img, 0x3C)[0]
    nsec = struct.unpack_from("<H", img, pe + 6)[0]
    optsz = struct.unpack_from("<H", img, pe + 20)[0]
    rva = struct.unpack_from("<I", img, pe + 24 + 96 + 2 * 8)[0]   # directory 2
    if not rva:
        return {}
    secs = []
    for i in range(nsec):
        o = pe + 24 + optsz + 40 * i
        vsz, va, rawsz, raw = struct.unpack_from("<IIII", img, o + 8)
        secs.append((va, max(vsz, rawsz), raw))

    def off(r):
        for va, sz, raw in secs:
            if va <= r < va + sz:
                return raw + r - va
        raise ValueError(f"resource RVA {r:#x} outside every section")

    base = off(rva)

    def name(v):
        if v & 0x80000000:
            o = base + (v & 0x7FFFFFFF)
            n = struct.unpack_from("<H", img, o)[0]
            return img[o + 2:o + 2 + 2 * n].decode("utf-16-le").upper()
        return v

    def entries(o):
        nn, ni = struct.unpack_from("<HH", img, o + 12)
        for i in range(nn + ni):
            yield struct.unpack_from("<II", img, o + 16 + 8 * i)

    out = {}
    for t, tsub in entries(base):
        for n, nsub in entries(base + (tsub & 0x7FFFFFFF)):
            for _lang, leaf in entries(base + (nsub & 0x7FFFFFFF)):
                drva, dsz = struct.unpack_from("<II", img, base + leaf)
                out[(name(t), name(n))] = img[off(drva):off(drva) + dsz]
                break
    return out


def icon_file(res, group):
    """An RT_GROUP_ICON and its images as an .ico file."""
    g = res[(RT_GROUP_ICON, group)]
    n = struct.unpack_from("<H", g, 4)[0]
    head, body, at = struct.pack("<HHH", 0, 1, n), b"", 6 + 16 * n
    for i in range(n):
        w, h, cc, rsv, planes, bpp, _size, rid = struct.unpack_from("<BBBBHHIH", g, 6 + 14 * i)
        data = res[(RT_ICON, rid)]
        head += struct.pack("<BBBBHHII", w, h, cc, rsv, planes, bpp, len(data), at + len(body))
        body += data
    return head + body


def cursor_file(res, group):
    """An RT_GROUP_CURSOR and its images as a .cur file (an RT_CURSOR is
    the hot spot, then the image; the group gives twice the height)."""
    g = res[(RT_GROUP_CURSOR, group)]
    n = struct.unpack_from("<H", g, 4)[0]
    head, body, at = struct.pack("<HHH", 0, 2, n), b"", 6 + 16 * n
    for i in range(n):
        w, h2, _planes, _bpp, _size, rid = struct.unpack_from("<HHHHIH", g, 6 + 14 * i)
        data = res[(RT_CURSOR, rid)]
        hx, hy = struct.unpack_from("<HH", data, 0)
        dib = data[4:]
        head += struct.pack("<BBBBHHII", w, h2 // 2, 0, 0, hx, hy, len(dib), at + len(body))
        body += dib
    return head + body


def bmp_file(dib):
    """An RT_BITMAP (a packed DIB) as a .bmp file."""
    hsz, bpp, used = (struct.unpack_from("<I", dib, 0)[0], struct.unpack_from("<H", dib, 14)[0],
                      struct.unpack_from("<I", dib, 32)[0])
    colors = used or (1 << bpp if bpp <= 8 else 0)
    return b"BM" + struct.pack("<IHHI", 14 + len(dib), 0, 0, 14 + hsz + 4 * colors) + dib


def cmd_art(retaildir, image, resdir, specs):
    r = Retail(retaildir)
    p = r.find(image)
    res = pe_resources((r.root / p).read_bytes())
    resdir = Path(resdir)
    resdir.mkdir(parents=True, exist_ok=True)

    def ident(s):
        return int(s, 0) if s[:1].isdigit() else s.upper()

    for spec in specs:
        fname, _, what = spec.partition("=")
        kind, _, rid = what.rpartition(":")
        if not fname or not kind:
            sys.exit(f"retailextract: art: bad spec {spec!r} (<file>=<kind>:<id>)")
        rid = ident(rid)
        try:
            if kind == "icon":
                data = icon_file(res, rid)
            elif kind == "cursor":
                data = cursor_file(res, rid)
            elif kind == "bitmap":
                data = bmp_file(res[(RT_BITMAP, rid)])
            elif kind.startswith("raw:"):
                data = res[(ident(kind[4:]), rid)]
            else:
                sys.exit(f"retailextract: art: unknown kind {kind!r} in {spec!r}")
        except KeyError as e:
            sys.exit(f"retailextract: art: {r.name}:{p} has no resource {e} for {spec!r}")
        dest = resdir / fname
        if not dest.exists() or dest.read_bytes() != data:
            dest.write_bytes(data)
        print(f"   {dest}  <-  {r.name}:{p} {what}")


def main():
    a = sys.argv[1:]
    cmds = {"resources": cmd_resources, "thirdparty": cmd_thirdparty,
            "openruntime": cmd_openruntime, "reference": cmd_reference}
    if len(a) >= 5 and a[0] == "art":
        cmd_art(a[1], a[2], a[3], a[4:])
    elif len(a) == 4 and a[0] == "thirdparty" and a[3] in ("retail", "open"):
        cmd_thirdparty(a[1], a[2], a[3])
    elif len(a) == 3 and a[0] in cmds:
        cmds[a[0]](a[1], a[2])
    elif len(a) == 2 and a[0] == "audit":
        sys.exit(cmd_audit(a[1]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
