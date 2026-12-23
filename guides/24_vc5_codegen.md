# 24 · VC5 SP3: how the shape of the source becomes code

Parts of this guide are adapted from the documentation of blood2_recon
(github.com/missingno7/blood2_recon), Copyright 2026 The blood2_recon
contributors, MIT licence. The licence text is in
[`LICENSES/blood2_recon-MIT.txt`](../LICENSES/blood2_recon-MIT.txt).

This guide is for Visual C++ 5.0 with Visual Studio 97 SP3 (cl 11.00.7303:
the front ends `c1.dll` for C and `c1xx.dll` for C++, and the back end
`c2.exe`). Blood II, Shogo and the other LithTech 1.0 games use it
(`ext/toolchains/msvc-5.00-7303`). The guide tells you which source shapes
the compiler keeps in the code, which shapes it removes, and how the rest of
the translation unit (TU) changes one function.

Read [09-codegen-patterns](09_codegen_patterns.md) and
[23-declaration-count](23_declaration_count.md) first. Guide 09 is mostly
about VC6. Guide 23 gives the declaration-count test. This guide adds the
VC5 rules that the two guides do not have.

**How to read the status of a rule.**

- **Confirmed** means that we compiled a small neutral test file with our
  VC5 SP3 in the `blood2src-build` container and saw the result. The test
  files are not part of a game. Each one has a few lines, and the text
  tells you what they contain.
- **Reported, not yet confirmed here** means that blood2_recon measured it
  and we did not. blood2_recon used the same compiler files (the same
  SHA-256 for `cl.exe`, `c1xx.dll` and `c2.exe`). Many of its rates come
  from a corpus: it applied one mechanical change to about 3,800 functions
  that matched Blood II, compiled them again, and counted the functions
  whose code changed. Use the rates as a guide for late-1990s game C++, not
  as a law.

## 1. Sort the difference first

Before you change the source, find the class of the difference. The class
tells you where to look.

| What differs (retail against ours) | Probable cause | Section |
|---|---|---|
| Only registers, the operand order of a commutative operation, SIB base and index, or x87 operand order | TU context or an allocator tie, not the function's own statements | 6, 7 |
| The number of loads of the same field | A named local, or no local | 3 |
| The order of stores | The order of the statements | 2 |
| Block order, branch polarity, the number of `ret` instructions | The control-flow shape of the source | 4 |
| A call where the other side has inline code | The inline budget, or `/O1` against `/O2` | 5 |
| Only stack offsets | The scopes of the locals, or their reference counts | 6 |
| A constant, a condition code, a field offset | A real difference: the wrong constant, operator, signedness or layout | - |

VC5 never changes a constant, a condition or an offset to schedule code. A
different immediate value, a `jl` against a `jb`, or a different
displacement is a fault in the source or in a type (reported, not yet
confirmed here: in the corpus, a changed constant or comparison changed the
code in 97 to 99 % of the cases, and changes of form almost never gave these
signs).

## 2. Statement and store order

- **`/O2` keeps the source order of independent statements.** Two adjacent
  independent assignments that you swap change the code in about 80 % of
  the cases (reported, not yet confirmed here). Read the store order from
  retail and write the statements in that order.
- **`/O1` can move independent stores.** When the `/O1` image and the `/O2`
  image of one source store in different orders, write the `/O2` order. The
  `/O1` image then follows (reported, not yet confirmed here).
- **A constant store goes between a load and the store that uses the
  load.** Retail `load X; store constant; store f(X)` comes from
  `a = f(X); b = CONSTANT;` (reported, not yet confirmed here).
- **A chained assignment stores from right to left.** Confirmed:

  ```cpp
  struct V { float x, y, z; };
  void zero_chain(V *v) { v->x = v->y = v->z = 0.0f; }   // stores +8, +4, +0
  void zero_split(V *v) { v->x = 0.0f; v->y = 0.0f; v->z = 0.0f; }  // +0, +4, +8
  ```

  A macro that expands to a chained assignment gives the same right-to-left
  order. Guide 09 has the VC6 form with `fldz`.
