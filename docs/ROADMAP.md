# psolve — long-term roadmap
> **Successor document:** this file records the original phase plan (Phases
> 0–5) and its completion history. The living forward plan is
> [`docs/ROADMAP_AMBITIOUS.md`](ROADMAP_AMBITIOUS.md) (2026 → 2028).

**Goal:** a small, dependency-free, real-time solver library for interactive UI,
vector graphics, and 2D physics, that also stays feature-complete enough to
test against FlatZinc/MiniZinc.

**Core approach: fixed-point (integer) math.** psolve is an *integer* solver:
the real-time kernels (UI, VG, physics) run on fixed-point arithmetic rather
than IEEE floats. This is deliberate, for both **reliability** and
**performance**:

- **Determinism / replay safety.** Fixed point is bit-identical across
  platforms, compilers, and FPU configurations. No rounding variance, no
  NaN/Inf edge cases from float division. This is essential for networked and
  demo-replay physics.
- **Predictable cost.** Integer multiply-add and exact division are cheap and
  branch-predictable on all cores, including integer-only / embedded targets.
- **Exact comparisons & clamping.** Boxes, tolerance checks, and tie-breaking
  are exact integer comparisons, so two machines never disagree on which
  constraint binds.

Floating-point variants of each kernel are provided for prototyping and as a
cross-check (the fixed-point solver is validated against them), but the
production path is integer.

The primary target is **interactive latency**: single-digit microsecond solves
for the tiny dense systems that appear per-contact and per-layout in a game or
editor frame, executed deterministically and warm-started across frames. The
LP/QP/MIP solvers already built are the correctness backbone; the physics path
is a different algorithm family tuned for that latency.

---

## Guiding principles
1. **Zero hard dependencies.** The whole library must link with only libc/libm
   (as it does today). No Boost, no Eigen, no shared memory pools from third
   parties. This is the core differentiator the user asked for.
2. **Determinism.** Real-time physics needs reproducible results at a fixed
   timestep, across machines. All solvers should be bit-deterministic given the
   same input and iteration counts.
3. **Warm-start friendly.** Physics re-solves the *same* constraint graph each
   frame with small changes. Incremental/warm-start solving is a first-class
   feature, not an afterthought.
4. **Bounded work.** Every solver must respect iteration/time/node budgets and
   return `UNKNOWN`/partial gracefully — never spin forever (UI/input threads
   cannot block).
5. **Small, auditable, tested.** Keep LOC low; every module gets unit + fuzz +
   differential tests.

---

## Phase 0 — Done
- AVX-512 revised-simplex LP (sparse LU + steepest edge), ~1.4× GLPK on sparse LPs
- Convex QP (active-set), verified vs scipy
- MIP via branch-and-bound, verified vs brute force
- Sound feasibility-based bound tightening (FBBT) at the MIP root: outward-
  rounded activity bounds, no coefficient dropping, integer-only bound updates,
  verified vs brute force incl. tiny-coefficient/large-magnitude adversarial
  cases (`tools/fbbt_verify.py`). Prunes the branch-and-bound tree without
  changing the optimum.
- Incremental (warm-start) LP solving
- Hardened parsers + fuzzing + sanitizers (untrusted-input safe)
- OOM/error protocol, sensitivity (duals), iteration limits

### Correctness hardening pass (audit-driven)
- **No false OPTIMAL/INFEASIBLE/UNBOUNDED.** `solver_solve` now issues a
  **solution certificate**: after a claimed optimum, it re-checks the variable
  bounds and constraint rows (and that the final basis factorized).  A diverged
  or numerically broken solve reports `NUMERICAL_FAILURE` instead of a wrong
  answer.  The MIP, QP, and CLIs propagate honest statuses.
- **MIP status correctness**: a node/time-limited search that found an incumbent
  now reports status `5` (feasible, optimality NOT proven) instead of falsely
  `OPTIMAL`.  Stopped searches and numerical failures are distinct statuses.
- **QP status correctness**: the active-set solver no longer unconditionally sets
  `status=0`; KKT stationarity is verified before success, KKT failures and the
  iteration cap are reported as `QP_KKT_FAIL` / `QP_ITERATION_LIMIT`.
- **Phase I iteration limit** is reported as `ITERATION_LIMIT`, not falsely
  `INFEASIBLE`.
- **Singular-basis fix**: `remove_basic_artificials` could swap in a candidate
  that made the basis SINGULAR on rank-deficient constraint sets (e.g. big-M
  reification encodings), which then produced wrong or divergent answers.  Now a
  basic artificial at zero (a redundant row) is left basic but *pinned at 0*, so
  it preserves rank without absorbing infeasibility.
- **Free variables**: LP and MIP inputs may now use `-inf inf`. The simplex
  normalizes each such caller-visible `x` as `x⁺ − x⁻` with non-negative
  components, while solution certificates, reduced costs, warm starts, and
  row additions retain the original API dimension. Free→bounded and
  bounded→free incremental updates rebuild safely; LP/MIP regressions cover
  positive/negative optima, unboundedness, and branching.
- **Parser**: objective sense is validated (rejects `garbage`); the O(nnz²)
  insertion sort for triplets was replaced with a linear counting sort.
