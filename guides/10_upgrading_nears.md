# 10 · Upgrading a near to identical

A **near** is a function we have written whose machine code is not the shipped
machine code. It is not a failure: a near means the shape is understood, the
types are right, and the remaining difference is small enough to name. But a
near is also the only kind of reconstruction that has *never been proven*. A
byte-identical function **is** the shipped code; a near is our guess at it,
and it has to be executed (in our linked engine images, by `make test` /
`tools/playtest.sh`) before anyone can believe it.

This guide is about closing nears. It assumes you can already read VC6 codegen
([03](03_reading_disassembly.md)) and know the fingerprint catalogue
([09](09_codegen_patterns.md)); what follows is the method and the order.

---

## Where the worklist comes from

Two tools, and which one you use depends on whether the target keeps its
symbols.

```sh
python3 tools/progress.py --nears[=target]          # PE images
python3 tools/libfndiff.py --list ButeMgrNoMFC       # static libraries
```

For a PE image there are no symbols, so `progress.py` pairs each unmatched
function of ours with a shipped *address* by length and byte agreement, and
that pairing is a heuristic you have to verify (see below). For a static
library there is nothing to guess: the shipped `.lib` keeps its objects'
symbol tables, so `libfndiff.py` matches by mangled name and cannot be wrong
about which function you are looking at. `libfndiff.py <label> <symbol>` then
prints the same report `fndiff` does. (The shipped `.lib`s come from the NOLF
Source Code v1.003 release, found through `NOLFSRC_SOURCE`, as for
`make progress`; see `progress/README.md`.)

The library targets are therefore the cheapest nears to work, and worth doing
first for that reason alone: once the pairing question is off the table, many
of them fall in a single sitting.

---

## Triage: work the worklist, closest first

```sh
python3 tools/progress.py --nears=server
```

One line per near, closest first:

```
target         shipped        ship   ours  delta  symbol
server.dll     0x1002c8aa     99     99     +0  commonphysics.obj:?Set@GlobalForceControl@@…
server.dll     0x10030cac     19     18     -1  smgr.obj:?si_GetClientRefInfoFlags@@…
…
N near-matches (M already size-exact)
```

Then, for one function:

```sh
python3 tools/fndiff.py 0x1002c8aa src/engine/server/Release/commonphysics.obj \
    '?Set@GlobalForceControl@@QAEXPAV?$_CVector@M@@@Z' --image=out/reference/server.dll
```

Two numbers at the top of the `fndiff` report decide how much attention a near
deserves, and they say more than the byte delta alone:

| signal | what it means | what to do |
|---|---|---|
| same size, same instruction count, **0 mnemonic blocks** | every instruction agrees; only *operand values* differ | one wrong constant, field offset or register; look at the byte list, it is usually a single line |
| same size, same count, 1–3 blocks | one local decision went the other way | the fix catalogue below; expect one or two experiments |
| same size, **different** instruction count | one construct expanded differently | a shape difference: a loop form, a call, an inlined operator |
| sizes differ by 10% or more | a different shape, or not the same function at all | check the pairing first (below) |

**The pairing is a heuristic: verify it before you believe it.** `progress.py`
pairs each unmatched function of ours with the best remaining shipped address
by length and byte agreement. That is good enough to stop a reconstructed
function being counted as `todo`, and not good enough to trust when you are
about to change source. Real mispairings that have turned up:

- `CFixedCollection<CCollElem08>::Reserve` paired to a function whose element
  size is 4, not 8. The tell was `shl $2` in the shipped code where ours has
  `shl $3`.
- `CFixedCollection<CCollElem28>::AllocItems` paired to a 20-byte-element
  allocator (`lea (%esi,%esi,4); shl $2` is ×20; ours is ×40).
- `CServerThread::CServerThread` paired to `LThread::LThread`, which had not
  been written at all.

So **read the shipped disassembly and check it is the function you think it
is** before diagnosing anything. An element size, a structure offset or a
string reference settles it in seconds. Our source usually carries the address
it was reconstructed from in a comment; if that address and the paired address
disagree, the pairing is wrong.

---

## Three outcomes, and telling them apart early

Every near resolves into one of three things, and knowing which one you have
saves more time than anything else in this guide.

**1. A real source fix.** The shipped code does something ours does not, for a
reason expressible in C++. These are the ones worth working. They usually show
as a small block count with a *structural* difference: a different addressing
mode, an extra load, a value kept in a register across a call.