- **A post-increment in an expression sets the place of the add.**
  `if (*p++ != v)` loads and advances before the compare. `if (*p != v)`
  followed by `p++;` advances later. A `p++;` statement, `++p;` and
  `p += 1;` give the same code (reported, not yet confirmed here).
- **Constants fold in one expression, not across statements.**
  `n = strlen(s) + 1; Alloc(n + 7);` adds 1 and 7. `Alloc(strlen(s) + 8)`
  adds 8 (reported, not yet confirmed here).

## 3. Locals: one load or a load at each use

- **VC5 does not keep a member load across a store or a call.** When
  retail loads `[reg+off]` again at each use, the source used the member
  expression at each use. A decompiler-style cached local makes one load.
  Remove the local at every use, not only at some uses. When retail loads
  once and keeps the value in a register, the source had a named local
  (reported, not yet confirmed here: the change was visible in 59 to 73 %
  of the corpus cases).
- **`?:` and `if`/`else` are different code.** VC5 does not convert one
  into the other. Guide 09 has the VC6 signs; the VC5 rule is the same
  (reported, not yet confirmed here).
- **A truth value from a call.** `x = f() != 0;` gives `neg`, `sbb`, `neg`.
  `p = f(); x = p != 0;` gives `xor`, `test`, `setne` (reported, not yet
  confirmed here).
- **`strlen(s) > 0` is not `s[0] != 0`.** VC5 keeps the scan (`repne
  scasb` at `/O2`, a call at `/O1`). Write the test that retail computes
  (reported, not yet confirmed here).
- **The width of the type shows.** `BOOL` results use `eax`
  (`xor eax,eax`). `char`-sized results use `al`. A `signed char` member
  loads with `movsx`.

**Spellings that VC5 makes equal.** Do not spend compiles on these. In the
corpus, none of them changed a function (reported, not yet confirmed here):

- `if (!x)` and `if (x == 0)`; `if (x)` and `if (x != 0)`; `!= NULL` and
  `!= 0`; `!!x`; casts that change nothing; extra parentheses.
- `x++;`, `++x;` and `x += 1;` as statements.
- `p[i]` and `*(p + i)`.

These are nearly equal (a few percent of the cases changed): `for` against
`while`, `x op= y` against `x = x op y`, the order of the operands of `+`,
`*`, `|`, the order of two local declarations, and the names of locals
(never at `/O2`, about 2 % at `/O1`). **The operand order of a comparison is
not equal.** `a == b` and `b == a` were different in about 20 % of the
cases, more often for floats.

## 4. Branches, returns and loops

- **The then-block follows the test.** VC5 keeps the polarity of the source
  and puts the then-block first, at `/O1` and at `/O2`. Confirmed:

  ```cpp
  int h1(void); int h2(void);
  void lay(int c, int *p)
  {
      if (c > 5) { p[0] = h1(); } else { p[1] = h2(); }
      p[2] = 9;
  }
  // cmp [esp+4],5; jle else; call h1 ...  (then-block first)
  ```

  At `/O2` the store `p[2] = 9` is copied into the end of both arms, and
  each arm has its own `ret`. At `/O1` the arms join before one store.
  When retail has the else-block first, invert the condition and swap the
  arms.
- **`/O2` gives each `return` its own epilogue. `/O1` gives one.**
  Confirmed with three guards in a function that keeps a value in a
  callee-saved register:

  ```cpp
  int ext_a(int); int ext_b(int); int ext_c(int); int ext_d(int);
  int chk_sep(int v)
  {
      int w = v * 3;
      if (!ext_a(v)) return 0;
      if (!ext_b(w)) return 0;
      if (!ext_c(v)) return 0;
      return ext_d(w);
  }
  ```

  At `/O2`, `chk_sep` has four `pop edi; pop esi; ret` exits. The same
  guards joined with `||` have two exits. At `/O1` both forms have one
  exit. Thus count the exits of the `/O2` image to find which guards were
  separate statements. An `/O1` image does not tell you this. When the guard
  leads to a large error block, retail can have one merged guard; take the
  form from a debug or sibling body when you have one.