- **Allocation discipline**: added `psolve_realloc` / `psolve_calloc` /
  `psolve_strdup` checked helpers; the LP eta-growth and the FlatZinc
  Builder/LP construction now use them (no unchecked `realloc`).
- **`-ffast-math` is off by default** (`make FAST_MATH=1` to opt in): the default
  correctness build no longer reorders FP ops or changes NaN/Inf behaviour.
- **Differential harness fixed**: the GLPK status classifier now recognizes all
  glpsol phrasings ("LP HAS UNBOUNDED PRIMAL SOLUTION", "PROBLEM HAS NO PRIMAL
  FEASIBLE SOLUTION", ...), so the GLPK differential actually measures agreement.
  Differential results after hardening: 0 objective mismatches, 0 infeasible-as-
  optimal, GLPK canonical sweep 119/119, equality/fixed vs scipy 300/300, QP vs
  scipy 40/40.

### Known Phase I limitation
On some genuinely **infeasible** degenerate LPs the Phase-I simplex can iterate
to the iteration limit without converging to a certified verdict; it then
reports `ITERATION_LIMIT` (honest) rather than `INFEASIBLE`.  This is a
convergence weakness in the phase-I pricing, not a wrong-answer path.

---

## Phase 1 — Real-time physics kernel (PRIORITY for primary use case)
The heart of every 2D physics engine (Box2D-style) is not a general simplex but
a **projected Gauss-Seidel / sequential-impulse** solver on boxed
complementarity constraints. Small (m ≤ ~256), dense, warm-started, iterated a
fixed number of times per substep.  **All of this runs in fixed point.**

> Note: the physics-engine-specific layer (contact-point gathering, integration,
> collision broad/narrow phase, VG path geometry) belongs in *other* projects
> that consume this library.  psolve's job here is the **solver foundation** —
> kernels that are deterministic, zero-malloc, warm-start friendly, and fast.

- [x] `src/pgs.c`: floating-point projected Gauss-Seidel boxed-QP solver
      `min ½xᵀAx + bᵀx  s.t.  lo ≤ x ≤ hi` (reference / cross-check).
- [x] `src/pgs_fixed.c`: **fixed-point (integer)** PGS boxed-QP solver,
      all-integer with 128-bit accumulation, round-half-away division, rational
      SOR, bit-identical determinism.  Validated against the float reference.
- [x] **PGS-vs-LP benchmark** (`make pgs_vs_lp`): shows PGS-fixed is ~60–600×
      faster than the general LP simplex and ~10–30× faster than exact
      active-set QP on identical warm-started physics boxed problems — i.e. PGS
      is the correct foundation for a per-frame hot loop; the LP/QP solvers are
      the correctness backbone for everything else.
- [x] **Zero-malloc**: both PGS kernels already use only caller-provided arrays
      and stack (alloca) — no heap in the solve loop.  (The arena requirement
      is satisfied for the foundation; the host app supplies buffers.)
- [ ] *(moved to other projects)* Contact-block builder, broad/narrow-phase
      collision, fixed-point integration, VG path geometry.
- [x] **Fixed-point LP kernel** (`src/fx.c`, `fxsolve`): exact-rational
      two-phase full-tableau simplex.  Every number is an exact fraction
      (`__int128` intermediates), so the optimum is exact and bit-identical
      across platforms — the same determinism the fixed-point PGS kernel gives
      the physics hot loop, now for the LP backbone.  Validated against the
      double `lpsolve` (`tools/fx_verify.py`) on thousands of random feasible
      and arbitrary LPs (0 objective/status mismatches; the few divergences are
      double-solver sentinel/numerical artifacts where `fxsolve` is correct).
      Target: small, data-friendly problems (UI/layout, integer MiniZinc LPs).
      Exact arithmetic is heavier than double SIMD on large dense instances, so
      `lpsolve` remains the large-problem backbone.
- [x] **fx performance** (profiled, `make fx_bench`): a gprof trace showed ~98%
      of runtime in the pivot's gcd-reduced elimination (Euclid `%` gcd beat a
      binary/Stein gcd ~3.5× here — the compiler's single hardware division
      wins over a shift/subtract loop).  Optimizations: (1) **Dantzig's entering
      rule** (most-negative reduced cost) with a Bland fallback when the exact
      objective stops improving (anti-cycling) cut pivot count ~1.3–6× vs
      Bland's rule, which is the double solver's own trick; (2) **fast-path
      arithmetic**: all solver arrays are `0/1`-initialized (`fx_zalloc`) so the
      hot `__int128` rational ops drop the per-call `den==0` cleanup branch and
      are `static inline`; (3) **zero-skip** in the pivot elimination over the
      normalized pivot row.  Result: ~1.0–1.7× faster across examples and
      random dense/sparse instances (e.g. 216→127 µs on an n=8 dense LP) with
      identical exact results (`fx_verify` WRONG=0, ASan/UBSan clean).  The
      residual cost is the unavoidable 2-gcd-per-cell exact elimination — a
      sparse/exact *revised* simplex would be the next step for large problems.
- [ ] *(future)* Fixed-point QP kernel for UI layout / VG, when a host project
      needs an integer general QP solver.

### Phase 1 complete (foundation). Next: Phase 3 FlatZinc, Phase 2 VG/UI kernels.

---