**2. Not a near at all.** The paired shipped function is one we never wrote,
or one we wrote twice. Both have happened:

- `LThread::LThread` (0x1001587d) was missing. The class had no declared
  constructor, so VC6 inlined the compiler-generated one into every derived
  constructor, and `CServerThread::CServerThread` got paired to it. The tell
  was the shipped code zeroing **two** fields where our class had one at that
  offset. Declaring the base constructor out of line fixed both functions at
  once: the derived constructor now *calls* it, as the shipped one does.
- A file of six node-plane tests duplicated what `worldsim.cpp` had since
  reconstructed as the box projections: the same six shipped functions,
  twice, and six nears that were really one duplicate file. Before writing a
  new function, search the tree for the shipped address you are working from
  (`grep -rn 0x<addr> src/`); `tools/dupes.py` finds addresses that more than
  one of our symbols reconstructs.

**3. A documented class.** The difference is a free choice the register
allocator or the scheduler made, and no source shape moves it. These get
written up (see the last section) and left. Do not rediscover them: the
existing write-ups list what was already tried.

---

## Probe the compiler instead of guessing at it

The fastest tool in this guide is a throwaway translation unit. When a near
comes down to "which source form gives *this* instruction", do not iterate on
the real file. Write the candidate forms as separate functions in a scratch
TU, compile it once, and read all the answers at the same time. In
`make shell`:

```sh
cat > src/engine/server/zzprobe.cpp <<'EOF'
typedef unsigned int uint32;
extern void* Alloc(void* p, int a, uint32 n);
struct C { uint32 pad, items, spare, growby; void* f1(uint32, void*); … };

void* C::f1(uint32 n, void* pA) { … growby + n … }      /* the folded add   */
void* C::f2(uint32 n, void* pA) { uint32 g = growby; … } /* the shipped form */
EOF

source build/env.sh
( cd src/engine/server && run_cl /nologo /MT /W3 /O1 /D WIN32 /D NDEBUG /D _WINDOWS \
      /c /FoRelease/ zzprobe.cpp )

python3 tools/dumpfn.py src/engine/server/Release/zzprobe.obj '?f1@C@@QAEPAXIPAX@Z'
```

Use the *target's* compiler revision and flags (`CL_REV=8447`, `/O1` and no
`/GX` for `server.dll`; the per-target settings are in the header of
`build/engine.sh`), and delete the file and its `.obj` when you are done:
`engine.sh` compiles whatever it finds.

Probes settle positive and negative questions alike. Firm negatives found this
way include: no subscript form moves a SIB's base/index roles, and no
permutation of a dot product's three terms reproduces a particular shipped FPU
order. The negatives are worth as much as the positives: they turn "not tried
yet" into "not reachable", which is the difference between a near that keeps
costing time and one that is finished.

A probe also answers questions the real file cannot. Six permutations of one
expression, or four ways of writing one subscript, cost one compile in a probe
and one full rebuild-and-diff each in the tree.

---

## The fix catalogue, in the order it pays

### Count the calls, and count the pushes

Do this first, on the whole worklist at once: for every near, compare the
number of `call`, `push` and `add $N,%esp` instructions on each side of the
`fndiff` mnemonic diff. A disagreement is always a source fact (a missing
statement, a wrong prototype, a free function where the shipped code has a
thiscall), never a scheduling choice, so it is the one class of residual
guaranteed to be fixable. Examples:

- `GetCurAnimLength`, where a stale free-function declaration produced a
  cdecl `push`+`call` in place of a thiscall on the model animation;
- eight collection `Assign`/`AddFrom` instantiations, where the shipped
  `lea` of a scratch buffer plus a bare thiscall was the element type's
  **destructor**, run explicitly on the copy the walk had just made.

Neither was visible from the byte delta: the first was size-exact and the
second eight bytes short of a two-hundred-byte function.

### Read a member into a local before using it in an expression

`mov mem,%eax; add %reg,%eax` where ours has `mov %reg,%eax; add mem,%eax`
means the shipped source named the member first. See
[09](09_codegen_patterns.md) for the exact forms that work, and the one place
the rule does not hold (a pointer base folded into an addressing mode; probe
it before believing it).

### Look for the loop's own arithmetic

