# 22 · The permuter

`permuter.py` tries many equivalent forms of the source of one function.
It compiles each form with the compiler of the build, and keeps the form
whose code is nearest to retail. Use it on a near that differs only in
register allocation, instruction order or stack layout. A person can try
ten forms by hand. The permuter tries thousands.

The permuter is in the spirit of decomp-permuter (simonlindholm), but for
VC6 (cl 12.00.x under Wine) and C++.

> **Only an identical result is a proof.** A mutation can change what
> the function does. When the code is byte-identical to retail, the
> source is correct. When it is only nearer, examine the diff before you
> keep it.

## 1. What it does

1. It reads the compile command of the object from `<obj>.cmd` (the file
   that `build.mk` writes beside each object).
2. It starts one build container for each worker. The container mounts
   the repository read-only at `/repo`. A bind mount puts the variant
   source on top of the original source file. Thus each compile has the
   same paths, flags and precompiled header as the build. The object
   goes into the scratch directory of the worker.
3. It finds the function in the source with a light tokenizer (not a
   full parser), and parses the statements of the body.
4. Each try applies one to three random mutations to the current form,
   compiles it, and scores the object.
5. A worker keeps a form if its score is equal or better. Sometimes it
   keeps a worse form (simulated annealing, `--temperature`). Sometimes
   it goes back to the best form of all workers.
6. When the mutations make only forms that it compiled before (a small
   function), a worker applies more mutations at a time. After
   `--max-dups` such mutations in sequence (default 5000), the worker
   stops.
7. It stops when a form is identical, or at `--time` or `--tries`.
8. If the best form is better than the original, a simplify step puts
   back each changed group of lines (and removes each added line) that
   the score does not need (`--no-simplify` to skip it).

The permuter does not write into the repository. It writes `best.cpp`,
`best.diff` and `log.txt` in `--out` (default: a new directory in
`/tmp`). You apply the diff by hand.

## 2. The score

The score uses the comparison of `fndiff.py`:

- 0: byte-identical, with the relocations masked.
- Otherwise: 8 × (the mnemonic diff after the best renaming of ebx, esi
  and edi) + (the mnemonic diff without renaming) + (the number of
  aligned instructions whose bytes differ) + 2 × (the difference in
  size, in bytes) + 1.

Thus a structure difference costs most, then a register difference, then
a displacement or a constant. A pure register near (the diff is 0 after
renaming) scores lower than a form with a different structure, also if
the register diff of that form is smaller. A stack layout difference
(only the frame offsets differ) has a mnemonic diff of 0 and a score of
(the number of instructions with a different offset) + 1.

## 2a. Focus

The workers compile with `/Zd`: COFF line numbers (VC6 makes the same
code with and without it). For each form that it compiles, the permuter
maps the instructions that differ from retail to their source lines (the
"hot" lines). With the probability `--focus` (default 0.75), a mutation
must change a hot line or a line next to one: the permuter makes up to 12
mutations without a compile and takes the first that does. A focused
mutation has `*` after its name in the log. `--no-focus` turns it off.

Benchmark (six near functions of `dfbhd.exe` that the farm made identical,
from their old source, two seeds, at most 1000 compiles): with focus 9 of
12 runs reached identical, without focus 8. Focus solved the two largest
functions (`SetStatFields`, 550 bytes, and `ThrowTeamGrenade`, 491 bytes)
once each; without focus neither was solved. On the small functions focus
did not help: their whole body is near the difference.

## 3. The mutations