## Phase 2 — Vector-graphics / UI geometry
Interactive vector graphics and UI layout generate many tiny, independent
convex problems. Two specialized kernels, **all in fixed point**:
- [ ] **Smallest-enclosing / containment QPs** for glyph and shape fitting
      (fixed-point PGS or integer active-set reuse).
- [ ] **Layout solver**: boxed linear constraints (min/max sizes, spacing,
      alignment) as a tiny fixed-point LP/QP solved in microseconds per frame.
- [ ] **Line-of-sight / ray / swept-collision** helpers: integer linear-algebra
      primitives usable without full LP setup.

---

## Phase 3 — FlatZinc / MiniZinc completeness (feature-completeness testing)
Implement per `docs/psolve_todo_fzn.md` — a FlatZinc reader + redefinitions so
the full MiniZinc suite can be run against psolve. This validates LP/QP/MIP
feature completeness against a huge standard corpus.

### Status (started this session — linear subset working)
- [x] **Lexer**: identifiers, ints, floats, strings, keywords, symbols,
      comments; handles `1..10` ranges (decimal-point fix).
- [x] **Parser**: predicate decls (skipped), `par`/`var` scalar + array decls,
      name→index map, array index ranges, annotations (`::output_var`,
      `::output_array`, `:: domain`), solve item (satisfy/minimize/maximize).
- [x] **Domain forms**: both `var int: x :: 1..10` (annotation) and
      `var 1..10: x` (shorthand) are read into variable bounds; decimal
      shorthand domains infer `var float` correctly.
- [x] **Constraint dispatch**: exact integer/bool `*_lin_eq/le/lt/ge/gt` and
      scalar relations, plus the continuous linear float subset
      (`float_lin_eq/le/ge`, `float_eq/le/ge`, arithmetic linearizations).
      Integer strict rows use the adjacent lattice value rather than a
      non-strict relaxation.
- [x] **Bridge**: finite fallback boxes for otherwise unbounded vars, LP solve,
      type-faithful FlatZinc output (`x = v;`, `array1d(...)`, status markers)
      + `%%%mzn-stat`.  A claimed optimization result whose objective-bearing
      variable reaches a synthetic box bound is `UNKNOWN`, never a fake optimum.
- [x] **Par-array declarations** (`array[1..n] of int: C = [...]`) incl. the
      bare-`array` form MiniZinc emits (no `par` keyword).
- [x] **Var-array aliasing**: `array[..] of var int: take = [X0,X1,...]` maps
      `take[e]` to the underlying vars so output arrays print correctly. Mixed
      views and compiler-propagated literals (e.g. `take = [X0,3]`) are retained
      exactly instead of creating unconstrained replacement variables.
- [x] **bool vars** bounded to [0,1]; array output uses `array1d(lo..hi,[..])`.
- [x] More handlers: `bool_and/or/xor/not/clause(+reif)`, `array_bool_and/or`,
      `int_neg` (fixed an `array_bool_and` constraint-sign bug).
- [x] More handlers: `int_abs`/`int_max`/`int_min` (big-M with binary flags),
      `int_times`/`float_times` (constant-operand linearization),
      `set_in` + set-domain decls (SOS1), `bool2int`/`int2float`,
      `all_different` (exact domain/permutation encoding),
      `array_int_element` + `gecode_int_element` (SOS1 element lookup).
- [x] Reified forms: exact `int_eq/le/lt/ge/gt/ne_reif`, reified linear
      `int_lin_eq/le/lt/ge/gt/ne_reif`, and bool counterparts,
      including constant reifiers.  Equality uses an explicit positive/negative
      side selector, so `r = false` really means `a != b` rather than an
      impossible conjunction; the full small-domain truth table is regression
      tested. `int_lin_ne`/`bool_lin_ne`, `int_ne`/`bool_ne` use the same exact
      selector.
- [x] `int_lin_ge`/`int_lin_gt`/`bool_lin_ge`; `fzn_count_eq`/`fzn_among_eq`
      (exact via per-variable `[x_i==v]` binary + a side-selector binary for the
      `x_i!=v` OR; fixed an AND-vs-OR encoding bug).
- [x] **Continuous linear float subset**: decimal-domain inference, scalar and
      array float output, `float_lin_eq/le/ge/lt/gt`, `float_eq/le/ge/lt/gt`,
      `bool_ge/gt`, `float_plus/minus/neg`, constant-operand multiplication and
      constant-denominator division. Strict continuous `float_lt`/`float_gt`
      predicates are parsed but reported as `UNKNOWN` at solve time: an LP
      cannot represent their open feasible sets without inventing an arbitrary
      epsilon, and we refuse to silently relax an open constraint to closed.
- [x] **Array extrema**: `array_int_maximum/minimum` use an exact selector
      encoding and tighten their result bounds. When the extremum is the sole
      correctly-directed objective, the epigraph/hypograph is exact at optimum
      without extra selector binaries.
