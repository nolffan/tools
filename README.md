# tools/

Tools for reconstructing a binary from source until it compiles to the
bytes that shipped: matching, diffing, enumerating, scoring. They grew up in
[nolfsrc](https://github.com/nolffan/nolfsrc), the *No One Lives Forever*
reconstruction, were made target-driven in nolf2src (*No One Lives Forever
2*), and are carried by both and by cjacksrc (*Contract J.A.C.K.*) as their
`tools/`. The examples below still name NOLF2's binaries and paths; the
project's own `progress/targets.py` is what a tool reads. The three game
projects pin the same commit of these tools: a change to how they score is
made here, run against all three, and taken up by all three together, so
that one standard of proof holds for every game.

Everything here serves one of two jobs: building and running the game, or
proving, function by function, that the C++ in `src/` recompiles to exactly
the machine code that shipped. The tools are plain Python 3 with no
dependencies, plus a few shell scripts, a small C program and a Ghidra
script. The ones that disassemble use `objdump` (binutils), which the build
image has.

Most came from nolfsrc (NOLF1's reconstruction), where they were written
against NOLF1's binaries. Here they **know no binary by name**: the
binaries, their regions (`app`, `middleware` for D3DX and WONAPI,
`encrypted` for SecuROM's pages), our build of each, and where that build's
objects are come from `progress/targets.py`, which `progress.py` scores
from. A tool that takes a *target* accepts its label or stem in any case
(`Lithtech`, `server.dll`, `snddrv`) or the path of its image, and
`tgt.py` resolves it. Our side of a target is the image `make` built and
every object and library its link's response file (`<image>.rsp`) names,
so a tool needs no object directory: it reads the link. The few listed
under "Not adapted" at the end are NOLF1's, kept for reference.

**Where they sit.** A project carries them as a submodule at `ext/tools/`,
with the other submodules (`ext/toolchains/`, `ext/ffmpeg/`) beside them;
the older layout, `tools/` with `toolchains/` at the project's root, still
works. `layout.py` (and `layout.sh` for the shell scripts) works out which:
the project's root, and the submodules beside the tools. `$TOOLS_PROJECT`
names the project's root when it is not the directory above (lithtools: its
submodules are in the repository's `ext/`, its project in `legacy/talon/`).
No tool expects a `rez/` submodule: the project installs the retail game
from your own disc images (in `isos/`) into `out/retail/`, and gives its
path to the tools that read it.

Run them from the project's root (most also work from anywhere), in the
build container (`make shell`) or on a host with Python 3 and binutils.
`build/engine.sh` and the `run_*` helpers need the container, because they
compile.

**The ground truth is `out/reference/`.** `build/reference.sh` extracts the
retail 1.3 binaries there from the installed game (`out/retail/nolf2-eu-1.3/`),
with each image's function table (`<stem>-functions.csv`, from
`enumfuncs.py`) and, for the engine, its vtable table (`<stem>-vtables.csv`,
from `vtabaudit.py`). Every tool below that reads "the shipped image" reads it
from there. Nothing in the build reads it, and nothing in it is ever run.

The guides in `guides/` explain the method these tools serve, and
`docs/engine/` the engine binaries in particular. Read them first.
Guides 24 to 26 adapt parts of the documentation of blood2_recon
(github.com/missingno7/blood2_recon), Copyright 2026 The blood2_recon
contributors, under the MIT licence in `LICENSES/blood2_recon-MIT.txt`.

## The loop

Reconstructing one function of `server.dll` (see `guides/02_the_loop.md`):

```sh
build/reference.sh                       # once: the retail images and their tables

# 1. read the shipped code (and the Mac engine's name for it)
tools/exedump.py out/reference/server.dll 0x1002b705 0x1002b7a8
grep -i createserver progress/engine/mac-server-functions.csv

# 2. edit the source, rebuild just that file and match it
build/engine.sh server-one server_interface.cpp CreateServer

# 3. if it does not match: a structured diff, with hints
tools/fndiff.py 0x1002b705 src/Engine/built/Final/server/server_interface.obj CreateServer

# 4. when it does: make sure nothing else regressed, and record it
make progress && make progress-update
```

`build/engine.sh` needs the engine's projects in `build/build.mk` (the
skeleton package of `docs/engine/PLAN.md`); until then it says so. It
works the same for any project already there (`build/engine.sh snddrv
verify`, `snddrv-one s_dx8.cpp`).

**Most of the engine's source is compiled twice.** `server.dll` (/O1) is
the server, shared, kernel, net and world objects of `Lithtech.exe` (/O2)
compiled again without the client, renderer and UI
(`docs/engine/anatomy.md`, section 4). After changing such a file, rebuild
both objects (`server-one x.cpp` and `Lithtech-one x.cpp`). A function that
matches in `server.dll` but only nears in `Lithtech.exe` has source that is
already proven right: the difference is the compile (see `o2gap.py` and
`guides/12_o2_shape.md`), and editing the source to chase the exe will
regress the dll.

**`Lithtech.exe` is SecuROM-wrapped.** Its `.text` 0x565000..0x56a000 is
encrypted on disc, and all 1,514 of its `call dword ptr [IAT]` sites read
`call [0x607ec0]`, SecuROM's dispatcher. `demoimports.py` maps each site to
the import it really calls, from the unprotected engine of the 1.3
multiplayer demo, and writes a readable copy of the image for the
disassembling tools. The demo is evidence for code and data only, never for
addresses (`guides/05_exe_and_engine.md`).

## Per-target facts

| Tool | What it does |
|---|---|
| `tgt.py` | What the other tools ask instead of naming a binary: `find(name)` (label, stem or image path, any case), `app_span`, `region`/`in_app` (the scoreboard's), `built`, `objs` (our link's `.obj`/`.lib` inputs, from the `.rsp`), `objdirs`, `ourmap`, `obj_path` (the file behind a scoreboard module key, a library member unpacked), `funcs_csv`, `vtabs_csv`, `cited_src`. `tgt.py` alone lists every target and what it resolves to. |

## The engine's evidence

| Tool | What it does |
|---|---|
| `macho.py` | Reader for the Mac NOLF2 engine (`NOLF2.app/Contents/MacOS/NOLF2`, Mach-O PowerPC, not stripped) and the Mac dedicated server's `server.dll` bundle: `info`, `syms`, `funcs [regex]` (extents, demangled), `paths` (Monolith's source paths in the strings and the functions that use them), `refs <addr>`, `demangle`. Its Itanium demangler prints every name in both binaries as `c++filt` does. The counterpart of nolfsrc's `pef.py`. Install the Mac release from your own discs, and give its directory with `--root <dir>` or `$NOLF2SRC_MAC_DIR`. |
| `macinventory.py` | The inventory built on `macho.py`: every Mac engine and server function with its demangled name, size and the Jupiter source file it belongs to, with its category (engine, omni, stl, runtime, unknown) and the evidence (`defn`: the file that defines the name, `path`, `neighbour`), written to `progress/engine/mac-functions.csv`, `mac-server-functions.csv` and the per-file and per-module summary `mac_modules.md`. `macinventory.py --jupiter ../fear/Dev/Source` regenerates them byte for byte. |
| `demoimports.py` | An unprotected demo engine as the key to retail `Lithtech.exe`'s SecuROM changes, per game (`PROFILES`, picked by the retail engine's sha256 or `--game=nolf2|cjack|tron2`; NOLF2 by default): NOLF2's 1.3 multiplayer demo (one dispatcher slot, `out/mpdemo/`), Contract J.A.C.K.'s single-player demo (35 slots in `.obfzv`, `out/spdemo/`), Tron 2.0's developer build of 2003-08-05 (24 slots in `.khpb`, `out/devbuild/`). `extract <source>` copies the demo's engine from a directory where the project installed it, or unpacks it from your copy of the demo's installer (with `sfxcab.py` and `unshield`, given by `--sfxcab`/`--unshield` or `$SFXCAB`/`$UNSHIELD`), `map` writes `progress/engine/Lithtech-iat-calls.csv` (each redirected `call [IAT]` site of retail and the import it calls), `plain` writes `out/<demo>/Lithtech-readable.exe`, retail with the encrypted pages filled from the demo and the redirected calls restored, for reading only (data addresses inside the filled pages stay the demo's). Only the map is committed; the demo's code never is. |

