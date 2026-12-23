# 23 · VC5: the declaration count breaks ties

Visual C++ 5.0 (cl 11.00, all three back ends: 7022, 7153 and 7303) can
compile one function in two ways from the same source. Which way it
uses depends on the count of declarations in the translation unit, not
on the function. When the count is different from the count in the
retail build, the function is a near. When you change the source of
the function, it stays a near.

## The symptom

- Same size, same instructions, and the differences are only in order:
  - the two operands of a commutative operation (`a + b` loads `b`
    first),
  - which of two equal values a register keeps,
  - the stack slots of temporaries of the same type (for example, six
    `DVector` temporaries from a macro that calls a function which
    returns a vector by value six times).
- Changes to the source of the function do not change the order.
  Swap the operands in the source: the code does not change.
- One function from a template or from a header compiles one way in one
  object and the other way in another object of the same retail image.

The last item is a strong sign. Example (Blood II, `Object.lto`):
`CDynArray<T>::Grow` has `new T[m_nArraySize + m_nGrowBy]`. The retail
copy in `AI_Mgr.obj` loads `m_nGrowBy` first. The retail copy in
`Script.obj` loads `m_nArraySize` first. Our build compiled both the
same way, so `/OPT:ICF` folded them into one copy, and every function
after `AI_Mgr.obj` moved by 0x90 bytes.

## The test

Put `k` unused declarations after the last `#include` of the source
file, compile, and compare the function with retail for each `k`:

```c
extern int blood2src_pad1, blood2src_pad2;      /* k = 2 */
```

One declaration with `k` declarators has the same effect as `k`
declarations. The declarations make no code and no data.

Example, `Gideon::AI_STATE_AttackClose` (Blood II, `Object.lto`
0x10020020), VC5 SP3, `/O2`:

| k | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | ... | 14 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| instructions that differ | 42 | 46 | **0** | 46 | 42 | 46 | **0** | 46 | 42 | | 11 |

The result repeats with a period of about four, but not exactly: the
count selects a slot in a table, and other symbols also go into the
table.

Where you put the declarations can also be important. For some
functions only declarations before the first `#include` change the
result, because these also change the numbers of the symbols that the
headers declare. Search both positions.

## What does not change it

These were tested on the same functions, and the result did not change:

- the name of the source file, and the length of its path,
- the size of the environment block,
- a precompiled header (`/YX`) made by another source file,
- more temporaries in the translation unit (extra calls that return a
  vector by value),
- swapping the operands in the source.

Another VC5 revision is not a fix. VS97 SP2 (7153) compiles the same as
SP3 (7303). RTM (7022), or the RTM front end with the SP3 back end,
fixes some of the functions and breaks others: it numbers the symbols
in a different way, so it gives a different result from the same
tie-break.

## VC6

VC6 (8168, 8447) did not show the effect: for 0 to 11 declarations,
`Gideon::AI_STATE_AttackClose` compiled to the same code. Do not use
this guide for VC6 nears before you do the test above with VC6.

## How to fix a near

1. Make sure that the near is of this type: the differences are only
   in order, and source changes do not move them.
2. Search `k` from 0 to 15, after the includes and before them. Score
   the whole object, not only the near: the declarations change every
   function in the translation unit, and a `k` that fixes one function
   can break another.
3. If a project builds the same source file two times (for example,
   with and without a `#define` for an add-on), the same declarations
   must make both objects retail's.
4. Put the declarations in the source with a `RETAIL:` comment that
   says why they are there. They stand in for declarations that the
   retail translation unit had, which the released source does not
   have (a different header, or a different version of the file).
   Usually you cannot know which declarations these were.

[24-vc5-codegen](24_vc5_codegen.md), section 7, gives the mechanism, the
cost of each kind of declaration, and a faster measurement: the `$S`
suffix of a local `static` is its front-end number.