| Name | Change |
|---|---|
| `swap` | Swap two adjacent statements. Not when one writes a name that the other uses, and not when both call a function (`--loose-calls` permits it: see section 5). |
| `decl_split` | `T x = e;` to `T x; x = e;` |
| `decl_merge` | `T x; x = e;` to `T x = e;` |
| `decl_move` | Move a declaration to the top of the function, or one statement down. A declaration with an initializer in a nested block goes to the top as `T x;`, and `x = e;` stays. |
| `return_temp` | `return e;` to `T tmp = e; return tmp;`, and the reverse. In braces when the `return` is the body of an `if`, `else` or loop without braces. |
| `temp_inline` | Replace a local that is used one time with its initializer. |
| `split_expr` | `x = A op B;` to `x = A; x op= B;` In braces when the statement is a body without braces. |
| `commute` | `a op b` to `b op a` for `+ * & \| ^ == !=`; `<` to `>` and the other relations. `&&` and `\|\|` only with `--loose`. |
| `incdec` | `++i` to `i++` where the value is not used. |
| `not` | `!x` to `(x == 0)`, `x == 0` to `!x`, `x != 0` to `x`, and a condition `x` to `x != 0`. |
| `loop` | `for` to `while` (not when the body has `continue`), and `while` to `for`. |
| `if` | `if (c) A else B` to `if (!(c)) B else A`; remove the `else` after a branch that returns; put the rest of the block in an `else`; early return in a `void` function, and the reverse. |
| `cast` | Remove a C-style cast, or add one to an arithmetic type (not a pointer or reference type). |
| `hoist` | Put a call argument, a member or an operand with `->`, `.` or a call into a new local before its statement. The type is one of the types of the parameters, the locals, the return value and `--types`. A wrong type does not compile, or does not give the retail code. |
| `decl_order` | `int a, b;` to `int b, a;` or to `int a; int b;`; change the order of a constructor's member initializers. |
| `type` | The type of an integer local: `int` to `unsigned int` or `short`, and back. (An `unsigned` counter gives `jb` for `jl`; a `short` local gives `movsx` loads.) |
| `shift` | `x << n` to `(x) * 2^n`, and `x * 2^n` to `(x) << n`. VC6 folds some of these forms into masks and keeps others. |
| `fzero` | `= 0;` to `= 0.0f;` for a field or a float local, and back. An int zero can make VC6 keep a zero in a register for all zero stores; `0.0f` gives an immediate. |
| `ternary` | `x = c ? a : b;` to `if (c) x = a; else x = b;`, and back. |
| `compound` | `x op= e;` to `x = x op (e);`, and back (`x` without calls or `++`/`--`). |
| `pad` | Add a dead local with an initializer at the top of the body (`int permPad0 = n * 2;`), or remove one that the permuter added. VC6's inline budget counts the source before optimisation, so a larger function inlines more of its calls (guide 10, "The inline budget"). |
| `trace` | After a statement that uses a pointer `p`, add a branch that is never taken and that uses `p` (`{ extern void PermTraceSink(const void *); int permTrace0 = 0; if (permTrace0) PermTraceSink(p); }`), or remove one that the permuter added. Only the back end removes the branch, so the dead increments of `p` before it stay, as in retail's message readers (guide 10, "Dead pointer increments"). No call is emitted. |

A mutation that does not compile costs one compile and is then ignored.
The permuter remembers each form that it compiled (with the white space
normalized), and does not compile it again.

## 4. Usage

Run it on the host (it starts the containers). Give the repository, the
object, the mangled symbol and the retail address:

```
ext/tools/permuter.py --repo ~/src/tron20src \
    --obj src/Game/built/Final/ObjectDll/TRON/TronTurret.obj \
    --symbol '?Fire@TronTurret@@AAE?AW4WeaponState@@XZ' \
    --addr 0x1006c4d0 --image Object --workers 6 --time 900
```

- `--image` is a target of `progress/targets.py` or an image path. The
  size comes from `--end`, or from the function table of the image
  (`out/reference/<stem>-functions.csv`), as for `fndiff.py`.
- `--func Class::Name` if the permuter cannot read the name from the
  symbol; `--line N` if the name has overloads.
- `--target-obj <obj>` compares with a function in another object, not
  with retail (the test uses it).
- `--types "HOBJECT,const WEAPON*"` gives more types for `hoist`.
- `--seed N` makes a run repeatable (with one worker).
- `--docker-image` (default `<repository name>-build`), `--root` (the
  in-container directory of the command's `cd`; default from its
  `WINEPREFIX`), `--mount HOST:CONTAINER` (more read-only mounts).
- `--verbose` writes each try to the log. `--keep` keeps the scratch
  directory (the Wine prefixes of the workers).

To stop a run, send SIGINT (Ctrl-C) or SIGTERM. The permuter then
removes its containers (`permuter-<pid>-<n>`) and writes the best form
that it found. If it is killed (SIGKILL), remove its containers with
`docker rm -f`.