`lea -0x1(%eax),%ecx` … `movzwl %cx,%edi; inc %edi` in front of a `dec`/`jne`
loop is a post-decrement, `while (i--)`, not a counting `for`. The two run the
same number of times, so nothing but the codegen says which was written.

### Name a repeated member address in a local

The single most productive fix. Where the shipped code addresses a field
through a pointer register at small displacements (`(%eax)`, `0x4(%eax)`,
`0x8(%eax)`) and ours goes through `this` at the real offsets (`0x20(%ebx)`,
`0x24(%ebx)`, `0x28(%ebx)`), the source wants a pointer:

```c
	LTVector* pDir = &m_Dir;

	*pDir = m_Force;

	pDir->x /= fMag;
	pDir->y /= fMag;
	pDir->z /= fMag;
```

`fndiff` prints a hint for this one: *"ship has a lea ours lacks"*.

### Name a value that has to survive a write through a pointer

The other half of that same function (`GlobalForceControl::Set`), and the more
interesting half. Ours reloaded the magnitude from `m_fMag` before each
divide; the shipped code kept it on the FPU stack across all three. The reason
is aliasing: the vector copy writes *through a pointer*, so the compiler must
assume it might have hit `m_fMag` and reload it. The shipped build did not
reload, so the shipped source was not reading a member; it was reading a
local:

```c
	fMag = m_Force.Mag();

	m_fMag = fMag;                 /* the member, written once */

	if (fMag > 0.001f) { … /= fMag … }   /* the local, read three times */
```

Generalised: **if the shipped code keeps a value in a register or on the FPU
stack across any write it cannot prove is unaliased, the source held that
value in a local.** Conversely, if the shipped code *reloads* where ours does
not, ours has a local the shipped source did not.

### Do not wrap a loop in a guard to hoist its test

Tempting and wrong. `CNetMgr::GetPacket` is one byte from identical: the
shipped back edge jumps *past* the loop-invariant flag test and ours jumps
*to* it. The obvious fix, hoisting the test into an enclosing `if` and making
the body `for (;;)`, came out **ten bytes worse**, and so did the same guard
with a labelled backward `goto`. The guard is exactly what gives VC6 the
preheader it duplicates the loop's argument pushes into. The shipped build
hoisted the invariant out of an *unrotated* loop, which none of the compiler
revisions we hold will do; the plain `while` form stays the closest.

The rule: **when a loop's shape is one instruction off, changing the loop's
source form usually makes it worse.** Try it once, keep the shorter one.

### Move a statement across the declarations

The boundary between declarations-with-initialisers and the first real
statement is a real scheduling barrier. `ws_ProjectBoxCheap` was two bytes
short with

```c
	LTPlane*      pPlane  = pProject->m_pPlane;
	CSphereQuery* pSphere = pProject->m_pSphere;

	g_nPhysMoves++;
```

and exact with the declarations left bare and the increment above the
assignments. Declaration *order* inside one scope changes nothing (proven many
times over); this is not that.

### Use the frame size as a checksum, and as a type oracle

`sub esp,N` is free information. Add up the locals your source declares and
compare. A twelve-byte shortfall is a missing vector temporary, usually an
inlined operator's return value. A **four-byte hole between two vectors** means
one of them is not a vector: `ws_MovePoint` had two `LTVector`s filling 24 of
a 28-byte frame, and the missing dword was the second out-parameter being an
`LTPlane`. Changing the type finished the function.

When the frame size matches exactly, the local model is right and the residual
is somewhere else; that is worth knowing before you start moving declarations
around.

### Check the arm order, and which shared block survives

Covered in [09](09_codegen_patterns.md), but it is the most common cause of a
size-neutral residual, so re-read it when a diff shows one jump condition
inverted. The two rules that do the most work:

- A shared exit block at the **very end** of a function means the early
  failures were `&&`-merged into one positive guard with the failure return as
  the last statement. `ws_GetBoxStatus` went from a seven-block near to exact
  on that alone.
- Of two identical returns, VC6 keeps the **second** inline and jumps the
  first forward into it. Where the shipped build keeps the *first* inline and
  jumps backward (`CFileStream::Read` and `Write` both do), no rearrangement of
  the three exits reproduces it.

---

### The inline budget: VC6 counts the source, not the code

When retail CALLS a small function that our build INLINES (or the
reverse), the cause is usually VC6's inline budget (`/Ob2`), not the
compiler revision, the headers or the flags.