- **An early exit in the scope of an object with a destructor.** A
  `return` lets VC5 remove the test of the destructor. A block that falls
  through to the end of the scope keeps the test, and keeps an apparently
  dead `xor reg,reg` (the state of the object) at the entry. When retail
  jumps from an early exit to a destructor test, the source had a block,
  not a `return` (reported, not yet confirmed here).
- **The exit of an endless loop.** In a `while (1)` loop, retail that
  jumps from the failed test to a block after the loop comes from
  `if (r == OK) { ... } else return FALSE;` or `if (r != OK) break;`, not
  from `if (r != OK) return FALSE;` at the top of the body (reported, not
  yet confirmed here).
- **An error block at the end.** `if (bad) goto fail; ... return TRUE;
  fail: cleanup; return FALSE;` puts the cleanup directly after the last
  check (reported, not yet confirmed here).
- **A chain of `||` in an outer `&&`.** `if (!flag && (a || b || c))`, with
  `flag` a constant false, ends with an inverted last test. The bare chain
  does not. When the last test of a chain is inverted, look for an extra
  `&&` term that the build made constant (reported, not yet confirmed
  here).
- **A `switch` with dense cases makes a jump table.** The case blocks
  follow the order of the case labels in the source.
- **Loops.** VC5 makes the same flow graph from `for` and `while`. What the
  condition reads again, and which variable counts, are visible.

## 5. Inline expansion

**`/O2` has a budget for each caller, and the order of the decisions is
fixed.** Confirmed with this test file and 4, 8 and 16 call sites:

```cpp
struct Pk { unsigned char *p; int n, cap; void grow(); };
inline void wt(Pk *k, unsigned char v) { if (k->n >= k->cap) k->grow(); k->p[k->n] = v; k->n++; }
inline void wb(Pk *k, unsigned char v) { wt(k, v); }     // a one-line wrapper
void direct16(Pk *k)  { wt(k, 1); wt(k, 2); /* ... */ wt(k, 16); }
void wrapped16(Pk *k) { wb(k, 1); wb(k, 2); /* ... */ wb(k, 16); }
```

| Function | `/O2` | `/O1` |
|---|---|---|
| `direct4`, `wrapped4`, `direct8`, `wrapped8` | every site expanded | every site calls `wt` |
| `direct16` | sites 1 to 15 expanded, site **16** calls `wt` | every site calls `wt` |
| `wrapped16` | site **1** calls `wt`, sites 2 to 16 expanded | every site calls `wt` |

- Direct sites are decided in source order. The early sites get the budget,
  and the last sites are calls.
- Sites in an expanded wrapper are decided later and from the end. The last
  sites get the budget, and the first sites are calls.
- The size of the budget depends on the size of the callee. Here it was 15
  expansions. blood2_recon measured about six for a larger packet-write
  helper (reported, not yet confirmed here).

Use the signature to find a wrapper that the source had: when retail calls
an inline function at its **first** sites and expands it at its last sites,
the original source called it through a small inline wrapper. When retail
calls it at its **last** sites, the calls were direct. Guide 09 has two VC6
observations with opposite ends ("Which end of the function loses"). The
wrapper rule can explain both. It is not yet tested with VC6.

More inline rules:

- **`/O1` does not expand a multi-statement inline function.** It does
  expand a one-line wrapper. Confirmed: in the table, `wrapped16` at `/O1`
  calls `wt` 16 times and never calls `wb`. When the `/O1` image calls a
  member and the `/O2` image has no copy of it, make the member `inline`.
- **The out-of-line copy of an inline function comes after its first
  caller.** Confirmed: `wt` follows `direct4` at `/O1` and `direct16` at
  `/O2` in the object.