- [x] **Extensional table**: `gecode_table_int`, `fzn_table_int`, and
      `table_int` use one binary per permitted row, exactly one row selected
      (`sum b_j = 1`), and big-M equality `x_i = T[j][i]` implications whose
      tight per-column big-M is taken over the actual table column values
      (`max(maxCol-lo, hi-minCol)`) rather than the domain span, so rows whose
      values fall outside a variable's domain are safely excluded. An empty
      table is reported UNSATISFIABLE. The compact exact encoding is bounded
      to 1,024 rows / 65,536 cells on untrusted input; larger tables return
      `UNKNOWN` rather than exhausting resources. Real Gecode-generated `.fzn`,
      literal-propagation regressions, and a Python brute-force enumerator
      (`tools/table_verify.py`, 1500+ random instances, 0 wrong answers) cover
      both satisfied, optimal, and unsatisfiable instances.
- [x] **Hamiltonian circuit**: `gecode_circuit(offset,x)`, `fzn_circuit(x)`,
      and `circuit(x)` use a binary successor matrix plus MTZ order rows. This
      rules out self arcs and disconnected subtours exactly (including Gecode's
      zero-based offset form); the exact O(n²) model is capped at 64 nodes.
- [x] `cumulative`/`fzn_cumulative`/`gecode_cumulative`: exact handler for
      fixed durations/usages/limit and bounded integer start times (binary
      active indicators `[s_i<=t] AND [s_i+d_i>t]` per time point + resource
      rows); variable durations/usages/limits return UNKNOWN, never a wrong
      answer. Verified vs brute force (`tools/cumulative_verify.py`, 0
      wrong).  **Note:** the double LP solver is numerically fragile on the
      big-M relaxations of larger schedules (see `AUDIT.md` finding A), so
      many combinatorial instances return `=====UNKNOWN=====`; the exact
      `fxsolve` solves them.  Follow-up: use the exact solver for MIP
      relaxations.
- [x] **Nonlinear integer divisor enumeration** (`int_times`/`int_pow` chains with unbounded vars): `csp_try_nonlinear()` enumerates divisors of the constant product (e.g. `x³·y² = 100000 → 2⁵·5⁵ → 36 divisors`) and DFS with `int_times` propagation finds `x=10,y=10` in <1 ms for both `var int` and `var 1..100` (previously `UNKNOWN`). Handles `x*x= C`, `x*y=C`, sign-aware.
- [x] **Hybrid CSP/MIP for weak relaxations** (N-Queens, Sudoku): `csp_try_alldiff()` — bit-mask domains ($|D|≤64$), MRV branching, forward checking for `all_different` + 2-var `int_lin_eq` + interval pruning — finds first feasible leaf before MIP. N-Queens 8: 358 nodes / 1 s → **0 MIP nodes / 1.9 ms**, Sudoku 9×9: timeout → **1 ms**. Enumeration (`-a`) bypasses CSP and uses MIP to preserve completeness; unsat with duplicate constants correctly detected.
- [x] **MIP branching improved**: most-fractional variable (distance to 0.5) instead of first fractional, plus tighter `open_shop_3x3` (971 ms → 190 ms).
- [ ] More handlers: nonlinear/reified float relations (remaining: `float_times` with var·var, `float_sin/cos` etc. stay `UNKNOWN`).
- [x] **MIP bridge**: when the model has integer vars, `fz_solve` dispatches to
      the MIP branch-and-bound so answers are integral (objectives match brute
      force, e.g. knapsack=10, prod3=57).
- [x] MIP CLI bridge: `-n` (node limit) is wired through `FZSolution.node_limit`
      into the MIP `node_limit`; `-t` (wall-clock limit) and Ctrl-C trigger a
      **cooperative abort** — `psolve_stop()` is polled in the LP simplex loop
      (every 256 iterations) *and* once per B&B node, so a long run inside a
      single relaxation can be interrupted, not just between nodes.  Status 4
      (`stopped`) is returned and printed as `=====UNKNOWN=====` with stats.
- [x] `solve satisfy` fast path: `stop_at_feasible` returns the first
      integer-feasible solution instead of proving optimality; an LP-rounding
      feasibility heuristic produces incumbents at near-lattice nodes.
- [x] CLI flags: `-n` (node limit), `-t` (time limit, `ITIMER_REAL` at
      millisecond precision — see Phase 4), `-s` (stats), `-v` (verbose),
      SIGINT/SIGALRM handlers; `fznsolve` prints objective
      always and `objectiveBound`/`nodes` in stats.
- [x] CLI: `-a` / `--all-solutions` for distinct visible finite-domain solutions
      and improving optimization incumbents; continuous satisfaction outputs
      return `UNKNOWN` because their solution set cannot be enumerated.
- [x] CLI/search: `-f` / `--free-search` now has a meaningful policy: it
      releases the parsed solve-item annotation before solving, so the CP lane
      uses its deterministic default heuristic rather than silently accepting a
      no-op.  Remaining annotation strategies stay a separate Phase 11.3 item.
- [x] **MiniZinc differential** (`tools/mzn_diff.py`): compiles real `.mzn`
      models with the MiniZinc compiler and compares fznsolve vs Gecode
      (objectives + feasibility). 33 differential instances in `tools/mzn_diff.py`.
- [x] **Comprehensive MiniZinc Global Constraint Suite** (`src/fzn.c`):
      natively linearizes `all_different`, `all_different_except_0`, `all_equal`,
      `increasing`, `decreasing`, `strictly_increasing`, `strictly_decreasing`,
      `lex_less`, `lex_lesseq`, `global_cardinality` (incl. `low_up` & `closed`),
      `bin_packing` (incl. `load` & `capa`), `disjunctive`, `diffn` (2D rectangle packing),
      `inverse`, `member`, `sliding_sum`, `nvalue`, `table`, `circuit`, `subcircuit`,
      and Pritsker 0-1 time-indexed `cumulative` with 1ms execution.
