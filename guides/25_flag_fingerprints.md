# 25 · Flag fingerprints: VC5 and Intel C/C++ 2.4 and 3.0

Parts of this guide are adapted from the documentation of blood2_recon
(github.com/missingno7/blood2_recon), Copyright 2026 The blood2_recon
contributors, MIT licence. The licence text is in
[`LICENSES/blood2_recon-MIT.txt`](../LICENSES/blood2_recon-MIT.txt).

[01-environment](01_environment.md), "Reading the flags off the image",
tells you how to find `/GR`, `/GX`, `/GS`, `/Gy` and the compiler from the
image. This guide adds the signs of the optimisation switches of VC5 SP3
(cl 11.00.7303) and of Intel C/C++ 2.4 (P98012) and 3.0 (98309), the
compilers of the LithTech 1.0 games and their renderers. When the signs do
not decide, rank the candidates by trial:
[26-flag-ranking](26_flag_ranking.md).

The status words are those of [24-vc5-codegen](24_vc5_codegen.md):
**confirmed** means that we compiled a small neutral test file with our
compilers in the `blood2src-build` container; **reported, not yet
confirmed here** means that blood2_recon measured it and we did not.

## 1. VC5 SP3

Count each sign over many functions. One function can be an exception
(a `#pragma optimize`, or a function that is too small to show the sign).

| Sign in the code | Switch | Status |
|---|---|---|
| Each function starts on a 16-byte boundary, and `nop` (0x90) fills the gap after `ret` | `/O2`, `/Ox`, `/Ot` (the COMDAT sections have an alignment of 16) | confirmed |
| Functions follow each other with no fill | `/O1`, `/Os` (alignment 1) | confirmed |
| `pop ecx` after a call to remove one 4-byte argument (two `pop ecx` for 8 bytes) | `/O1` or `/Os` (size). `/O2` uses `add esp, N` | confirmed |
| `push 0x10; ...; call memcpy` for a small constant size | no `/Oi`: `/O1`. `/O2` copies inline | confirmed |
| One shared epilogue for all `return` statements | `/O1`. `/O2` copies the epilogue for each `return` | confirmed |
| A multi-statement `inline` member is called, also in a small function | `/O1` (or `/Ob0`). `/O2` expands it | confirmed |
| Every inline function is called | `/Ob0` | confirmed |
| A small function that is not `inline` is expanded | `/Ob2` | reported, not yet confirmed here |
| `push ebp; mov ebp, esp` in a small function | no frame-pointer omission: `/Od`, `/Oy-`, `/Os` alone, or a `#pragma optimize` with `y` off | confirmed for `/Oy-` and `/Os` |
| Each use reloads a pointer from `[ebp+8]`; each inline argument is stored to its own `[ebp-N]` slot | no `/Og` (for example `/Ot /Oi /Oy /Ob1`, the flags of Blood II's `CShell.dll`) | confirmed |
| All functions of an object are in one `.text` section, so uncalled functions stay in the image | no `/Gy`: `/Ox` (VC5's `/O1` and `/O2` include `/Gy`) | confirmed (one section with `/Ox`) |

**`/G5`, `/GB` and `/G6`.** `/O2`, `/O2 /G5` and `/O2 /GB` gave the same
object (confirmed). `/O2 /G6` scheduled two loads in another order in our
test file (confirmed). blood2_recon found `/G6`, `/GB` and `/Ox` identical
to `/G5 /O2` in Blood II's `Object.lto` sources (reported, not yet
confirmed here). Thus `/G6` is visible only where the scheduler has a
choice. Rank it by trial.

**A file with a frame in every function.** When every function of one
object has `push ebp; mov ebp, esp`, also a function that only returns a
constant, and the neighbouring files have no frames, the file turned
optimisation off. Confirmed:

```cpp
#pragma optimize("", off)
int unopt_k(void) { return 7; }   // push ebp; mov ebp,esp; mov eax,7; pop ebp; ret
#pragma optimize("", on)
```

Tell `/Od` from a pragma by the functions from headers. Under a pragma that
follows the `#include` lines, the template functions of the headers are
still optimised, and inline functions are still expanded. Under `/Od` they
are not. Blood II's `fullintersectline.cpp` turns `g`, `t` and `y` off
with `#pragma optimize`. The project flags of its retail objects are `/O1`
in `CLIENT.EXE` and in `SERVER.DLL`: with `/O2`, the inline functions that
the file gives out of line, and their order, are not retail's (blood2src,
commit 04d4c5a).
blood2_recon reports the same sign for `LocalDriver.cpp` (16 of 16
functions with a frame).

**Switches that leave no sign.** `/YX` (an automatic precompiled header)
leaves no mark in the code. It can change the code of some functions (guide
24, section 7). Build as the IDE did.

## 2. Intel C/C++ 2.4 and 3.0

**Intel or Microsoft.** Guide 01 gives the Rich-header test (Intel objects
have no stamp). The padding is the second test. Intel fills the gaps between
functions with these instructions (confirmed for 2.4 and 3.0):

| Bytes | Instruction |
|---|---|
| `8d 74 26 00` | `lea esi, [esi+0]` |
| `8d b4 26 00 00 00 00` | `lea esi, [esi+0]` (long form) |
| `8d bc 27 00 00 00 00` | `lea edi, [edi+0]` |
| `8d 76 00`, `8d b6 00 00 00 00` | `lea esi, [esi+0]` (other forms) |
| `8b f6` | `mov esi, esi` |
| `90` | `nop` |

VC5 never makes these. Intel functions often save registers in the order
`push edi; push esi; push ebp; push ebx` (reported, not yet confirmed here).