Each compile of one object takes 1 to 6 seconds (Tron 2.0, with the precompiled header). Each worker uses one
processor. The first compile is the original form; the permuter stops if
it does not compile.

The object must be in the build (its `.cmd` file must exist), and the
precompiled header of its project must be current. Build the project one
time before you start.

### Tron 2.0: the release tree

Tron 2.0 compiles `out/release-tree/`, a copy of `src/` without the
`TRON20SRC_MODERN` blocks. The `.cmd` file names this tree (its
`WINEPREFIX`), so the permuter changes the copy in the release tree. The
paths in `best.diff` are relative to that tree, and are the same as the
paths in `src/`. If the function has a variant block, apply the diff by
hand.

## 5. Limits

- The tokenizer does not know types. A temporary gets a type only from
  the return type of the function or from a declaration. `split_expr`
  can change a float expression's precision. The compiler and the score
  find most errors; you must examine the rest.
- A mutation changes only the body of the function (and the member
  initializers). It does not change headers, inline functions, other
  functions in the file, or the order of functions. A near that comes
  from the inline budget (docs of the game, "inline budget") or from a
  different statement in another function is out of its reach.
- The search is random. A form that needs several mutations at the same
  time, each of which makes the score worse, is hard to find. Use more
  time, more workers or another `--seed`.
- Macros are tokens like other names. The permuter does not expand them.
- The score masks relocations: call targets and the addresses of data.
  A form that calls two functions in the other order, or that uses two
  globals in the other order, can score 0. For this reason `swap` does not
  swap two statements that both call a function (unless `--loose-calls`).
  Always run the project's call check (`callcheck.py`) on an identical
  form. Read the diff for globals that changed places.
- A form can score 0 and still be wrong: a path that returns no value
  scores 0 when the value is by chance in `eax`. The permuter refuses a
  candidate whose compile has more warnings C4715, C4716, C4035 (no
  return value) or C4700 (a local used before it is set) than the
  original. Read every identical form for what it does all the same.
- A form that is better but not identical can be wrong code: a mutation
  is a rewrite that keeps the meaning only as far as the tokenizer can
  see. Use such a form as a hint, never as source.
- Its forms are not easy to read (`if (!(!(!b)))`, `permTmp0` locals).
  After you apply an identical form, make it readable again, and check
  each change with a compile of the file.

## 6. Examples (Tron 2.0, 2026-11-24)

Eleven nears of Tron 2.0 that agents classed as register or schedule
only. Each run had 2 to 4 workers for 7 to 15 minutes. Three became
identical. A check compiled each found form again, outside the
permuter, and `fndiff.py` gave "byte-identical" for each.

`CCharacter::ShouldGib` (Object 0x10091370): retail tests the two halves
of a 64-bit flag word one at a time. The `not` and `commute` mutations
found it in 134 compiles:

```
-	if( !( nGibFlags & m_nDamageFlags ) )
+	if( (0 == ( nGibFlags & m_nDamageFlags )) )
```

`AINodeExitLevelByRezOut::ProcessOnUseCmd` (Object 0x1026ea10): retail
reads `m_hObject` before the string. `hoist` found it in 3 compiles:

```
-		g_pCmdMgr->Process( m_sOnUseCmd.c_str( ), m_hObject, hUser );
+		HOBJECT permTmp0 = m_hObject;
+		g_pCmdMgr->Process( m_sOnUseCmd.c_str( ), permTmp0, hUser );
```

`CAIGoalDash::Save` (Object 0x1020bf10): the members are `double`, and
the explicit cast moved the conversion before the vtable read. `cast`
removed both casts (59 compiles; `--types "LTFLOAT,float"`):

```
-	SAVE_FLOAT( (LTFLOAT)m_fDashMinDist );
-	SAVE_FLOAT( (LTFLOAT)m_fDashMaxDist );
+	SAVE_FLOAT( m_fDashMinDist );
+	SAVE_FLOAT( m_fDashMaxDist );
```