- **One small accessor call changes the budget.** One genuine one-line
  inline setter, which the original called before the first site that
  differs, can push a later nested expansion out of line (reported, not yet
  confirmed here).
- **Call the inline accessor; do not write its body.** The expansion has
  its own copies of the parameters and locals. They change the register
  choice even when the arithmetic is the same. Change all the sites of a
  file together: a part change moves the budget (reported, not yet
  confirmed here).
- **`inline` on an explicit specialisation makes it a candidate for
  expansion and a COMDAT.** Without `inline`, the calls stay calls
  (reported, not yet confirmed here).
- **`memcpy` and `memset` with a constant size.** Confirmed:

  ```cpp
  #include <string.h>
  struct Q { int a, b, c, d; };
  void copy_memcpy(Q *d, const Q *s) { memcpy(d, s, sizeof(Q)); }
  void copy_assign(Q *d, const Q *s) { *d = *s; }
  ```

  At `/O1`, `copy_memcpy` calls `memcpy` and `copy_assign` uses four
  `movsd`. At `/O2` both are four `mov` pairs. When the `/O1` image calls
  `memcpy` with a constant size and the `/O2` image copies inline, the
  source called `memcpy`.

## 6. Registers and the frame

blood2_recon and the Speedy Blupi project traced `c2.exe` in a debugger.
The model below comes from these traces. It is reported, not yet confirmed
here, but it explains the observations of guide 23 and of section 5.

**Temporaries (`eax`, `ecx`, `edx`).** For each temporary, `c2` takes, in
this order:

1. the register that the temporary is copied into, when that register is
   free (a preference);
2. at `/O2`, the next free register of a rotor `eax`, `ecx`, `edx`. The
   rotor starts at `eax` in each function. It moves in the order of the
   code layout, across calls, blocks and the arms of an `if`. A loop body
   is allocated before its entry test;
3. the first free register.

At `/O1` the rotor is off. Thus at `/O2`, a register-only difference that
changes with a period of three, when you add a load before it, comes from a
temporary that the source has one time more or less before that point. A
plain copy into a named local (`t = h[k];`) does not move the rotor; an
expression temporary does.

**A load for a compare only** uses a separate picker that starts at `eax`
in each basic block and skips live registers.

**Callee-saved registers (`ebx`, `esi`, `edi`, `ebp`)** come from graph
colouring. The score uses copies between values and uses across calls.
Where the last real use of a value is, relative to the calls, changes the
choice. Braces and the place of a declaration do not.

**Commutative operands and SIB base and index.** `c2` gives each
expression a 32-bit key. The high 16 bits are its cost and shape. The low
16 bits are a hash of the symbol numbers of its variables:
`F(id) = (id ^ (id >> 16)) & 0xffff` for one variable, and the XOR of the
operands and the operator for an expression. It sorts the operands by key,
largest first. The first is the base. This is why the declaration count of
guide 23 changes operand order and nothing else. Two operands with
different costs are never reordered by a count: look for a change of form.
When `c2` expands an inline function, it gives the callee's symbols new
numbers in the order of a 1,024-entry hash table (`id & 1023`), so the order
inside an expansion depends on all the expansions before it in the TU.

**A shared zero.** `xor reg,reg` once and stores of the register, against
stores of an immediate 0, depends on the count of zero stores and zero
materialisations in a range of the function. One store more or less can
change the form.

**Stack slots.**

- A local in an inner block can use the slot of a dead local or a dead
  parameter. A local at function scope gets its own slot. Move the local
  between the function scope and the inner block to move it (reported, not
  yet confirmed here; guide 09 has the VC6 rules for parameter slots).
- Arrays at function scope are in ascending order of size, whatever the
  declaration order. Arrays in sibling blocks share one slot with the size
  of the largest (reported for `/O2`, not yet confirmed here).
- Slots are grouped by size and ordered by the count of references. When a
  function has more than 128 bytes of ordinary locals, `c2` sorts the
  slots by `1000 * references / size` with a sort that is not stable
  (reported, not yet confirmed here).