An Intel object records its full command line in the object (confirmed:
two objects that differ only in the name of the output file differ in that
record). A linked image does not keep it, but a library of Intel objects
does.

**`-O1` or `-O2`.** Confirmed for both versions with this call:

```c
extern int take3(int, int, int);
int args(int a) { return take3(a, a + 1, 5) + 1; }
```

| `-O1` | `-O2` |
|---|---|
| `sub esp, 0xc` then `add esp, 0xc` at once, then three `push` | `sub esp, 0xc`, then `mov [esp], ...`, `mov [esp+4], ...`, `mov [esp+8], 5` |

The pair `sub esp, N` / `add esp, N` with nothing between them is a strong
sign of `-O1`. blood2_recon reports more `-O2` signs: `mov esi, esi` pads
before loop heads, `fsin` and `fcos` inline. It also reports `add esp, -N`
in the renderers, which our test files did not show (reported, not yet
confirmed here).

**2.4 or 3.0.** Confirmed, with the same source at `-O1 -Qip` and
`-O2 -Qip`:

| Source | Intel 2.4 | Intel 3.0 |
|---|---|---|
| `o->fn(o, 1)` (a function pointer in a struct) | `mov eax, [eax+4]; call eax` | `call [eax+4]` |
| `x == 1 && y == 1` | two `cmp` and branches | `sub edx, 1; sub eax, 1; or edx, eax` |
| `x * 8` | `shl eax, 3` | `add eax, eax` three times |
| `-a` (float) | `fld a; fchs` | `fld 0.0; fsub a` |
| the address of a stack array | `mov ecx, 0xc; add ecx, esp` | `lea ecx, [esp+0xc]` |
| `return 0` after a test, at `-O2` | `mov eax, 0` | `xor eax, eax` |

blood2_recon reports two more signs: `shl reg, 24; sar reg, 24` for a
sign extension is 2.4 only; and in `a = b = x`, 3.0 stores the innermost
first and 2.4 the outermost first (reported, not yet confirmed here). Its
census found 546 `call [reg+disp]` in the 2.x `d3d.ren` of Blood II and
none in the 1998 renderers: the renderers changed compilers between
December 1998 and February 1999.

**`-Qip`.** A static function with a register entry, or a function with two
entry points, is `-Qip`. Guide 09 has the details ("icl's register calling
convention is `/Qip`").

**Rules of Intel code that are not in guide 09.**

- **Independent stores come out in reverse order.** Confirmed in both
  versions at `-O1` and `-O2`: `g1 = 1; g2 = 2; g3 = 3; g4 = 4;` stores
  4, 3, 2, 1.
- **The then-block.** blood2_recon reports that Intel makes the then-block
  the target of the jump at `-O1` (555 of 565 tests). Our test file
  (section 4 of guide 24) had the then-block as the fall-through in both
  versions at `-O1` and `-O2`, with the join copied into the else-block.
  Thus the rule is not general. Check it on a matched function of the same
  file.
- **Stack slots of scalars follow the first store, not the declaration.**
  In 3.0 the local that is stored first has the lowest address; in 2.4 it
  has the highest. Declaration order, scope and names have no effect. Move
  the first assignment, for example an early `int n = 0;` (reported, not
  yet confirmed here).
- **Arrays and aggregates whose address is taken** are placed by the
  lowest internal operation number that refers to them. Source order is
  only an approximation. The compiler prints its intermediate code with
  `-Qoption,2,-mP2OPT_show_graph_pre_phase3=TRUE` and the slots with
  `-Qoption,2,-mP2OPT_show_routine_symtab_pre_phase3=TRUE`; these options
  only print and do not change the code (reported, not yet confirmed here).
- **Inline decisions** in a function go from the last block to the first;
  in an expanded copy, they go in source order. The budget is about 2000
  for a function and 230 for one callee, counted in statements and
  expressions. Inline assembly in a function stops most optimisation of
  that function (reported, not yet confirmed here).
- **Float constants.** Each function has its own packet of float constants
  in `.data1`, in the order of first use. An entry stays when its use goes
  away (for example `x * (1/y)` that becomes `x / y`). At most one `0.0`
  and one `1.0` that the compiler adds go to the head of the packet
  (reported, not yet confirmed here).
- **No TU counter.** blood2_recon saw no VC5-style dependence on the count
  of declarations. Other functions of the TU change Intel code only
  through inlining and compile order (reported, not yet confirmed here).

## 3. Inputs that are not source

A near that comes and goes from one build to the next has a cause outside
the source. Check these before you edit.

- **VC5 and the path.** The path and the name of the source file do not
  change VC5 code (guide 23). Confirmed again: the same file and header,
  compiled from a short directory and from a directory with a 120-character
  path, gave identical objects. blood2_recon reports that the order of the
  COFF symbols (not the code) of two Blood II objects changed with the
  length of the include paths (reported, not yet confirmed here). Keep the
  scratch paths of a probe the same length as the build's when you compare
  symbol indices.
- **Intel and memory.** blood2_recon reports that Intel 2.4 and 3.0 read
  memory that they did not initialise and use the addresses of their own
  memory blocks. Under Windows with address randomisation, one file came
  out in two or three versions from identical input (33 of 400 compiles
  differed). With fixed addresses, 500 compiles gave one version. It also
  saw one function change with the content of the scratch directory
  (reported, not yet confirmed here). We have not seen this under Wine.
  When an Intel near is close to a decision, compile it two times and
  compare the objects before you trust the result. Do not repeat a build
  until a varying object matches.
- **The linker host.** See guide 01, "Import order", and guide 24,
  section 9.