- [x] **Half-Reification Support** (`*_imp`): added `add_int_imp` for directional
      implications across all relational and linear expressions (`int_eq_imp`,
      `int_lin_le_imp`, `bool_eq_imp`, etc.).
- [x] **MiniZinc Driver CLI & Solver Config** (`tools/mzfnsh`, `share/minizinc/solvers/psolve.msc`):
      native MiniZinc integration (`minizinc --solver psolve model.mzn`) and unified
      `mzfnsh` driver CLI for compilation, benchmarking, and differential testing.
- [x] **Full 73-Instance MiniZinc Benchmark Suite** (`tools/mzn_bench.py`, `docs/MINIZINC_BENCHMARK.md`):
      covers Operations Research, Global Constraints, CSP Puzzles, Industrial Scheduling,
      Float Systems, Proofs of Infeasibility, and All-Solution Enumeration with 100% pass rate.
- [x] Fuzz the FlatZinc parser (ASan/UBSan), incl. new handlers + MIP path.
      Added a dedicated `tools/fuzz_fzn.py` (well-formed + malformed `.fzn`
      generators) and wired it into `test.sh`; several real leaks in the lexer
      (token text) and the expression parser (unary-minus/paren/array-element
      error paths) found and fixed.
- [ ] More MiniZinc-suite coverage; HiGHS round-trip.

### Known Phase 3 limitation (improved)
Pure LP-based B&B has weak relaxations on *combinatorial* feasibility models
that combine gapped `set` domains, `all_different`, and nonlinear (`!=`)
constraints (big-M encodings).  The double revised-simplex is also numerically
fragile on the resulting big-M bases (it could return `NUMERICAL_FAILURE` or a
false `INFEASIBLE` on a feasible relaxation).  Since the exact-rational MIP
cross-check (see below) that limitation is largely resolved for integral data:
every relaxation the double solver cannot certify is re-solved exactly, so
`cumulative_verify` now reports `UNKNOWN=0`.  Remaining gap: hard combinatorial
models can still need many B&B nodes (a weak relaxation, not a wrong answer),
and real-time CSPs are still better served by a propagation-based engine in the
consuming project.

### Fixed in Phase 3: Boolean folds in a mixed model
The Boolean SAT lane only takes models whose decision variables are all Boolean,
so a fold (`bool_and/or/xor`) in a model that also mentions an integer variable
falls to the CP lane.  That used to cost the MIP all-solutions catalog -- and for
parity it declined outright past 13 operands.  Taking it apart found the CP `-a`
completeness gate refusing every model that declares a `var bool` (bools are
bounded implicitly and the engine materialises their 0..1 domain anyway), a
missing parity encoding, and an encoder that only knew the deprecated
`array_bool_and` spelling (§11.32, §11.33).  All three are fixed: every spelling
of AND/OR/XOR now enumerates in the CP engine at one branch per model, e.g. mixed
`bool_or` at k = 12 went from 7.81 s to 0.23 s, mixed `array_bool_or`/`bool_and`
at k = 13 from truncation at 83 617 of 114 688 models to complete, and mixed
parity at k = 14 (122 880 models) in 1.29 s.  The same records also put
optimization models with a fold onto the CP branch-and-bound; that engine's
optimal sets are pinned against brute force by the same gate.

The remaining limit is the 200 000-node cap against the number of models: with a
free companion at k = 16 the parity run prints 161 898 blocks and stops with an
honest `=====UNKNOWN=====` (§11.30).  Raising it is a budget decision, not a fix.

### Fixed in Phase 3: the rest of the Boolean row vocabulary
The same diagnosis applied to the relations that are not folds: `bool_not`,
`bool2int`, `bool_clause_reif` and the six scalar Boolean relations were encoded by
the CP builder but not marked `motivating`, so a mixed model whose only structure
was one of those rows took the MIP catalog (7-42 s at k = 12, and truncation at
k = 13).  They are marked now -- mixed `bool_not` 7.81 s -> 0.22 s, `bool2int`
4.45 s -> 0.05 s, `bool_le(x, y)` 41.74 s -> 0.38 s, and a reified clause went from
no CP encoding at all to 0.22 s -- while the integer spellings deliberately stay
on the LP/MIP lane, where they belong (`int_le(x, y)` unchanged at 42 s, §11.34).

Writing the differential probe for that change turned up a reader bug of the
`UNKNOWN`-vs-wrong-answer kind: `bool_le(x, y, r)`, three arguments to a
two-argument predicate, was read as the reified relation by the SAT lane and as the
plain assertion by the CP and row lanes, which dropped `r` and printed extra models
under a `==========` marker.  A three-argument relation is now normalised to its
`_reif` name in the reader and every lane checks the arity exactly; a malformed
arity (1, 4, or two arguments to `_reif`) is refused with `UNKNOWN` and the
constraint named on stderr instead of being guessed at.