How the budget works (proved on Delta Force: Black Hawk Down, 2026-12):

- VC6 decides to inline from the size of the callee and of the caller
  BEFORE it optimises them. Code that the optimiser later removes still
  counts: dead locals, a test that is written twice, a temporary that is
  folded away.
- The original source was often a little larger than a reconstruction.
  Then its budget ran out sooner, and retail inlines less than we do.
- The margins are small. One more call of a small inline function (for
  example one `key.size()`) can change a decision.
- The budget increases with the size of the caller. A small caller has
  a fixed minimum budget.
- The budget is for the whole caller. A call later in the source can
  change the decision on an earlier, deeper call. A first call can be
  refused while a later call to the same function is inlined.
- `__forceinline` has the same budget (the DirectX 8.1 SDK's
  `D3DXINLINE` is `__forceinline`).
- A `const_iterator` costs more than an `iterator` in the C++ library:
  the conversion is one more inline call.

These do NOT change the budget: the compiler revision (8168 to 9782),
the C++ library headers of another VC6 (only `xtree` differs between
them), `/YX`, `/FD`, `/Zi`, `/Z7`, `/Gm`, `/GF`, `/Gf`, `/Gy`, `/Op`,
`/Oa`, `/Ow`, `/Ox`, `/Og`, `/GR`, `/Gi`, `/Gs`. `/Os` and `/O1` change
it, but they also change the other code.

What to do:

1. If retail does not inline a callee that we inline, make the callee
   (or the caller) larger before optimisation: add dead locals with an
   initializer (`int dd = size * 2;`), or write a test twice. Check the
   callee and the caller: both must stay identical. Example: four dead
   locals in `TestSaveFile` stop its inlining into `CountSaves`.
2. If the original form is not known, put `#pragma auto_inline(off)`
   around the callee. It gives the same code as the larger source. It is
   a correct equivalent, not a hack.
3. If retail inlines a call that we do not, the caller is too small:
   the permuter's `pad` mutation adds dead locals to the function it
   permutes (guide 22).
4. For the C++ library, try a `const_iterator`, or one more call of a
   small inline member, in the caller.

### Dead pointer increments: a branch that only the back end removes

A function that walks a buffer with a pointer (`p += n; v = *(T *)(p - n);`,
a message reader, a parser) can be near because retail keeps increments
that are dead: the last `add` of the pointer before it is no longer used,
or address forms such as `lea 2(p); movsx -2(p)` where our build folds the
additions into the addresses.

The cause (proved on Delta Force: Black Hawk Down's network code,
2026-12): the original source used the pointer in a branch that is never
taken, but that only VC6's BACK END removes. The back end decides which
increments to keep before it removes that branch, so every increment in
front of the branch stays, as in retail. Debug tracing that is off at run
time is a likely original.

The form that works:

```c
void MsgReadTrace(const void *p);     /* never defined: no call is emitted */
#define MSGTRACE(p) { int msgtrace = 0; if (msgtrace) MsgReadTrace(p); }
```

- Read each field into a local with the pointer form, put `MSGTRACE(p)`
  after the last read, then use the values.
- Write the last read with the pointer form too, even if nothing reads
  after it.
- The same dead use of an end pointer (`MSGTRACE(end)`) keeps an
  `end - p` that our build folds to a constant size.

These do not work, because the FRONT END removes the branch (or because
they change the code in other ways): `if (0)`, a `const` or `static const`
flag, `0 && f(p)`, `if (x & 0)`, a C file instead of C++, `register`, a
static or global pointer, a struct cursor, `unsigned` or `int` arithmetic
on the address, unused reads, `(void)p`, volatile reads and
`#pragma optimize`. Note: `if (0) f(p)` does keep the increments, but
only in the FIRST function of a file; a test file with one function can
mislead you.

In loops, doing the address arithmetic on an unsigned number
(`*(T *)((unsigned)(p += n) - n)`) keeps each `add` after its read.

## Before writing a near up

Run the cheap checks, in this order. Each is one command and rules out a whole
class of cause.

1. **Is it the right function?** Read the shipped disassembly. Element sizes,
   field offsets and string references identify it in seconds.
2. **Is it a compiler revision?** Rebuild the file at the other revision
   (`CL_REV=8168` or `8447`; `toolchains/README.md` lists what is held), e.g.
   `CL_REV=8168 build/engine.sh server-one <file.cpp>`. Cheap, and it has
   flipped whole functions before. It has never flipped a
   function in `collection.cpp` or `worldsim.cpp`, so do not bother again on
   those two.
