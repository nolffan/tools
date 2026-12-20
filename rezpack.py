#!/usr/bin/env python3
"""Write a Monolith REZ v1 archive of files, all in its root directory. No
dependencies. The reader is rezextract.py.

Usage:
  rezpack.py [--time <unix time>] <out.rez> <file>[=<name>] ...

Each <file> becomes one entry, in the order given. Its entry name is <name>
(default: the file's own name). The part before the last dot is the entry's
name, and the part after it its 4-byte type tag, reversed ("CShell.dll" ->
name "CShell", tag "LLD"), as Monolith's RezMgr stores them. Names are kept
as given: the engines find an entry without regard to case.

The layout is RezMgr's for a new archive (Shogo's SHOGOP3.REZ is one): the
header (127 bytes of text, then the version, 1, and the other fields), each
file's data in order from offset 0xa8, then the root directory at the end.
"Is sorted" is set: the data is compact. Entry IDs count up from
10,000,000, as RezMgr numbers them. The archive's time and each entry's are
--time (default: 0), so the same inputs always give the same bytes; the
root directory's time is 0, as RezMgr writes it.

Tested against SHOGOP3.REZ: its four DLLs, given in its data order (CRES,
CSHELL, OBJECT, SRES), with --time 921031037, give the same header, data
and directory entries. Only two things differ: RezMgr gives each entry its
own time, and it lists the entries in another order (SRES first). This
writer lists them in the order given.
"""
import os
import struct
import sys

TITLE_1 = b"RezMgr Version 1 Copyright (C) 1995 MONOLITH INC.".ljust(60)
TITLE_2 = b"LithTech Resource File".ljust(60)
HEADER = b"\r\n" + TITLE_1 + b"\r\n" + TITLE_2 + b"\r\n\x1a"      # 127 bytes
FIELDS = "<10IB"                                                  # 41 bytes
DATA_START = len(HEADER) + struct.calcsize(FIELDS)                # 0xa8
FIRST_ID = 10000000


def entry_name(name):
    """(name, tag) of an entry: "CShell.dll" -> (b"CShell", b"LLD\\0")."""
    if "/" in name or "\\" in name:
        sys.exit(f"rezpack: {name}: only the root directory is supported")
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    if len(ext) > 4:
        sys.exit(f"rezpack: {name}: a type tag has at most 4 characters")
    tag = ext.upper().encode("latin-1")[::-1].ljust(4, b"\0")
    return stem.encode("latin-1"), tag


def pack(out, files, when=0):
    """files: [(path, entry name)]."""
    data = bytearray()
    entries = bytearray()
    longest = 0
    for i, (path, name) in enumerate(files):
        with open(path, "rb") as f:
            body = f.read()
        stem, tag = entry_name(name)
        pos = DATA_START + len(data)
        data += body
        # type 0 (a file), position, size, time, ID, tag, no keys, the
        # name, an empty description
        entries += struct.pack("<5I4sI", 0, pos, len(body), when, FIRST_ID + i, tag, 0)
        entries += stem + b"\0" + b"\0"
        longest = max(longest, len(stem) + 1)
    root = DATA_START + len(data)
    fields = struct.pack(FIELDS,
                         1,              # the version
                         root,           # the root directory: position,
                         len(entries),   # size,
                         0,              # time (RezMgr writes 0)
                         root,           # the next position to write
                         when,           # the archive's time
                         0,              # the largest key array
                         0,              # the longest directory name
                         longest,        # the longest entry name (with its 0)
                         0,              # the longest description
                         1)              # sorted (compact)
    tmp = out + ".part"
    with open(tmp, "wb") as f:
        f.write(HEADER + fields + data + entries)
    os.replace(tmp, out)


def main(argv):
    when = 0
    if argv[:1] == ["--time"]:
        when = int(argv[1])
        argv = argv[2:]
    if len(argv) < 2:
        sys.exit(__doc__)
    files = []
    for a in argv[1:]:
        path, eq, name = a.partition("=")
        files.append((path, name if eq else os.path.basename(path)))
    pack(argv[0], files, when)


if __name__ == "__main__":
    main(sys.argv[1:])