That bug was one instance of a pattern, not a branch that went wrong: every handler
tested a *minimum* argument count, so any argument it did not read was dropped
silently (`int_abs(xs[1], k, true)` answered with the models of `int_abs(xs[1], k)`,
under a `==========` marker).  The argument counts are no longer guessed from the
handlers: `tools/gen_fz_arity.py` reads `flatzinc_builtins.mzn` from
`MiniZinc/libminizinc` and writes `src/fz_arity.inc` (96 names, every declared arity
per name), and the reader declines a model whose constraint does not match, naming
the predicate and both counts (§11.35).  Only the builtin vocabulary is checked: the
`fzn_*` globals cannot be, because their meaning changed between solver generations
(`fzn_at_most1` is at-most-one over sets in the current library and over a Boolean
array plus a value in the generation this bridge implements), which the first version
of the table learned the hard way.  Builds of this file now have a generated
artefact: rerun the generator when the vocabulary grows, and
`tools/fzn_arity_verify.py` pins the behaviour.

An audit of the reader's remaining "no verdict" exits found two more declaration
shapes (§11.36).  An empty domain (`var 5..1: x`, also as an array, a parameter or a
float) aborted the read and exited 1 with no verdict line, though it is a perfectly
well-formed model with no solutions: it now answers `=====UNSATISFIABLE=====`.  An
optional variable (`var opt`, `opt int: p = 3`) either aborted the read or was
silently dropped -- the model answered as if the declaration were not there -- and
now declines with a reason, because a value-plus-absent-flag is not representable
here.  A file with declarations but no solve item is still read as `solve satisfy`;
that is a documented choice, not a dropped item.  The same audit found one more
silent drop in the declaration reader itself: `var 1..2..3: z` kept the domain
`1..2` and discarded the `..3`, because leftovers before the `;` fell into the
generic "unknown item" skip.  A declaration now has to end with `;`.

The next audit started from the enumerator's output rather than the reader, and found
a class of *wrong answers* rather than silent drops: both element encoders carried a
constant offset (1 for `array_*_element`, 0 for `_nonshifted`) instead of the array
argument's declared index set, so any declared array that is not shaped like the test
was shifted and lost models -- `_nonshifted` over `array [1..3]` fixed to `[2,3,1]`
answered `i=1 -> c=3` and dropped `i=3`, the plain form over `array [2..4]` answered
`(2,3),(3,1)` for the true `(2,2),(3,3),(4,1)`, and a pure-Boolean model hit the same
copy of the bug in the CP lane.  The offset is now `index_lo` of the array argument
(`fz_array_arg_lo`), in both lanes; a plain form over a non-1-based array declines by
name rather than answering a shifted model, since the plain builtins are specified for
1-based arrays and that is what the `_nonshifted` spellings exist for (§11.37).

The same audit of array arguments found a refusal rather than a shift:
`array1d(<index set>, [..])` -- the only spelling of an array literal with an explicit
index set -- was not understood by `parse_array`, so every array-argument predicate at
once (`int_lin_*`, `bool_clause`, `array_bool_and`, `all_different_int`,
`array_int_maximum`, the element family) declined a model Gecode reads.  The wrapper is
now stripped and its index set travels to the element encoders, so a `_nonshifted`
element over `array1d(2..4, [7,8,9])` subscripts with 2, while an enumerated index set
declines instead of guessing (§11.38).