- At `/Od`, the slot order follows a hash of the local names, not the
  declaration order. Do not read the declaration order from a debug frame
  (reported, not yet confirmed here).

## 7. The translation-unit counter

Guide 23 shows that the count of declarations in a TU breaks ties. This
section gives the mechanism and a better way to measure.

**One counter for the TU.** The front end gives each symbol the next
number: declarations from all headers, parameters of prototypes, locals,
the labels of the control flow. The back end continues the same counter
after the last front-end number of the whole TU. It uses it for the copies
that inline expansion makes, its labels and float constants. Thus:

- A decision that uses a **front-end** number depends only on the
  declarations before the function.
- A decision that uses a **back-end** number depends on the whole TU,
  also on declarations after the function and on the expansions of the
  functions before it.

**Read the counter from the object.** A local `static` (and a file
`static`) gets a COFF name with the suffix `$S<n>`. `<n>` is its
front-end number. Confirmed:

```c
extern int pad_a;                                         /* the probe */
int ctr_f(void) { static int ctr_s; return ++ctr_s; }     /* _?ctr_s@?1??ctr_f@@9@9$S84 */
```

Without the probe the suffix is `$S83`. Compile a TU before and after a
header change and compare one `$S` suffix: the difference is the exact cost
of the change. This is faster than the search of guide 23.

**The cost of a construct.** Confirmed, with one probe in front of the
function above (VC5 SP3 `/O2`):

| Probe | C file (`c1`) | C++ file (`c1xx`) |
|---|---|---|
| `extern int a;` or `typedef int t;` | 1 | 1 |
| three `extern int` (three declarations, or one with three declarators) | 3 | 3 |
| `#define` | 0 | not measured |
| `void f(void);` | 1 | not measured |
| `void f(int a, int b);` | 4 | 3 |
| `void f(int, int);` | 2 | not measured |
| `struct s { int a; };` or `struct s { int a; int b; };` | 1 | 7 (two members) |
| `enum e { A, B, C };` | 4 | not measured |
| the first `#include` of a guarded empty header | 1 | 1 |
| the same header again, with the same spelling | 0 | not measured |
| the same header again, with another spelling (`E.H`, `sub\..\e.h`) | 1 | 1 |
| `int g(int a) { return a; }` | 3 | not measured |
| the same function with an `if` | 4 | not measured |
| the same function with one more local | 4 | not measured |

blood2_recon also reports (not yet confirmed here) these statement costs:
`if`/`else` 2, `while` 3, `for` 3, `switch` 4 plus 1 for each case,
`goto` with its label 2, a cast 1, `?:` 0. It reports that an unused inline
member body of a class template costs nothing until it is used.

The C and C++ front ends count differently. Measure in the language of the
file.

**The spelling of an include path is counted.** The counter spends one
number for each distinct spelling of a header path that the TU opens. A
case variant, a `..` route or a copy of the header in another directory
costs one more number, also when the content is the same. Confirmed for a
case variant and for `sub\..\`. Thus measure a candidate header at its real
path, never through a copy in a scratch directory.

**Where to put the probe.** Put K unused `extern int` declarations:

- just before the function: this moves the front-end numbers of the
  function and of all later code;
- at the end of the TU: this moves only back-end numbers;
- at the top of the TU: this moves both.

Only the positions that reach the retail code tell you which domain
decides. Then move the "before" position upwards, one block of
declarations at a time, to find where the missing declarations are. Do not
keep probes in the source. Guide 23 tells you what to do when you cannot
find the genuine declarations.

**The windows are not exact periods.** The order flips when an inequality
between hashed numbers flips. Thus a window can repeat with a period of
about 4, 16 or 64 and still skip a member.

**Coupling.** A source change in function A moves the numbers of every
later function. A correct change in A can break a matched function B. That
means that something between A and B is still not retail's. Do not undo a
change that has evidence only to keep B.

**Two images, one source.** When the `/O1` image and the `/O2` image of one
file need opposite orders from the same numbers, no count can satisfy both.
The original builds had different declarations for each image (for example
an `#ifdef` for the client). Do not make two sources.