3. **Is it the optimisation flags?** `/Os` without `/Og`, and `/O2`. Both
   were dramatically worse on `worldsim.cpp` (0 matches at `/O2`), which is
   itself worth recording: a negative result stops the next person repeating
   it.
4. **Does every call push what the shipped call pushes?** A prototype missing
   an argument produces register pressure that looks exactly like an
   allocation lottery. `CNetMgr::CloseConnection` was written up as a lottery
   for a long time because nobody checked.

---

## Writing it up

A near that stays in the tree carries, in a comment immediately above the
function, four things:

```c
// NEAR (89 of 89 bytes): a three-register transposition, and the one place
// the sibling lookup and this one disagree -- the shipped build advances the
// slot pointer in place there and makes a fresh register here, ours the
// other way round. Same instructions, same length, nine differing bytes, all
// of them register fields.
```

- **the two sizes**, so the next reader knows whether the shape is right;
- **what the residual actually is**, in instructions, not adjectives;
- **what was tried and ruled out**: revisions, flags and every source shape,
  named. This is the part that saves the most time, and the part most often
  skipped;
- **which catalogued class it belongs to**, if any, so the count of instances
  stays visible. Four instances of one class is evidence about the compiler;
  four unexplained one-offs is not.

Then update the class's entry in
[09-codegen-patterns](09_codegen_patterns.md) so the instance count stays
current.

## When a whole cluster is one fix

A template's instantiations are one function each in the scoreboard and one
piece of source between them, so a cluster of same-shaped nears is worth
finding before any single near is worth working. Single lines that each
closed several functions at once:

| the line | what it closed |
|---|---|
| `((T*)tmp)->~T();` after the copy-out | eight `Assign`/`AddFrom` |
| `nGrow = m_nGrowBy;` before the alloc | two `CTypedCollection::Reserve` |
| the unsatisfiable `&&` arm restored | three `CFixedCollection::Reserve` |

To spot them: sort the worklist by *symbol*, not by size, and look for a
repeated base name. `?Reserve@?$CTypedCollection@V…` eleven times over is one
function to read and eleven to bank.

The same shape has a trap in it. The linker folds template instantiations
where two element sizes produce identical code, and `progress.py` pairs what
is left by size, so the shipped address it names for one instantiation
routinely belongs to another. Two of the three fixes above were diagnosed on a
*mispaired* function and verified against the right one afterwards, by taking
the element stride out of the shipped disassembly (`shl $5` is 32 bytes,
`add $0x60,%edx` is 96) and re-running `fndiff` against the instantiation that
matches it. Always confirm which instantiation you are looking at before
concluding anything about the source.

## Check the build before the source

Some of the biggest single gains have not been source fixes at all.

**The revision.** `lithtech.exe`'s Rich header counts C++ objects at *two*
revisions, and reading only the C counts once led to the engine core being
built at the wrong one. Rebuilding the shared translation units at 8447
instead of 8168 matched five more functions immediately. The check is one
command:

```sh
python3 tools/richhdr.py out/reference/lithtech.exe   # a PE image's inventory
python3 tools/compid.py  <the shipped .lib>           # a library's exact per-object answer
```

`progress/COMPILERS.md` records what each binary was built with and the
evidence for it.

**Then sweep it per translation unit.** A mixed-revision image means some
objects want the other revision, so rebuild each file at the minority revision
in turn against an otherwise-majority set and watch the *whole-image* total
(`build/engine.sh <target> verify`, or `tools/progress.py`); per-object counts
double-count and will mislead you. Both sweeps run in a few minutes. Those
done so far came back negative (no server file wants 8168; no lithtech file
wants 8168; no server file beyond `localdriver.cpp` wants `/Os`), which is
worth as much as a positive: it retires "maybe it is the flags" for hundreds
of nears at once.

## Budget

Roughly one experiment per byte of delta, and stop. A size-exact near with one
residual block deserves two or three attempts; a hundred-byte gap deserves a
fresh look at the shape rather than a fix. The nears are not going anywhere,
and the compiler will not change its mind, but the next person's time is worth
more than the byte: a well-written near costs them nothing, and a badly
written one costs them the whole afternoon again.