The declaration side of the same audit found the worst kind of answer: a parameter
array sized by counting commas in its initialiser (`p = array1d(1..3, [7,8,9])` -- the
wrapper's own comma -- or a whole-array alias `q = p`, which has none) disagreed with the
parser, the fill was skipped, and the model was answered with `calloc`'s zeros: `c = 0;`
three times, or a confident `=====UNSATISFIABLE=====` once the values were constrained
away from zero. The text could also override the declaration, silently resizing
`array [1..4] of int: p = [7,8,9];` to three elements. The initialiser is now parsed and
authoritative: values and length come from it, a mismatch with a declared extent rejects
the file, a non-constant element rejects it, and an empty table still reads (§11.39).
The scalar branch had the same hole in three forms -- an initialiser that does not parse
(`int: p = [1,2];`), one that names a variable (`int: p = q;` kept only the constant
part), and a parameter declaration with no initialiser at all (the cell was never
allocated and every read invented 0) -- plus silent rounding of a fractional value into
an integer parameter. A parameter's value now has to be a constant the file actually
gives, integral when the kind is `int`, or the file is rejected as unreadable (§11.40).

### Honesty rules for the FlatZinc bridge (no fabricated verdicts)
- `var int/float` without declared bounds is clamped to a synthetic ±1e9 box.
  An `UNSATISFIABLE` verdict is only certified *inside* that box: when a
  synthetically-bounded variable is present, infeasibility is downgraded to
  `=====UNKNOWN=====` (bounded models keep exact UNSAT).  Optimization
  results whose objective touches a synthetic bound were already UNKNOWN.
- Set literals are never truncated: `set_in`/`among` parse dynamically with
  deduplication and an honest enumeration cap (UNKNOWN past it), clamp
  ranges of any width, and intersect singletons/ranges with the declared
  domain (empty intersection = UNSAT).
- `int_div`/`int_mod` implement the MiniZinc spec: the remainder takes the
  *dividend's* sign (truncation toward zero, `x = (x div y)*y + (x mod y)`),
  encoded exactly incl. negative dividends and divisors.

### Exact-solver MIP fallback
`src/mip.c` cross-checks a relaxation with the fixed-point exact-rational
simplex (`src/fx.c`) whenever the double revised-simplex returns
`SOLVE_NUMERICAL` or `INFEASIBLE`.  `fx_from_double` / `FX_INF_SENT` are
exported; `mip_build_fxlp()` builds the exact FxLP from the double MIP and
per-node bounds.  For integral data the exact verdict wins (immune to double
rounding); otherwise the honest double verdict is kept.  Deterministic
regression: `examples/fzn/cumulative_exact.fzn`.

### Phase 3 first-cut deliverable: `fznsolve <x.fzn>` solves the linear subset,
with tests in `examples/fzn/` and `test.sh` (incl. the MiniZinc differential).

### Fixed: QP returned infeasible / non-optimal points as solved
`qp.h` promises symmetric **PSD** Q, but every existing test built a strictly
positive-definite one, so the singular case was unexercised.  A KKT-certificate
sweep (`tools/qp_diff.py`) over singular PSD Q, `Q = 0`, `m = 0` and duplicated
rows found ~5% of instances answered wrongly.  Causes and fixes:

- **The ratio test could take a negative step.**  For a constraint that was
  already numerically violated, `-resid/ap` is negative and it was accepted as
  the blocking step, moving the iterate backwards along `p` -- uphill, and
  further outside the feasible region.  Negative ratios are now clamped to a
  zero-length blocking step (standard degenerate-step handling).
- **A singular KKT matrix was not detected.**  `lu_factor()` does not always
  fail on a singular system; it can return a tiny pivot and a wildly wrong
  solve, which was taken at face value.  The solve is now verified against the
  original matrix and, if the residual is not small, the Q block is
  regularized and the system refactorized.
- **Success was certified from stationarity alone.**  A point could be
  stationary and still violate a constraint (worst on duplicated/parallel rows,
  where only one of the pair is rank-independent enough to enter the working
  set).  Primal feasibility and complementary slackness are now required too,
  and `find_feasible()` verifies its Phase-I answer against the original rows
  instead of inferring feasibility from the slack sum.
- **The stationarity tolerance scaled with the objective value.**  On an
  unbounded QP the iterate ran to 1e26, the objective to 1e36, and the
  `1e-6*(1+|obj|)` tolerance with it, so a meaningless point passed as optimal.
  The tolerance now scales with the magnitude of the terms being cancelled, and
  a divergence guard stops the loop when the iterate runs away.
- **Unbounded QPs ground to the iteration limit.**  Added a recession-direction
  certificate (`Q d = 0`, `A d <= 0`, `g.d < 0`): honest `UNBOUNDED` instead of
  4,000 wasted iterations.  All three parts are judged one-sided -- the base
  point against the engine's own primal rule (so a ray is never built on an
  iterate that has drifted out of the feasible set), the curvature's *sign* over
  a double-double evaluation, the rows over each row's own cancellation scale
  (CURV_PS_PLAN 1.12) -- so a failed certificate degrades to the old iteration
  limit rather than risking a wrong answer.
- `solve_kkt()` now takes one scratch allocation per call instead of three
  (Phase 4 wants zero per-frame allocation; this at least moves the right way).
  A 2-variable indefinite case dropped from 12,917 allocations to 8,617, and a
  well-posed one from 26 to 23.

`tools/qp_diff.py` verifies with the KKT conditions themselves -- necessary and
sufficient for a convex QP, so no second optimizer has to converge -- plus an
exact LP recession test for boundedness and a HiGHS feasibility test for the
"no feasible start" status.  Old binary: 10-12 wrong per 200.  Now: 0 over
1,000 instances.

### Fixed: MIP reported suboptimal points as OPTIMAL
Two independent defects made branch-and-bound return a feasible-but-suboptimal
point labelled `OPTIMAL` on roughly 10% of randomly generated instances.

1. **Uninitialised `MIP` struct in the driver.**  `tools/mipsolve.c` filled in
   the fields it cared about and left the rest -- including
   `stop_at_feasible` -- as whatever was on the stack.  A garbage nonzero value
   made the search stop at the first integer-feasible point, and because
   nothing had set `limit_reached`, that point came back as status 0.
   `mip.h` now documents that the struct must be zeroed, the drivers do it, and
   `MIPResult` grew a `proven_optimal` flag that is 1 only when the tree was
   actually exhausted.  `mipsolve` prints `FEASIBLE` (not `OPTIMAL`) when the
   flag is clear, and the FlatZinc bridge refuses to print an objective for an
   optimisation model unless it is set.
2. **The rounding heuristic could emit a fractional "integer" value.**  It
   rounded the relaxation value and then clamped it into the node box with the
   raw bounds, so an integer variable with a fractional upper bound
   (`u = 1.875`) produced `x = 1.875`, which passed the row check and became
   the incumbent.  Clamping now snaps to the lattice (`ceil(l)`/`floor(u)`) and
   the heuristic fails outright if no lattice point remains; integer bounds are
   additionally rounded inward once at the root, and accepted incumbents are
   snapped with the objective recomputed from the returned point.