The permuter did not find a form for these: `TronTurret::GetTurnAmount`
(the frame is 0x18 bytes bigger in retail), `TronTurret::Fire` (x87
scheduling), `CLightCycleButeMgr::GetColorShade` (eax against ecx),
`CHUDEnergyTransfer::BuildFill` (fsubr against fadd),
`CInterfaceResMgr::GetFontForHeight` and
`CTronPlayerMgr::TronUnknownLightCycleSpectate` (esi against edi in all
of the function), `CTexturedFrame::SetRect` and the `CClusterDisc`
constructor (the order of the stores). The mutations of SetRect and of
the constructor make fewer than 40 forms. The cause of these nears is
probably outside the body of the function, or in an expression that the
mutations do not make.

## 7. The farm: every near function of a target

`permfarm.py` runs the permuter on all near functions of one target,
with no person at the machine. It needs the project's scoring run
(`out/progress/functions.csv`), the address comments in the source
(`// 0xADDR` or `/* 0xADDR` above each definition), and the build's
`<obj>.cmd` files. Run it from the root of the game repository:

```
ext/tools/permfarm.py list --target dfbhd.exe --image out/reference/dfbhd.exe \
    --src src/dfbhd --objs 'src/built/Release/dfbhd/*.obj'
setsid nohup ext/tools/permfarm.py run --jobs 5 --workers 3 --time 480 \
    > out/permfarm/farm.log 2>&1 &
ext/tools/permfarm.py report
```

- `list` writes `out/permfarm/queue.tsv`, smallest function first, and
  `out/permfarm/skipped.txt` (no address comment, no object, or no single
  symbol). `--src` takes more than one directory, separated by commas.
- `run` starts at most `--jobs` permuter runs at a time, each with
  `--workers` compiles in parallel. Keep jobs x workers at or below the
  number of processors. A run's output is in
  `/var/tmp/<repository>-permfarm/<addr>/` (`$PERMFARM_DIR`), outside the
  repository, which the permuter mounts read-only. Its Wine prefix (about
  580 MB) is removed at its end.
- A function with a `result.txt` is not run again. To run it again,
  remove its directory. To stop the farm, kill its process; to continue,
  start `run` again.
- `report` lists the results: IDENTICAL first, then better, the same,
  and errors.

Do not change the sources while the farm runs: it compiles them, and a
form that it finds is a diff against the source as it was. To work on
the sources at the same time, run the farm on a copy of the built
repository (its sources, its objects with their `.cmd` files, its Wine
drives, `ext/`, `progress/`, `out/reference/` and `out/progress/`), and
give the build image by name, because the permuter takes the image name
from the repository's name:

```
rsync -a --exclude out --exclude .git ~/src/game/ /var/tmp/game-snap/
rsync -a ~/src/game/out/reference ~/src/game/out/progress /var/tmp/game-snap/out/
cd /var/tmp/game-snap && ext/tools/permfarm.py list ... && \
    ext/tools/permfarm.py run --jobs 5 --workers 3 --time 480 -- --docker-image game-build
```

The diffs apply to the real repository as well, if its function has not
changed since the copy.

To use the results:

1. For each IDENTICAL function, apply `best.diff` (`patch -p1`).
2. Build and score. Run the call check. Remove any form that calls the
   wrong functions (it is identical only because the score masks call
   targets).
3. Read each diff for globals that changed places.
4. Make each form readable, and check each change with a compile.
5. Use the forms that are better but not identical only as hints.

The permuter uses the wall clock for `--time`. If the clock of the
machine jumps (a time sync), the runs that are in progress stop early:
run those functions again.

### Results (Delta Force: Black Hawk Down, 2026-12-02)

324 near functions of `dfbhd.exe`, 5 jobs x 3 workers, 480 s each:
about 9 hours on 16 processors.

- 21 identical (6.5 %). One of them (`EndGame`) called four functions in
  the wrong order and was not used: 20 were applied.
- 137 better, 166 the same.
- The forms that won used `if` (inverted conditions and branch order),
  `not`, `decl_order` and `decl_move`, `hoist`, `loop`, `commute` and
  `split_expr`.
- The smallest near functions (bit fields, one register swap) did not
  move. Most of the identical results were functions of 40 to 350
  bytes.
- After the run, the mutations `type`, `shift`, `fzero`, `ternary` and
  `compound` were added: each one is a source change that made near
  functions of `dfbhd.exe` identical by hand.
- The run found three faults of the permuter, now fixed: a statement
  added in front of the body of an `if` without braces left the `if`;
  `cast` put pointer casts in front of integers; `swap` swapped calls.