**`/YX`.** blood2_recon reports that an automatic precompiled header can
change the code. It does not change the front-end numbers. It moves the
back-end counter by a small amount (12 or 13 in their files). Guide 23 saw
no change from a precompiled header that another file made. Both can be
true. Build as the IDE built: the same `/YX`, `/Fp` and order (reported,
not yet confirmed here).

**Another VC5 revision is not the fix.** The RTM front end numbers symbols
in a different way. With the SP3 back end it gives SP3's code plus an
offset. No other back end reproduced a function that SP3 missed (reported,
not yet confirmed here; guide 23 found the same).

## 8. Function and data order in the object

**A static function comes out directly after its first user.** VC5 writes
an extern function at its definition. It writes a static (not inline)
function after the first function that calls it, also when the static is
defined earlier. Confirmed at `/O1` and `/O2`:

```cpp
int ext_g(int);
static int helper(int a) { return ext_g(a) + ext_g(a + 1); }
int first(int a)  { return ext_g(a * 3); }
int second(int a) { return helper(a) + 1; }
int third(int a)  { return ext_g(a) - 7; }
// object order: first, second, helper, third
```

Thus the address order of retail shows the definition order of the extern
functions only. A file that you write in address order can have its static
functions at the wrong place, and so the wrong front-end numbers for
everything after them. Compile your file and check that it emits its
functions in retail's address order.

**`.bss` order is a hash order.** VC5 puts the uninitialised globals of a TU
in `.bss` in the order of a hash bucket of their names, not in declaration
order. Confirmed with ten names (eight globals and two file statics), with
this calculation:

```python
def bucket(name):
    h = 0
    for c in name.encode('ascii'):
        h = (4 * h + (h >> 4) + c) & 0xffffffff
    return (h ^ (h >> 16)) & 1023
```

- The order is ascending bucket.
- In one bucket, the order is the reverse of the first declaration (an
  earlier `extern` declaration counts).
- Globals with an explicit `= 0` come after the others, in definition
  order. Confirmed for one.

blood2_recon reports that this is the VC6 rule that the mafia-re project
documents. A `.bss` order that does not agree shows a wrong name, an
`extern` declaration that is missing or extra, or a zero initialiser.
Guide 16 uses `.bss` blocks to divide an image into TUs; in one block, use
this order.

## 9. The linker

Guide 01 already tells you that `link.exe` sorts with the `qsort` of the C
runtime that it runs on, and that Wine's `msvcrt.dll` gives another order.
blood2_recon adds (reported, not yet confirmed here):

- LINK 5.10.7303 also sorts identical COMDATs for `/OPT:ICF` by size and
  relocation count with no further key. The copy that it keeps also
  depends on the host `qsort`.
- The order of the rows of the Rich header follows the order of the
  inputs. With the `.res` input last, the objects without a stamp come
  before the `Cvtres` row.

## 10. Procedure for a near that does not move

1. Sort the difference (section 1). A constant, condition or offset is a
   real fault: correct it first.
2. When only registers, operand order or x87 order differ, do the count
   test (section 7, guide 23) before you change the function. Read a `$S`
   suffix to measure each change.
3. Count the loads of each field in retail and in ours (section 3).
4. Compare the call lists. A call at the first sites and expansions at the
   last sites means a wrapper (section 5).
5. Compare the store order (section 2) and the block order and exits
   (section 4).
6. When you have a debug build of the same or a sibling program, read its
   body first. It shows each inline call, each named local and each
   statement boundary. Several of these forms are usually necessary
   together: one change at a time often shows no progress. blood2_recon
   applied each of its single rules to 185 functions that did not match and
   got no new identical function; the complete debug forms closed them
   (reported, not yet confirmed here).
7. Do not try the spellings that VC5 makes equal (section 3).