## Building and running the game

| Tool | Used by | What it does |
|---|---|---|
| `retailextract.py` | `build/all.sh`, `build/reference.sh` | Takes what is needed from the retail game, as the project installs it from your own disc images (`out/retail/<release>/`, see `build/retail.sh`; its `MANIFEST.txt` or `.retail-files` lists its files): game data, the third-party binaries, the retail engine images for checking only (`out/reference/`), and an audit of every PE file in the game directory. |
| `rezextract.py` | `retailextract.py` | Reader for Monolith's REZ archives. Also a CLI: `rezextract.py list <rez>`. |
| `dsp2mk.py` | `build/build.mk` | Monolith's Visual C++ 6 workspace as make rules: every project of a `.dsw` and its dependencies, every compile with its configuration's flags (per-file `ADD CPP`/`SUBTRACT CPP`, `/Yc`/`/Yu`), every library and link (`P_<project>_OUT`, `P_<project>_OBJS`), the custom build steps. `CL_<project>` overrides the compiler. |
| `dsp2files.py` | by hand | Lists a VC6 `.dsp` project's source files for one configuration. |
| `jupitersrc.py` | `build/all.sh`, `build/jupiter.sh` | Copies the LithTech Jupiter SDK's source (WONAPI, CServerDir_Titan) from the directory given (the project's install of the SDK, `out/retail/lithtech-jupiter-51/` in nolf2src: `build/jupiter.sh`) into `src/Game/Libs/`. |
| `mkdeps.py` | `build/build.mk` | Header dependencies, which VC6 cannot report: follows every `#include` the way MSVC resolves it and writes the Makefile rules; for a resource script also its `rcinclude`s, the files its resources name, and the files of its directory and its `/i` ones. |
| `mkimplib.py` | by hand | Writes a COFF import library for a few named imports. |
| `mkaliasobj.py`, `mkvtabobj.py`, `mkviewobj.py` | by hand | nolfsrc's link stand-ins: an object of weak externals (one function reached under two names), full-length vtables for classes the source only partly declares, a laid-out view of a binary's globals. Fallbacks only: with the Jupiter tree's real class declarations they should be unnecessary. Their docstrings' paths are NOLF1's examples. |
| `buildcmp.py` | by hand | Compares two directories of build outputs byte for byte, ignoring the time stamps VC6's tools write. A PE image is known by its `MZ` header, whatever its suffix (`.fxd`, `.dle`, `.mll` ...). |
| `anonns.py` | `build/build.mk` (`library`) | Pins the name that VC6 gives an anonymous namespace in the string table of a COFF object. VC6 names it `?%<source><number>`, with a new 8-10 digit number on each compile. A fixed name makes the symbol lengths, and thus the link layout, reproducible: WONAPI's three anonymous namespaces decide six of ServerDir.dll's functions. Refuses an object where the name is also outside the string table. `anonns.py <object>...` rewrites in place. |
| `libextract.py` | by hand | Extracts the members of an MS COFF `.lib`. Resolves long names and removes path prefixes. `libextract.py <lib> <outdir>`. |
| `loadtest.c` | `build/engine.sh server test` | A Win32 program run under Wine: occupies `server.dll`'s preferred base so the loader relocates it, loads it, and calls `CreateServer` / `DeleteServer`. |
| `srvtest.sh` | by hand | The dedicated server's runtime test: NOLF2Srv.exe of a game directory, with a given `server.dll` (default ours; `out/reference/server.dll` is the control), hosts the first co-op level under Xvfb in the build container; ALIVE / EXITED, message boxes reported. `srvtest.sh [server.dll] [seconds] [gamedir]`. |
| `mptest.sh` | by hand | The multiplayer runtime test: NOLF2Srv.exe with a given `server.dll` (default ours; `out/reference/server.dll` is the protocol's control) hosts the first co-op level, and a `Lithtech.exe` (default ours) joins it over UDP through the LAN menus (driven with xdotool: the LAN query, the connection, the game's handshake), under one Xvfb screen in the build container; JOINED / KICKED / NOJOIN / EXITED, from both consoles (`+errorlog`, `UDPDebug 1`). `mptest.sh [server.dll] [Lithtech.exe] [seconds] [gamedir]`. |
| `servertest.sh` | by hand | The runtime test of nolfsrc's dedicated server: `NolfServ.exe` of a game directory hosts a deathmatch under Xvfb, with no user. With `SERVERTEST_CLIENT=1`, the game also joins it. Writes logs and a screenshot of each window. `servertest.sh [gamedir] [seconds]`. |
| `rendertest/` | by hand | A test harness for a renderer (NOLF2's `render_a`/`render_b`). `build.sh` links `rtest.cpp` with all objects of the `Lithtech.exe` link (`/FORCE:MULTIPLE`, so the link uses its `WinMain`). `run.sh` runs it under Wine and Xvfb, and writes `rtest.log` and `shot.png`. Tests mode lists, clears, blits and `ILTDrawPrim` without the game. Never part of the game or the score. |
| `playtest.sh`, `playtest-*.txt` | `make test` | Runs a game directory under Xvfb in the build container, optionally driving it with an input script; reports ALIVE / EXITED / CRASHED. Scripts drive the keyboard and mouse, type into the console, the test controller (`pad`, `tap`: the modern build's `##gamepad` reading `NOLF2SRC_PADTEST`), the launcher's dialogs (`wfocus`, `wclick`, with `PLAYTEST_LAUNCH`) and a window manager (`PLAYTEST_WM`); `PLAYTEST_PREFIX` runs in a fresh Wine prefix. The scripts are NOLF2's: new game, menus, zoom, display and borderless window, console, launcher, controller. |
| `releasesrc.py` | `build/env.sh`, `build/variant.sh` | The source the release build compiles: `src/` with every `NOLF2SRC_MODERN`/`NOLF2SRC_DEBUG` block resolved (`sync`, `outputs`, `strip`, `diff`). |
| `d3dsplit.py` | by hand | For a mixed-flag image whose file boundaries we do not know (NOLF's `d3d.ren`): moves named functions of a source file into a companion `<file>_os.cpp`, so each half can compile with its own flag. The companion is a full copy with the other definitions removed, so all declarations stay. `d3dsplit.py <file.cpp> <symbol>...`. |
| `mapaddr.py` | by hand | Names the function an address falls in, from a linker `.map`. |
| `agentwt.sh` | by hand | A git worktree under `.worktrees/<name>` on branch `<name>` that can build and verify on its own: the toolchains submodule (`ext/` or the root), `ext/ffmpeg/`, `out/reference/`, `out/retail/` and `isos/` hard-linked in (a symbolic link would not resolve in the container, which mounts the worktree alone). `add <name> [start]`, `rm <name>`, `list`. |

`build/env.sh` also gives the tools by hand, for experiments and the
one-object loop: `run_cl` (cl 8966, or `CL_REV=<build>`), `run_link`,
`run_lib`, `run_rc`, in build.mk's environment (S: and T: drives, the DX 8.1
SDK first), with their own Wine prefix (`out/tools-wine`).

## Scoring

| Tool | What it does |
|---|---|
| `progress.py` | The scoreboard: enumerates every function of each retail binary `progress/targets.py` lists and classifies each against our build (`identical`, `near`, `small`, `inlined`, `attempted`, `todo`; `crt`, `middleware` and `encrypted` are listed, not counted). The region decides first: a match outside `app` stays `crt` (only a target's `compiler_output` ranges count, where one of ours is placed: our own compiler-made funclets, initializers and terminators). Matches never overlap, so no byte is counted twice (the better-evidenced of two overlapping matches is kept), and a scoring driver's own initializers (`DRIVER_OBJS`) are never placed. `--nears[=<target>]`, `--todo`, `--attempted`, `--small`, `--unplaced` list rows. See `progress/README.md`. |
| `ratchet.py` | Holds a scoring run to the baseline in `progress/`: `check`, `update`, `readme`. `make progress` runs both tools. `check --complete` implies `--covered`; a target new to the baseline starts from zero. A project with several games gives each target a `game` in `progress/targets.py`: the table then has a column *Game*. `UNSCORED` there lists binaries that the tools cannot score yet: each has a row, not in the total. |
| `hashcheck.py` | The byte check without the retail binaries: `check [--no-art]` finds each function that `progress/hashes/identical.tsv` records (`progress.py --hashes` writes it) in our build through our `.map`, and compares its hash with the recorded mask. Resources and library functions too. Opt-in; see `guides/14_progress.md`, "Checking without the retail binaries". |
| `evidence.py` | `make progress` and `make progress-update` run it. Writes what a scoring run rests on as one record (`out/progress/evidence.json`, kept as `progress/evidence.json` with the baseline): the revisions of the source and the submodules, the SHA-256 of each retail image (checked against `progress/reference.sha256` before the scoring), the digests of `targets.py` and of each exclusion file, our images and their link commands, the toolchains (digested again; a mismatch fails), and the result files. |
| `datacheck.py` | The text in each image's data (strings, import and export names) against the retail image's, as multisets: fails on a difference `progress/data-known.txt` does not list with its reason. The images are `progress/targets.py`'s. `baseline [--image=<image>] <reason>` records what differs now, for a project taking the check up. `make progress` runs it. `check|update --hashes` also records the retail text as hashes; `ci` checks our text against them, without the retail images. |
| `libscan.py` | Where each library's code sits in a retail image: every function of the given `.lib`s found at exactly one address, grouped into runs. How `targets.py`'s boundaries (the C runtime, D3DX, WONAPI) were found. |
| `decoded.py` | Bytes under *structural* reconstruction: an object `big<addr>.obj` among a target's link inputs holding a function with the shipped control flow and calls but not yet byte-exact, scored by `callseq.py`. Never added to `progress.py`'s figure. |
| `decodedlt.py` | The same for a target whose reconstructions are ordinary named functions, placed by `progress/<stem>-decoded-map.csv`. `decodedlt.py <target>`. |

## Reading the retail code

| Tool | What it does |
|---|---|
| `exedump.py` | Annotated disassembly of a range of a retail image: imports resolved, string operands inline, data references tagged with their section. For `Lithtech.exe`, read `demoimports.py plain`'s copy, whose import calls are restored. |
| `dumpfn.py` | Disassembles one function of one of our objects, relocation targets annotated. |
| `enumfuncs.py` | Enumerates the functions of a symbol-less image (call targets, data pointers, callbacks, initializer pairs, exports, code after a `ret`), with sizes and a coverage figure; `--csv` writes the function table. Rows in `Lithtech.exe`'s encrypted pages are noise (the scoreboard marks them `encrypted`). |
| `tagmap.py` | Names functions from the engine's error-tag literals (`RETURN_ERROR(1, "ILTPhysics::SetVelocity", ...)`). `tagmap.py <target> [--undone]`. |
| `dataref.py` | Reads initialised data at an address, following pointers to strings. |
| `vtabmap.py` | Finds runs of pointers into `.text` (vtables) and prints each slot, labelled from a function table. |
| `vtabaudit.py` | Vtables from evidence, one table per row: table starts are the addresses constructors store; each slot records how many argument bytes its `ret` pops. |
| `sdkvtab.py` | The virtual-function order of an SDK interface, read off its header in `src/Engine/sdk/inc` (`--inc=` for another tree, such as the Jupiter one). |
| `msvcdemangle.py` | A conservative MSVC (VC6) demangler. |
| `richhdr.py` | Decodes the "Rich" header: which compiler and linker builds produced an image. The source of `progress/COMPILERS.md`. |
| `rsrc2rc.py` | Decompiles the resources of a PE image (dialogs, string tables, version info, menus, accelerators, icons, cursors, bitmaps) into an `.rc` that compiles back to the same payloads. Writes the binary resources next to it. `--resource-h` gives names to the ids. `--order=image` writes the resources in the order of their data in the image: the `.rsrc` section is then byte-identical, not only the payloads. Use `rsrcdiff.py` to prove the round trip. `rsrc2rc.py <image> <out.rc>`. |
| `compid.py` | The compiler build of each object in a COFF object or `.lib` (`@comp.id`). |
| `asmweb.py` | Renders a target's whole `app` region as one scrollable web page (`out/asmweb-<stem>.html`): every instruction, every function with its status and, where ours, its signature and object. `asmweb.py <target> [--stats]`. |
| `ghidra/decomp.sh` | Batch-decompiles an image's app region with headless Ghidra. A reading aid, never source. |

## Comparing ours with theirs

All of these mask the bytes relocations cover before comparing: a masked
match means identical up to addresses.

| Tool | What it does |
|---|---|
| `exematch.py` | Searches an image's `.text` for each function of our objects; `MATCH 0x<addr>` per function placed. What `build/engine.sh <project> verify` and the `*-one` loops run. Its totals are not authoritative; `progress.py`'s are. |
| `objdiff.py` | Compares two COFF objects or `.lib`s symbol by symbol. |
| `bindiff.py` | Compares two whole linked PE images with addresses masked, matching functions across them whatever the link order. |
| `rsrcdiff.py` | Compares two images' resources payload by payload. |
| `callcheck.py` | Checks that our calls go where the shipped calls go (a masked comparison sees a `call` as one opcode and four holes). |
| `datarefcheck.py` | Checks that our absolute data references (DIR32: globals, tables, vtables, string literals) go where the shipped ones go, as `callcheck.py` does for calls. Reports `SPLIT` (one of our symbols reaches several shipped addresses) and `MERGED` (several of ours reach one). Finds false variables that byte-identical scoring does not show. (`progress.py` now makes an identical row near when one of its operands maps to another shipped address: `out/progress/datarefs.csv`.) `datarefcheck.py <image> <obj>...`; `NAMES=<file>` writes the shipped names for `unwritten.py`. See `guides/14_progress.md`. |
| `datatabcheck.py` | Compares our initialised data tables with the retail ones entry by entry: every data symbol of our objects with relocations (C arrays of function pointers, structs with pointers, command and variable tables; not `??_7` vtables, which are `vtabcheck.py`'s). A relocated entry through the function pairing, the data votes, the text or the import name; every other byte raw; the length against the next retail object. Also the function addresses that identical code stores, and the pairing itself (`pairverify.py`): functions of ours with the same masked bytes, checked by what they call, read and store, and by what their callers call, are reported as a `SWAP` when the other assignment has no contradiction. Opt-in (`DATATAB = True` in `progress/targets.py`, or a target's `datatab`); held to `progress/datatab-known.txt`. `datatabcheck.py check\|update [--hashes]`, `ci`, `baseline <reason>`, `show <target> [--image=<copy>] [--all]`, `selftest <target>`. See `guides/14_progress.md`. |
| `pairverify.py` | The judge `datatabcheck.py` and `progress.py` share: an operand of ours against the shipped one (through the pairing, by the callee's body with its own operands checked two levels down, by the data votes, the text or the import), and the search for look-alikes paired the wrong way round. With a target's `pair_swaps` (or `PAIR_SWAPS` in `progress/targets.py`), `progress.py` uses it to put such look-alikes right before it checks the operands of identical rows. |
| `unwritten.py` | Lists our globals that no code of ours writes, but whose shipped address the shipped code writes, and the reverse. `unwritten.py <our dis> <our map> <ship dis> <ship-names.txt>` (objdump disassemblies). |
| `fpconst.py` | Checks the floating-point constants a function loads through relocations: each relocation is judged by the instruction that owns it (`x86len.py`, decoding from the function's entry), and only an x87 read of a float or double counts. `fpconst.py <image> <obj\|dir>...`, or `--targets` for every built image target, which `make progress` runs: a mismatch fails it. `--targets --hashes` also records each constant it checks as a hash; `--targets --ci` checks our constants against those hashes, without the shipped images. |
| `tests/` | Adversarial fixtures for the oracle (`python3 -m unittest discover -s tools/tests`; `test_datatab.py` for the data tables and the look-alike pairs): a wrong float literal, a relocated `mov` after an `fstp`, instruction lengths, an interior match, a shared tail, a non-start hit, whole-image identity, known and new data differences. |
| `x86len.py` | A small 32-bit x86 decoder: each instruction's length and where its displacement and immediate are, for the checkers that must know which instruction a relocated field belongs to. |
| `linkresolve.py` | After a whole-image link, maps each unresolved symbol onto the definition it really means and writes alias lines. |
| `vtabcheck.py` | Compares our linked image's vtables with the shipped ones slot by slot, and with `--calls` every call and global our identically placed functions reach. `vtabcheck.py <target>`; `--targets` checks every built target against `progress/vtab-known.txt` (`make progress` runs it; `--baseline=<reason>` records what it finds now). Only a contradiction fails: our function placed elsewhere, at the one address its body fits, while the shipped one is reached here. Folded bodies (VC7.1's /OPT:ICF: the same code under another name), same-shape bodies that fit several addresses, callees we have no matching body for, the copy protection's pages and middleware are unverified and counted apart; a table that agrees with another shipped table than the one placements map it to is the mapping's mistake if one to one. Validated by planting a wrong callee and a wrong global in a linked image: both are reported. `--targets --hashes` records what it verified (our slots, and what the checked calls and addresses reach) in `out/progress/hashes/vtab.tsv`; `--targets --ci` checks our image against that, without the shipped images. |

## Diagnosing a function that does not match

| Tool | What it does |
|---|---|
| `fndiff.py` | The main diff: byte identity if the sizes agree, otherwise the mnemonic diff, the best renaming of callee-saved registers, and hints from the fingerprints `guides/09_codegen_patterns.md` catalogues. `fndiff.py <ship-addr> <obj> <symbol> [--image=<target>]`; without `--image` the target is the one whose link read the object. |
| `nearpos.py` | Slides each unmatched function of an object over `.text` and reports where the fewest unmasked bytes differ. Reach for it first. |
| `layoutscan.py` | Finds nears whose every difference is a field displacement shifted by one constant: a struct layout error. `--image=<target>`. |
| `nearscan.py` | Runs `fndiff` over a whole near list and classifies each. `nearscan.py <target>`. |
| `permuter.py` | Tries many equivalent forms of one function's source (swapped statements, moved declarations, temporaries, commuted operands, other loop and `if` forms, casts) and keeps the form whose code is nearest to retail: for nears in register allocation, instruction order or stack layout. It compiles one object for each try, in build containers that mount the repository read-only, and writes a diff that you apply by hand. `permuter.py --repo <repo> --obj <obj> --symbol <mangled> --addr <0xVA> --image <target>`. See `guides/22_permuter.md`. |
| `flagrank.py` | Ranks compiler flag sets for one object by trial: compiles it once for each set (the build's own command from `<obj>.cmd`, with its optimisation switches replaced), and counts the listed functions that each set makes identical with retail, their bytes and the sum of `permuter.py`'s scores. `flagrank.py --repo <repo> --obj <obj> --variants "=;/O1;/O2" --func <symbol>@<0xVA> ...`. See `guides/26_flag_ranking.md`. |
| `o2gap.py` | Functions identical in `server.dll` (/O1) but not in `Lithtech.exe` (/O2): their source is proven, so what is missing is the shape /O2 sees. |
| `callseq.py` | Does our function call what the shipped one calls, in order? `--count` gives a shipped range's call count. |
| `census.py` | Compares the instruction census of a shipped function and ours. |
| `extentcheck.py` | Tests whether an enumerated row is really one function. |
| `enumcheck.py` | Validates a whole function table against a real disassembly. |
| `enumproof.py` | Proves the enumeration errors that have a mechanical proof, next to the unwritten and near rows. Decodes each row by recursive descent. If nothing else references the next row, that row is an interior block of the row in front when a branch goes to it, when it starts inside an instruction, or when the row runs into it with no return. Proposes the `screen-exclude.csv` / `extent-splits.csv` rows with their evidence; `--write` adds them. See `guides/16_tu_mapping.md`. |
| `dupes.py` | Finds shipped addresses more than one of our symbols reconstructs. `dupes.py <image> <objdir>`. |

## Picking work

| Tool | What it does |
|---|---|
| `uncovered.py` | The shipped functions nothing of ours accounts for, counting every address a function of ours matches; reports what it excludes, and why, each as its own count. `uncovered.py <target>`: only rows the scoreboard counts (`app`) are offered. |
| `callseam.py` | Ranks unreconstructed functions by how many byte-identical functions call them. |

## Not adapted

Kept from nolfsrc, not worth adapting for NOLF2, and left as they are:

* `libfndiff.py`: `fndiff.py` for a library scored against a *shipped*
  prebuilt `.lib` (NOLF's lithshared, from its source release). NOLF2's
  release ships no static library, so `progress/targets.py`'s `LIBS` is
  empty and there is nothing to compare against; library code is scored
  inside the binaries that link it, where `fndiff.py` serves.
* nolfsrc's `d3d*` tools, `pef.py`, `moddata.py` and its `p*-*.txt`
  playtest scripts are NOLF1's, and still the versions nolfsrc used: NOLF2
  has no Intel-compiled `d3d.ren` (the renderer is linked into
  `Lithtech.exe`) and its Mac engine is Mach-O (`macho.py`).

## Removed

* `mkinstall.py`: NOLF2's install scripts for its public archive. It read
  the disc images, the update and the installed retail game from a rez/
  submodule beside the tools. Each project now has its own
  `build/mkinstall.py`, which reads the project's own lists
  (`build/retail-files.txt`, `build/retail-ranges.txt`) and needs no disc
  image. nolf2src's copy holds the format of the list that the install
  scripts read. The last version here is in this repository's history
  (`git log -- mkinstall.py`).