New test `tools/mip_diff.py` (wired into `test.sh`) generates small fully
bounded all-integer models -- half feasible by construction, a third with
fractional bounds -- and checks the *status*, the objective, and the returned
point (integral, in bounds, satisfies every row, matches the reported
objective) against exhaustive enumeration.  Old binary: 33-45 wrong per 400.
Now: 0 over 2,000+ instances.  It also replaces a dead
`if [ -f /tmp/mip_verify.py ]` guard in `test.sh` under which the MIP
verification had never actually run.

### Fixed: LP Phase I degeneracy
The revised-simplex Phase I previously mis-declared INFEASIBLE on degenerate
problems combining an equality constraint with a variable fixed to a value.
Root cause: only *basic* artificials were given the Phase I objective cost,
so the reduced costs were wrong and Phase I stalled with a basic artificial at
a positive value even though a feasible point existed.  **Fix:** give **all**
artificials (basic and non-basic) a Phase I cost of -1.  Validated with a new
differential test (`tools/lp_eq_diff.py`) on 1,800 random equality/fixed-
variable problems vs scipy (0 failures) and the FZ->MIP verifier now passes
100% (was ~20% failing).  This also fixed the equality-constrained MIP path.

### Fixed: LP relation-token ambiguity
The `.lp` relation token previously allowed a redundant two-char `<=`/`>=`
form that was ambiguous with a `<` or `>` immediately followed by `=` (e.g.
`<==` could be `<` `=` `=` or `<=` `=`).  Since `<` already means "<=" (slack)
and `>` means ">=" (surplus), the format now uses **single relation chars
only**, removing all ambiguity.  Examples and generators updated; parser fuzzed
(2,000 malformed inputs) clean under ASan/UBSan.

---

## Phase 4 — Hardening for interactive use
- [x] **`--time-limit` with signal/alarm handler and graceful stop + best
      incumbent, at millisecond precision.** Every CLI driver (`lpsolve`,
      `mipsolve`, `fznsolve`, and now `qpsolve`) arms its budget through the
      shared `tools/tlimit.h` helper, which uses `ITIMER_REAL` (microsecond
      resolution) instead of the old `alarm()` (whole-second granularity, which
      rounded *up*: `-t 1` granted a full second, `-t 1500` granted two).  The
      QP solver (the UI/layout workhorse) gained cooperative-stop support that
      it previously lacked: `active_set` and the Phase-I feasibility search now
      poll `psolve_stop()` and wind down to a new `QP_STOPPED` status, handing
      back the feasible best incumbent (and *no* incumbent, with `x == NULL`,
      if a stop lands during the Phase-I search) instead of running to a
      fabricated OPTIMAL or blocking the frame.  See `tools/qp_stop_test.c`
      and `tools/tlimit_test.c` for the regressions; a 50 ms budget is verified
      to fire sub-second.
- [ ] **Fixed-point end-to-end determinism** (bit-identical across platforms
      for UI/VG/physics; the PGS fixed kernel already guarantees this, extend
      to the rest of the pipeline: integration, collision, rendering).
- [x] **Re-entrant, thread-local preallocated arena for zero-malloc per-frame
      solves** (critical for 60 fps with no GC pauses).  `tools/arena_test.c`
      verifies the QP, LP and exact-`fx` solve paths make **zero** libc heap
      calls while an arena is active (`--wrap`-counted), give identical answers
      to a non-arena solve, and are re-entrant (nested `use`/`end` scopes) with
      sound ownership-checked `realloc`/`free`.  This deliberately supersedes
      the *unsound* global-arena design previously rejected in the remote-branch
      audit: the arena is thread-local (no cross-thread corruption, satisfies
      the "re-entrant, no-global-state" rule), is scoped and nestable, and
      `psolve_free`/`psolve_realloc` verify ownership before touching a block so
      a libc pointer is never misread as arena memory.  The PGS kernels were
      already zero-malloc (caller buffers + alloca); this extends the guarantee
      to the general LP/QP/MIP/exact solve paths.
- [ ] Public C API audit: every entry point documented, bounds-checked, and
      returning status codes (no `exit` in library code).

---

## Phase 5 — Scale & integration
- [x] Batch PGS APIs (`pgs_batch_solve` / `pgsf_batch_solve`) solve N
      independent contact systems with one call and aggregate stats.
- [ ] SIMD over independent batch/contact clusters (current traversal is
      sequential; target AVX-512 gather/scatter).
- [ ] Python binding (ctypes) + a tiny demo harness (visualize a 2D physics
      scene solved by psolve each frame).
- [ ] Microbenchmark suite with a CI budget guard (no silent regressions).

---

## Non-goals (keep the library small)
- No general nonlinear/IP/global-optimization engines beyond the linearized
  set above.
- No GUI, no asset pipeline, no threading framework (leave threading to the
  host app; provide re-entrant, no-global-state solvers).
- No `exit()`/`abort()` in library code paths reachable from host input.

---

## Definition of done for each phase
- Unit tests (analytic + randomized), fuzz (ASan/UBSan), differential vs a
  reference (GLPK/scipy/HiGHS/brute force) as appropriate.
- Microbenchmark showing the per-solve latency target for that kernel.
- Documented C API in `README.md` and `docs/DESIGN.md`.
