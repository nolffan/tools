# 26 · Ranking compiler flags by trial

Parts of this guide are adapted from the documentation of blood2_recon
(github.com/missingno7/blood2_recon), Copyright 2026 The blood2_recon
contributors, MIT licence. The licence text is in
[`LICENSES/blood2_recon-MIT.txt`](../LICENSES/blood2_recon-MIT.txt).
The tool `flagrank.py` is our own code.

The flags of a file decide its code before you write a line of it. Guide
01 ("Reading the flags off the image") and guide 25 tell you how to read
the flags from the image. When the signs do not decide between two or three
candidates, or when one file of a project can have its own flags, rank the
candidates by trial. This guide gives the method and the tool.

## 1. The method

1. **Make the list of candidates.** Use the signs of guide 25 and the
   project files. Put the build's current flags in the list, as the base
   line. Keep the list short: two to six flag sets.
2. **Select the files.** Use files whose source you trust: files with
   functions that are already identical, or nearly identical, under some
   flags. A file with unknown source tells you nothing about its flags.
3. **Select the functions.** Use the functions of the file that have a
   retail address. Small functions are good: they show the size switches
   (`pop ecx`, padding, `memcpy`) and they have fewer source errors. Use
   several, because one function can be an exception.
4. **Compile the file once for each flag set.** Keep every other switch as
   the build has it: the defines, the include paths, `/GX`, `/MT` and the
   precompiled header. Change only the optimisation and code-generation
   switches.
5. **Score each function against retail.** Count the identical functions
   and their bytes for each set. For the functions that are not identical,
   add up the scores of `permuter.py` (a smaller sum is nearer).
6. **Select the set.** The best set has the most identical functions and
   loses no function that the base line has. Then look at the functions
   that only one other set makes identical. A few of these can mean:
   - a `#pragma optimize` in the file (guide 25, section 1);
   - a function that belongs to another TU with other flags;
   - with VC5, a tie that the declaration count decides (guide 23). Do the
     count test before you conclude that the flags are different.
7. **Do it again on more files of the same project.** Flags are usually
   the same for a whole project, with a few files that have their own.
   NOLF's `d3d.ren` has groups of files with different Intel flags (guide
   09, "Compiler revisions"); Blood II's `LocalDriver.cpp` and
   `fullintersectline.cpp` have pragmas.
8. **Record the result** with its evidence in the project's
   `progress/COMPILERS.md`, and set the flags in `build/build.mk`.

The same method ranks compiler revisions: give `flagrank.py` a copy of the
`.cmd` file that names the other compiler (`--cmd`), and compare the two
reports.

Examples of results from this method:

- Contract J.A.C.K.'s engine projects use `/Ox /GF`, not `/O2`: no identical
  function was lost, and fewer functions stayed unwritten (guide 01).
- Blood II's `fullintersectline.cpp` in `CLIENT.EXE` uses `/O1`, not the
  project's `/O2` (blood2src, commit 04d4c5a).
- blood2_recon ranked Intel flags on the renderer files: `d3d.ren` matched
  18 of 20 functions with `-O1 -Qip` against 4 with `-O2`; `soft.ren` 20
  of 23 with `-O2 -Qip` against 7 with `-O1`. With the same source, Intel
  3.0 matched 18 of 20 functions of `d3d.ren` and Intel 2.4 matched 5; this
  showed which Intel version built the 2.x renderers (reported, not yet
  confirmed here).

## 2. `flagrank.py`

`flagrank.py` does steps 4 to 6 for one object. It uses the compile command
that `build.mk` writes beside each object (`<obj>.cmd`, the same file that
`permuter.py` uses), in the project's build container, with the repository
mounted read-only. It removes the optimisation and code-generation
switches from that command and puts the switches of each flag set just
before the source. It compiles one flag set at a time.

```sh
# rank the build's flags and three other sets for one object, on two retail functions
python3 tools/flagrank.py --repo . \
    --obj src/engine-blood2/projects/Client/Release/fullintersectline.obj \
    --variants "=;/O1;/O2;/O2 /Oy-" \
    --func '?sb_Allocate@@YAPAXPAUStructBank_t@@@Z@0x424731' \
    --func '<symbol>@<0xVA>' \
    --image CLIENT.EXE --json /tmp/rank.json
```

- `--variants`: the flag sets, separated by `;`. `=` (or an empty set) is
  the build's own command, the base line.
- `--func <symbol>@<0xVA>`: a function, by its symbol in our object and its
  retail address. Add `:<0xVA end>` or `+<size>` when the function table of
  the image does not have the size. `--funcs <file>` reads one function on
  each line.
- `--image`: the retail image (a target of `progress/targets.py`, or a
  path).
- `--strip <regex>`: the switches to remove. The default removes `/O...`,
  `/G3` to `/G6`, `/GB`, `/Gy`, `/Gf`, `/GF`, `/Op` and Intel's `-Qip...`
  and `-Qx...`. To rank `/GX` or another switch, give a regular expression
  that also matches it.
- `--target-obj <obj>`: compare with another object, not with retail (for
  tests). Without `--func`, every function of that object.

The build must exist: the `.cmd` file and the paths that it names are
written by `make`. The output has one row for each flag set, best first:

```
flag set                 identical   bytes score sum missing
/O1                              1      43         0       0
/O2                              0       0       167       0
only /O1: ?Tiny@@YAHH@Z
```

`identical` and `bytes` count the functions that are byte-identical with
relocations masked (the rule of `fndiff.py`). `score sum` adds the scores
of `permuter.py` for all functions (0 for an identical one). `missing`
counts functions that are not in the object (for example, an inline
function that the set expanded everywhere). The objects of each set stay
in the output directory, for `fndiff.py` or `objdiff.py`.

The test `tests/test_flagrank.py` compiles a small file under `/O1` and
`/O2` with VC5 and expects `/O1` to rank first. Set `FLAGRANK_TEST_REPO` to
a game repository with its build image and `msvc-5.00-7303` (for example
blood2src) to run it.

## 3. Limits

- A rank is evidence, not proof. Only an identical function proves the
  flags and the source together.
- A wrong source can prefer the wrong flags. Rank with the files that you
  trust most, and rank again when the source changes much.
- With VC5, a flag change does not change the declaration count, but the
  count can decide a function under one set and not under another. A
  function that only one set makes identical needs the count test of guide
  23 before you decide.
- With Intel, compile the winning set two times and compare the objects
  (guide 25, section 3).
