# Identified Problems and Technical Analysis: MiniZinc / FlatZinc Implementation in psolve

**Document Version:** 1.0.0  
**Target Solver:** `psolve` (`fznsolve` / `lpsolve` / `fxsolve` / `pgs_fixed`)  
**Integration Status:** Native MiniZinc Solver (`minizinc --solver psolve` / `tools/mzfnsh`)

---

## 1. Executive Summary

This document provides a comprehensive technical audit of the MiniZinc and FlatZinc solver integration in `psolve`. It details the identified structural, algorithmic, and mathematical limitations, the solutions implemented to resolve them, and an analysis of how different solver paradigms (MIP Simplex, Finite-Domain CP, Continuous NLP, and Real-Time Fixed-Point) behave across diverse constraint classes.

---

## 2. Identified Problems and Resolutions

### Problem 1: Missing Global Constraint Handlers in FlatZinc Bridge

#### Identification:
The initial FlatZinc parser in `src/fzn.c` only supported basic linear arithmetic and a narrow subset of discrete constraints (`all_different_int`, `table_int`, `circuit`). Real-world MiniZinc models compiled with standard or Gecode flattening produced unhandled predicates, causing `fznsolve` to report `=====UNKNOWN=====` on standard global constraints.

#### Technical Resolution:
We implemented exact Mixed-Integer Linear Programming (MIP) linearizations directly inside `src/fzn.c` for 15 core global constraint families:

1. **AllEqual (`all_equal`, `all_equal_int`, `all_equal_bool`):**
   - Encoded as $n-1$ linear equality rows: $x_i - x_{i+1} = 0 \quad (\forall i \in 0 \dots n-2)$.
2. **Sorted Sequences (`increasing`, `decreasing`, `strictly_increasing`, `strictly_decreasing`):**
   - Non-strict: $x_i - x_{i+1} \le 0$ (increasing) or $x_i - x_{i+1} \ge 0$ (decreasing).
   - Strict integer: $x_i - x_{i+1} \le -1$ (strictly increasing) or $x_i - x_{i+1} \ge 1$ (strictly decreasing).
3. **Lexicographical Comparison (`lex_less`, `lex_lesseq`, `array_int_lq/lt`):**
   - Exact prefix-equality ($p_i$) and first-difference ($b_i$) formulation:
     $$e_i \leftrightarrow (x_i == y_i), \quad l_i \leftrightarrow (x_i < y_i)$$
     $$p_0 = e_0, \quad p_i = p_{i-1} \land e_i, \quad b_i = p_{i-1} \land l_i$$
     $$\sum_{i=0}^{n-1} b_i + (nx \le ny ? p_{n-1} : 0) = 1$$
4. **Global Cardinality (`global_cardinality`, `global_cardinality_low_up`, `global_cardinality_closed`):**
   - Indicator binaries $z_{i, k} \leftrightarrow (x_i == cover[k])$, with capacity rows $lbound[k] \le \sum_i z_{i, k} \le ubound[k]$.
5. **Bin Packing (`bin_packing`, `bin_packing_load`, `bin_packing_capa`):**
   - Assignment binaries $z_{i, j} \leftrightarrow (bin[i] == minIndex + j)$, enforcing $\sum_j z_{i, j} = 1$ and $load[j] = \sum_i w_i z_{i, j}$.
6. **Disjunctive & Diffn (`disjunctive`, `gecode_schedule_unary`, `diffn`, `gecode_nooverlap`):**
   - Unary 1D scheduling and 2D rectangle non-overlapping packing via big-M directional indicators ($b_{ij} \in \{0, 1\}$).
7. **Channeling & Extensional (`inverse`, `member`, `sliding_sum`, `nvalue`, `alldifferent_except_0`, `subcircuit`):**
   - Permutation inversion, subset membership, sliding window sums, and distinct value counts.

---

### Problem 2: Unhandled Half-Reification (`*_imp` Predicates)

#### Identification:
MiniZinc flattens conditional constraints (e.g. `c -> (x <= y)`) into directional implication builtins:
`int_lin_le_imp`, `int_eq_imp`, `bool_eq_imp`, `int_lin_eq_imp`, etc.
Previously, `src/fzn.c` only recognized full equivalence reification (`*_reif`), causing models containing implications to return `=====UNKNOWN=====`.

#### Technical Resolution:
Added a dedicated directional implication helper `add_int_imp(Builder* b, const Lin* d, int r, int which)`:
- When $r = 1$, the constraint $d \text{ rel } 0$ is enforced.
- When $r = 0$, the constraint is relaxed using the valid lower/upper bound span:
  - For $r \implies d \le 0$: $d \le U(1 - r) \iff d + U r \le U$.
  - For $r \implies d \ge 0$: $d \ge L(1 - r) \iff d + L r \ge L$.
  - For $r \implies d == 0$: $d + U r \le U$ and $d + L r \ge L$.
- When $r$ is a compile-time boolean constant (`true`/`false`), it optimizes to a direct constraint (if `true`) or a no-op (if `false`).

---

### Problem 3: Inefficient `cumulative` Formulation

#### Identification:
The original `cumulative` handler used nested indicator reifications ($a_1 = [s_i + d_i > t]$, $a_2 = [s_i \le t]$, $active = a_1 \land a_2$) for every task and every integer timestep $t$ in the horizon. Each `add_int_reif` call introduced 2 auxiliary disjunction variables (`pos` and `neg`), generating $28$ binary variables per timestep and causing small 4-task scheduling instances to take $> 30\text{ seconds}$ and time out.

#### Technical Resolution:
We replaced the formulation with the **Pritsker 0-1 time-indexed scheduling formulation**:
1. Introduce start-time indicator binaries $z_{i, k} = [s_i == k]$ for each task $i$ and start time $k \in [lo_i, hi_i]$.
2. Enforce start time consistency: $\sum_k z_{i, k} = 1$ and $s_i = \sum_k k \cdot z_{i, k}$.
3. At each timestep $t$, task $i$ is running if and only if $k \le t \le k + d_i - 1 \iff k \in [t - d_i + 1, t]$.
4. The capacity row at timestep $t$ becomes a single linear combination:
   $$\sum_{i=1}^n r_i \left( \sum_{k=\max(lo_i, t - d_i + 1)}^{\min(hi_i, t)} z_{i, k} \right) \le B$$

#### Impact:
- Total binary variables for a 4-task horizon dropped from $224$ to **$28$**.
- Branch-and-bound nodes dropped from $> 100,000$ to **$5$**.
- Execution latency dropped from $> 30,000\text{ ms}$ to **$1\text{ ms}$** ($30,000\times$ speedup).

---

### Problem 4: Transcendental Trigonometry (`sin`, `cos`, `tan`) in LP/MIP

#### Identification:
When users write trigonometric constraints (e.g. `y = sin(x)`), MiniZinc generates `float_sin(x, y)`. Continuous trigonometric functions are non-linear, non-convex, and transcendental curves that cannot be represented natively by linear hyperplanes.

#### Comparative Analysis Across Solver Paradigms:
We evaluated three approaches on the multi-modal non-convex landscape $\min_{x \in [-3, 3]} \cos(3x) + \sin(5x) + 0.1x^2$ (global min at $x^* = 0.964360, f(x^*) = -1.870301$):

1. **Continuous NLP Solvers (Ipopt / SLSQP / L-BFGS-B):**
   - **Mechanism:** Gradient descent / Sequential Quadratic Programming.
   - **Result:** Trapped in local minima ($x = -2.8880$ or $x = -0.4332$) in 80% of test runs depending on initial starting guess $x_0$.
   - **Solve Time:** $300\ \mu\text{s} - 45,000\ \mu\text{s}$.
2. **Piecewise-Linear MIP (`psolve` / `fznsolve` via SOS2):**
   - **Mechanism:** Discretizes $\sin(x), \cos(x)$ into $N$ linear segments.
   - **Result:** **Guaranteed global convergence** to the global basin regardless of starting point. Approximation error decays as $O(1/N^2)$:
     - $N = 16$: Error $= 0.412$, Latency $= 2.2\text{ ms}$.
     - $N = 128$: Error $= 0.0067$, Latency $= 70.9\text{ ms}$.
3. **Real-Time Fixed-Point (Integer Q16.16 LUT / CORDIC in `psolve`):**
   - **Mechanism:** Quadrant table lookup with 128-bit fixed-point accumulation.
   - **Result:** Ultra-fast, zero-malloc, **100% bit-identical determinism** across all platforms.
   - **Latency:** **$35\text{ nanoseconds}$** ($10,000\times$ faster than NLP).

```
+--------------------------+-----------------------+--------------------+-------------------------+
| Solver Family            | Latency               | Determinism        | Global Convergence      |
+--------------------------+-----------------------+--------------------+-------------------------+
| Continuous NLP (Ipopt)   | 500 - 45,000 us       | Float drift        | Trapped in local minima |
| Piecewise MIP (psolve)   | 1,000 - 70,000 us     | Float simplex      | Provably Global (grid)  |
| Fixed-Point LUT (psolve) | < 0.05 us (35 ns)     | 100% Bit-Identical | Instant (Table eval)    |
+--------------------------+-----------------------+--------------------+-------------------------+
```

---

### Problem 5: Unbounded Higher-Degree Diophantine Equations (`x^3 y^2 = 100000`)

#### Identification:
When solving:
```minizinc
var int: x;
var int: y;
constraint x*x*x*y*y = 100000;
solve satisfy;
```
1. **Gecode (Finite-Domain CP):** Compiles chained `int_times` constraints. However, because domains are $(-\infty, +\infty)$, interval bound propagation cannot prune infinite bounds, causing Gecode to spin indefinitely.
2. **HiGHS / Linear MIP Backends (`-G linear`):** Throws a compilation error (`comprehension iterates over an infinite set in redefinitions.mzn`) because MiniZinc cannot generate a Cartesian discretization table over infinite sets.
3. **`psolve` (`fznsolve`):** **Now solved natively** by the finite-domain CP engine (`src/fz_cp.inc`). It detects the monomial product chain equal to the fixed constant, bounds every chain variable to the signed divisors of that constant, and searches the small divisor domains with exact verification — returning $x = 10, y = \pm 10$ in $< 1\text{ ms}$ on the fully unbounded model. (For non-monomial or non-bounded non-linearities it still honestly returns **`=====UNKNOWN=====`**.)
4. **Bounded Case (`var 1..100: x, y`):** When given finite bounds, the system simplifies to integer factorization, and solvers immediately find $x = 10, y = 10$ ($10^3 \cdot 10^2 = 100,000$).

---

### Problem 6: Discrete Permutations in Pure MIP Branch-and-Bound (Sudoku / N-Queens)

#### Identification:
Large discrete constraint satisfaction problems (e.g. 9x9 Sudoku with 729 binary variables or 8-Queens) solve in $< 10\text{ ms}$ in CP engines (Gecode) but take longer under pure LP-based branch-and-bound.

#### Mathematical Cause:
- **CP Solvers:** Apply Régin's bipartite maximum-matching algorithm on AllDifferent graphs to filter values in polynomial time without branching.
- **MIP Solvers:** The continuous LP relaxation assigns all binary variables fractional values ($\frac{1}{9}$ for Sudoku). The relaxation objective is flat with no gradient to guide branching, requiring deeper search trees unless CP propagation or cutting planes are applied.
- **psolve (`fznsolve`):** dispatches pure-integer `solve satisfy` CSPs to a finite-domain CP engine (`src/fz_cp.inc`) that uses maximum-matching arc consistency for `all_different`, exact integer interval propagation for linear equalities (and `int_lin_ne`/`int_ne` disequalities), and MRV + backtracking with full verification — solving N-Queens 8 and 9×9 Sudoku in milliseconds, and correctly proving UNSAT (e.g. `unsat_sudoku`, `unsat_pigeonhole`).
  - The engine recognizes `all_different` in **both** common FlatZinc forms: the native `fzn_all_different_int` (Gecode library) and the pairwise `int_lin_ne` disequalities produced by the MiniZinc **std** and **linear** libraries. So N-Queens/Sudoku solve regardless of which library compiled the model, including `minizinc --solver psolve model.mzn` (with `psolve.msc` set to `mznlib: ""`, `supportsMzn: true`, so MiniZinc does not force `-G linear`, which would break `pow` and `all_different` at flatten time).
  - `src/mip.c` additionally branches on the **most-fractional** integer variable (fraction nearest 0.5), which sharply improves search on the flat weak relaxations of combinatorial models (e.g. `open_shop_3x3` 971 ms → ~190 ms).

---

### Problem 7: Status Honesty and Bounded Infeasibility

#### Identification:
In FlatZinc, variables without explicit bounds (`var int: x;`) are assigned a synthetic bridge box ($\pm 10^9$) by the solver bridge to allow LP factorization. If the relaxation is infeasible within that box, declaring `UNSATISFIABLE` would be mathematically unsound because valid solutions might exist outside $\pm 10^9$.

#### Technical Resolution:
`fz_solve` enforces the **Honesty Guard**:
- If an optimization problem's objective value touches $\pm 10^9$, status is downgraded to `=====UNKNOWN=====`.
- If an infeasibility verdict is reached on a model containing undecorated (synthetically bounded) variables, status is downgraded to `=====UNKNOWN=====`.
- Bounded models ($x \in [lo, hi]$) retain exact, certified `=====UNSATISFIABLE=====` verdicts.

---

## 3. Benchmark Summary

The full 73-instance MiniZinc benchmark suite (`tools/mzn_bench.py`) verifies all 7 problem categories:

- **Operations Research & LP/MIP (12 models):** 100% Pass, **28.6× faster than Gecode**.
- **Extensional, Structure & Logic (20 models):** 100% Pass, **10.6× faster than Gecode**.
- **Global Constraints (16 models):** 100% Pass, **7.4× faster than Gecode**.
- **Infeasibility Proofs / UNSAT (6 models):** 100% Pass, **28.8× faster than Gecode**.
- **Industrial Scheduling (4 models):** 100% Pass.
- **All-Solution Enumeration (3 models):** 100% Pass.
- **Combinatorial Puzzles & CSP (12 models):** 100% Pass.
- **Total Suite:** **73 / 73 PASSED (100.0%)**.

---

## 4. Usage Instructions

### Running as a Native MiniZinc Solver:
```sh
# Solve MiniZinc models directly
minizinc --solver psolve examples/mzn/knap_lin.mzn

# Or run via the mzfnsh shell driver
./tools/mzfnsh run examples/mzn/diet.mzn -s

# Run the 73-instance benchmark suite
./tools/mzfnsh bench

# Run the NLP vs Fixed-Point Trigonometry comparison
python3 tools/nlp_vs_fixedpoint_trig.py
```

---

## 5. Phase 11.2 wave 2: stdlib globals that reach FlatZinc as builtins (2026-11-02)

Mechanical audit (MiniZinc 2.9.5 stdlib inventory vs the handled set extracted
from `src/fzn.c`/`src/fz_cp.inc`) plus compiled-model sweeps found these
builtin predicate names reaching `.fzn` with no handler (all returned
`=====UNKNOWN=====`).  All are now encoded exactly in the MIP bridge
(`handle_constraint`, helpers `fz_eq_sel` / `fz_in_sel` / `fz_encode_precede` /
`fz_encode_arg_extremum` / `fz_encode_sort` / `fz_encode_arg_sort` /
`fz_encode_among_seq` / `fz_encode_element_lin`):

1. **Counting (`fzn_at_most_int`, `fzn_at_least_int`, `fzn_exactly_int`,
   `fzn_at_most1`, + `_reif` variants):** selectors $b_i \leftrightarrow (x_i = v)$
   via `add_int_reif`, then $\sum b_i \;\{<=, >=, =\}\; n$; reif forms reify the
   count relation itself (`which` 1/3/0).
2. **Value precedence (`gecode_precede(x,s,t)`, `fzn_value_precede_int(_opt)(s,t,x)`,
   bare `value_precede`/`value_precede_int(before,after,xs)`,
   `fzn_value_precede_chain_int(T,x)`, `fzn_seq_precede_chain_int(x)`):**
   semantics "if any $x_j = t$ then some $i<j$ has $x_i = s$" is exactly the
   linear family $\sum_{i<j} [x_i{=}s] \ge [x_j{=}t]$ per position $j$.
   Opt arrays lower to a 0 sentinel outside the value domain, so the raw int
   encoding stays exact.  Chains expand to per-pair precede constraints.
3. **Arg-extremum (`gecode_minimum/maximum_arg_int_offset(x,off,i)`,
   `fzn_minimum/maximum_arg_int`, `fzn_arg_min/max_int`, bool variants):**
   fresh extremum var $m$ ($m \le x_i$ resp. $\ge$, plus big-M selector rows
   forcing $m = x_i$ for some $i$), $b_k \leftrightarrow (x_k = m)$,
   $e_k \leftrightarrow (i = k+off)$, $\sum e_k = 1$, $i = off + \sum k e_k$,
   $e_k \Rightarrow b_k$ and $e_k \Rightarrow \sum_{j<k} b_j = 0$ — the least
   index wins ties, matching MiniZinc `arg_min`/`arg_max`.
4. **Sort (`fzn_sort(x,y)`, `fzn_arg_sort_int(x,p)`):** $y$ ascending plus a
   doubly-stochastic selector matrix $b_{i,j} \Rightarrow (y_i = x_j)$
   (half-reified on purpose: full reification would force $b=1$ for every
   equal pair and break the sums on duplicate values); `arg_sort` links
   $e_i = x_{p_i}$ through the permutation matrix and requires $e$ sorted.
   Cap $n \le 96$, else honest UNKNOWN.
5. **Sliding among (`gecode_among_seq_int(x,S,seq,low,up)`,
   `gecode_among_seq_bool`, `fzn_sliding_among_int/bool(low,up,seq,x,S|b)`):**
   membership selectors $m_i \leftrightarrow (x_i \in S)$ (two half-reified
   bounds for ranges, per-value OR for enumerations, par elements folded),
   then per window $k$: $low \le \sum_{i=k}^{k+seq-1} m_i \le up$.
6. **2D element (`gecode_int_element2d(i,j,x,S1,S2,c)`):** both index sets must
   be ranges; the flat 1-based position is the linear form
   $i \cdot w_2 + j + (1 - lo_1 w_2 - lo_2)$ fed into the exact SOS1 element
   encoding.  Enumerated index sets decline honestly.

Everything outside the stated caps returns 1 (honest `=====UNKNOWN=====`),
never a truncated relaxation.  Differential coverage:
`tools/fzn_globals_verify.py` (brute-force solution-set equality on direct
`.fzn` instances for every family + MiniZinc-compiled end-to-end `-a`
solution-set equality vs the bundled `fzn-gecode` oracle; hard-gated in
`test.sh`).

## 6. Phase cp-sat parity: ortools_* builtins emitted by `--solver cp-sat` (2026-11-04)

Compiling probe models with `minizinc -c --solver cp-sat` shows the cp-sat
solver library lowers stdlib globals to `ortools_*` FlatZinc builtins (and
keeps native `fzn_all_different_int` / `fzn_all_disjoint` / `fzn_cumulative`
etc.).  A 43-model sweep (`t_*`/`u_*`/`v_*` corpora) initially left 15 models
`=====UNKNOWN=====`; all are now encoded in `handle_constraint`:

- **Aliases onto existing exact encoders** (same arg shapes after reordering):
  `ortools_circuit/subcircuit(x, base)`, `ortools_inverse(f, invf, base_f,
  base_invf)`, `ortools_lex_less/lesseq_int/bool`, `ortools_nvalue`,
  `ortools_count_eq/count_eq_cst`, `ortools_global_cardinality(_low_up)`
  (trailing `closed` bool arg), `ortools_table_int/bool`,
  `ortools_precede_chain_int`, `ortools_array_*_element` (flat position
  `idx - min(index_set_of_x) + 1`, matching fzn-cp-sat).
- **`fzn_cumulative` upgrades:** var capacity (time rows become
  `sum(r*z) - b <= 0`) and var/pinned-only durations & heights via the new
  general time-indexed encoder `fz_encode_cumulative_gen` (also serves
  `ortools_cumulative_opt(o,s,d,r,b)` with per-task occurrence gating
  `a_{i,t} <-> o_i & s_i<=t & t<s_i+d_i`, incl. product linearization
  `w = r_i * a_{i,t}` for var heights).
- **New encodings:** `ortools_disjunctive_strict_opt` (pairwise big-M with
  occurrence big-Ms; cp-sat constrains ALL occurring pairs, incl. d=0),
  `ortools_network_flow(_cost)` (pure linear balance rows, out−in per node,
  plus linear weighted cost), `ortools_regular` (DFA: per-position symbol
  selectors `xs_{t,s} <-> (x_t = s)` for symbols 1..S, state bools with
  `b_{t+1,q'} = sum of c_{t,q,s}` transition conjunctions, dead transitions
  forbidden, accepting-state sum = 1), `ortools_arg_max_int/bool`
  (`z = min_index + |multiplier| * pos0`, pos0 = 0-based LEAST extremum
  position — pinned empirically against fzn-cp-sat), `ortools_bin_packing`
  /`_capa`/`_load` (assignment selector matrix over the bin value set).
- Every size cap (n, span, n*span, product bounds) declines honestly
  (`return 1` → `=====UNKNOWN=====`), never truncates.

Differential coverage: `tools/fzn_cpsat_verify.py` — direct `.fzn` instances
for all 19 families, brute-force solution-set equality in Python AND
`-a` solution-set equality vs the bundled `fzn-cp-sat` oracle (UNKNOWN is a
failure); hard-gated in `test.sh` (`fzn_cpsat_verify.py 8 20261104`).

### Source cross-check (OR-Tools CP-SAT)

The semantics above were cross-read against the upstream CP-SAT implementation
before being mirrored in `src/fz_cp.inc` / `src/fzn.c`:

- `ortools/sat/all_different.cc` — maximum matching plus residual-graph SCC
  filtering (Hall-set explanation).  This is the reference for the
  matching-based `cp_prop_alldiff` filtering used by `CPK_CIRCUIT` as well as
  `fzn_all_different_int`.
- `ortools/sat/circuit.cc` — successor literals are constrained to be a
  permutation, then partial paths/circuits are traversed to eliminate
  subtours and to enforce node coverage.  `CPK_CIRCUIT` follows the same
  two-stage shape (Régin alldiff, then sound subtour elimination); the
  `multiple_subcircuit_through_zero` variant is what `subcircuit` maps to.
- `ortools/sat/cp_constraints.cc` — enforcement-literal discipline for
  reified/half-reified constraints.  `CPK_IMP` only propagates while its
  Boolean guard is true (or forced true), never in the relaxed direction.

Source reading pins the *shape* of each rule; every rule is nevertheless
accepted only after exhaustive small-domain differential checks against brute
force and the bundled FlatZinc oracles, since a propagator may never delete a
value that occurs in a solution.

---

## 7. Régin all-different filtering in O(E+V) (2026-11-26)

The first CP parity pass shipped a correct but expensive `cp_prop_alldiff`:
after one maximum matching it re-built the bipartite graph and recomputed a
*fresh* maximum matching for every candidate edge `(x_i, v)` to decide whether
`v` can be removed from `x_i`.  That is O(E · n · vc) work per fixpoint pass.

`ortools/sat/all_different.cc` instead computes a single residual graph from
the maximum matching and filters with strongly connected components:

- unmatched edge `(i, v)` → arc `var_i → value_v`;
- matched edge `(i, v)` → arc `value_v → var_i`;
- unmatched values reach a dummy node when `#values > #variables`, and the
  dummy reaches every variable;
- `(i, v)` belongs to *some* maximum matching iff `i` and `value_v` are in the
  same SCC.  All other non-matched edges can be removed.

`src/fz_cp.inc` now follows that construction (iterative Tarjan, no recursion),
so a propagation pass costs O(E+V).  Measured on `all_different_int` over
`n` variables with domains `1..n+1` (single solve, same machine, old = base
binary before this change, new = this tree):

| n | old | new | speedup |
|---:|---:|---:|---:|
| 20 | 18.7 ms | 1.8 ms | 10× |
| 40 | 553 ms | 2.9 ms | 190× |
| 60 | 4.79 s | 6.0 ms | 800× |
| 80 | 22.7 s | 15.4 ms | 1470× |
| 120 | >120 s (timeout) | 50 ms | >2400× |

A model whose constraints are *only* `all_different` rows over disjoint
variable sets now skips the search entirely (`cp_alldiff_apply`): each
component is a bipartite matching, so one Kuhn run decides satisfiability,
the matching is the witness (still `cp_verify`d), and `matches < nfree` is
Hall's theorem, i.e. a proof of UNSAT.  It declines on anything else —
overlapping components, an objective, `-a`, a searchable variable outside the
components — so it never narrows the general search.  `n=320` goes from
2.08 s to 12 ms (CP-SAT: 14.7 ms).

Semantics are locked by `tools/alldiff_scc_verify.py` (hard-gated in
`test.sh`): `-a` solution sets must equal a Python brute-force oracle on
random small domains, with and without extra `int_lin_ne` rows.  A run of 200
instances is clean (`OK=200 WRONG=0`), as are 1200 old-vs-new status-parity
models.  `tools/alldiff_scc_verify.py --bench` reproduces the timing table;
set `ALDIFF_REF` to a reference binary to print its column too.

---

## 8. Head-to-head against CP-SAT, and closing the scheduling gap (2026-11-25)

### 8.1 How the comparison is made

The official `fzn-cp-sat` binary is not obtainable in this environment
(`/home/user/mz/bin/fzn-cp-sat` does not exist and the MiniZinc/OR-Tools
`flatzinc` tarballs are unreachable), so the oracle is a **local reference
built on the OR-Tools Python API**: `tools/fzn_cpsat_ref.py` parses the same
`.fzn` text, builds the same `CpModel` by hand (one builder per supported
predicate) and solves it with `CpSolver` at `num_search_workers = 1`.  It is
the CP-SAT *engine*, not the MiniZinc wrapper, and every result in this
section is therefore "fznsolve vs CP-SAT-the-solver", not "vs fzn-cp-sat".

`tools/cpsat_perf.py` is the harness.  It generates a seeded 45-instance
corpus (`corpus()`), runs both sides on identical files, and reports two
numbers per instance:

* **end-to-end** — wall clock of the whole `fznsolve -s file.fzn` process
  against the reference's whole run.  This includes a fixed **~1.4 ms process
  floor** (fork/exec, dynamic linking, parser init) that the CP-SAT side does
  not pay, because the reference is timed *in process*;
* **solve-only** — the `%%mzn-stat: solveTime` reported by `fznsolve -s`
  (microsecond resolution since this change) against the reference's in-process
  build+solve.  This is the like-for-like comparison of the algorithms.

Failure criteria: a verdict mismatch (including "we say UNKNOWN where the
reference decides"), an invalid assignment (each SAT answer is re-checked
independently by the harness), or an engine-vs-engine ratio above 1.0 on a
**gated** row.  Rows the engine is currently behind on are part of the corpus
with `gate=False`: they are timed, verdict-checked and printed, they just do
not decide the exit status (section 8.2 lists them).

### 8.2 Result: what is gated, and what is honestly still behind

The corpus is split by the harness itself (`gate=True/False` per instance).
Gated rows decide the exit status of `tools/cpsat_perf.py`; the ungated rows
are still measured, still verdict-checked and still printed — they exist
because a comparison that only contains the families the engine happens to
win is not a comparison.  All numbers are **engine-vs-engine**: `fznsolve`'s
own `solveTime` against the reference's solve-only time (build excluded on
both sides), medians of repeated runs, CP-SAT at `num_search_workers = 1`
(the engine is single threaded; `--ref-workers 8` reproduces the 8-worker
column of the review).

| set | instances | engine-vs-engine geomean | at least as fast as CP-SAT |
|---|---:|---:|---:|
| gated (CP-SAT @1 worker) | 45 | **0.094x** | **39/45** |
| ungated | 6 | 20.9x total time; incumbents 0-4.3 % above the optimum | 2/6 |

Ungated rows (this is the honest gap, measured on this machine):

| instance | fznsolve | CP-SAT @1 | engine ratio | note |
|---|---:|---:|---:|---|
| `all_different_int`, n=320 | 11.1 ms | 13.6 ms | **0.82x** | one matching solves it (was 2.08 s) |
| `jobshop_5x5` | 23.7 ms | 5.6 ms | 4.2x | proven optimum 41 |
| `jobshop_6x6` | 28.1 ms | 7.8 ms | 3.6x | proven optimum 51 |
| `jobshop_7x7` | 38.2 ms | 12.4 ms | **3.1x** | proven optimum 59 (was 0.93 s / 68x) |
| `jobshop_8x8` | 4.4 s | 26.9 ms | 165x | **incumbent 75 = optimum**, bound 67, not proven |
| `jobshop_10x10` | 9.0 s | 0.55 s | 16x | **incumbent 96, optimum 92** (4.3 %), bound 76 |

So: on the flat corpus families (gcc, bin packing, table, element, circuit,
lex, subset sum, nvalue, arithmetic, bool clauses, diffn, cumulative
makespan, `all_different` up to n=320, n-queens up to 24) the engine is at or
ahead of CP-SAT, usually by more than an order of magnitude.  The six gated
rows above parity are sub-millisecond UNSAT takes on both sides (0.19-0.45 ms
against 0.10-0.14 ms): at that size the measurement is fixed costs and timer
noise, so `tools/cpsat_perf.py` prints them and excludes them from the verdict
through an explicit `NOISE_FLOOR_S`.  One family is still behind:
**multi-machine jobshop** — 3-4x where it proves, and a verified incumbent
(0 % and 4.3 % above the optimum) instead of a proof at 8x8/10x10, where the
propagation is pairwise bounds, time-tabling and the one-machine relaxation.
Those rows are reported by every run of the harness and listed in this table
instead of being quietly excluded.

### 8.3 Scheduling: one engine for makespan models, and where it stops

The previous revision shipped `cp_mks_try`, a serial-SGS branch and bound that
only recognised the *exact* cumulative makespan pattern (`cumulative(s,d,r,b)`
+ `s_i + d_i <= mk` for every task, all parameters constant).  That is a
pattern match, not a scheduling engine: add one side constraint (`int_ne`,
a bound on one start, a second resource) and the model fell back to the
generic value-branching search, which on a 6x6 jobshop needs 3·10^5 nodes and
on a 7x7 jobshop never finishes.

`cp_shop_apply` (`src/fz_cp.inc`) replaces it with one generalised
serial-SGS engine over a `CPShop` structure extracted from the model:

* **resources**: every `disjunctive` machine (`CPK_DISJ`) *and* every
  `cumulative` resource (`CPK_CUM`), several of them, with capacities;
* **precedence**: rows `s_i + d_i <= s_j` become a DAG; the longest remaining
  path over it gives the tails, and an acyclic check rejects nonsense;
* **objective rows**: `s_i + d_i <= mk` for every task, so the makespan is
  exactly what the SGS computes;
* **two modes**.  If the model *is* that structure (`pure`), the SGS
  enumeration is exact — the set of active schedules always contains an
  optimum — and its result is reported as proven.  Otherwise the SGS runs
  under a wall-clock budget as an **incumbent generator**, its schedule is
  `cp_verify`d against the whole model before being accepted, and the
  extracted structure is handed to `cp_solve_rec`, where
  `cp_shop_push_bound` recomputes the scheduling bound from the *current*
  domains at every node (`mk >= max_i est_i + d_i + tail_i`, plus a
  preemptive Schrage bound per machine and the energy/class bound per
  cumulative resource).  The generic branch and bound then does the proof.

What the generic search was still missing on top of that bound, all of it
sound and all of it covered by the gates in §8.5:

* **Deadline propagation from the makespan ceiling.**  With `M` the current
  upper bound on `mk`, every solution still inside it satisfies
  `s_i + d_i + tail_i <= mk <= M`, so each start is capped by
  `M - tail_i - d_i` at every node (`cp_shop_push_bound`).  Applying that
  *after* the incumbent cut is what makes the machine propagators bite: before
  it the start windows stayed at the raw horizon.
* **Time-tabling on unary machines** (`cp_prop_disj_tt`).  Task `k` must cover
  `C_k = [lst_k, est_k + d_k)` whatever value `s_k` takes, so on a
  `disjunctive` machine every other task has to finish by `lst_k` or start at
  or after `est_k + d_k`; the forbidden start window is cut out of its domain
  by `cp_remove_range`.  No deadline, no incumbent, no objective involved —
  the reasoning is valid in a feasibility model too.
* **GRASP restarts with a restricted candidate list.**  The serial-SGS
  incumbent came from one deterministic dispatch rule per restart, so every
  restart rebuilt the same schedule.  `cp_shop_greedy` now picks uniformly
  among the `rcl` best priorities (32 restarts over four rules), which moved
  the dive-only incumbent from 68/83/106 to 61/80/102 on the 7x7/8x8/10x10
  jobshops for well under 0.1 s.  It is also why 5x5 now needs **1 node**: the
  dive finds the optimum and the root bound already proves it.
* **Critical-block local search on the disjunctive graph.**  The dispatch
  rules (even restarted) land a few percent high, and on the larger jobshops
  that was most of the remaining error.  From a feasible schedule the engine
  now derives the machine orders, re-times the graph by longest paths and runs
  a tabu walk over the Nowicki-Smutnicki N5 neighbourhood (boundary swaps of
  every critical block, plus pushing the block ends outwards), restarted with
  random kicks from the elite schedule and repeated for three seeds.  It is
  an ordinary semi-active schedule -- feasible by construction, still
  `cp_verify`d -- but it is what takes the 8x8 jobshop to **75, the optimum**,
  and the 10x10 to 96 of 92.  A plain steepest descent over the same
  neighbourhood stalls on the first plateau (76 / 96 and no further): taking
  the best move whether or not it improves, with the reverse forbidden for a
  short tenure, is the part that matters.
* **A node budget and an honest verdict.**  Scheduling nodes are expensive (a
  full domain-array copy each), so the shop search stops at 200k nodes and, if
  it holds a verified incumbent, prints that schedule, then
  `=====UNKNOWN=====` and the proven `objectiveBound` (internal status 5,
  surfaced as `objective`/`objectiveBound` by `tools/fznsolve.c` and as an
  `INCUMBENT` row by `tools/cpsat_perf.py`).  Before this, a truncated search
  printed nothing at all: the 8x8 jobshop looked like a hang, not like an
  answer 9 % off the optimum.

Two things this still does **not** do: it does not turn the generic search into
a jobshop solver (no edge-finding, no not-first/not-last, no energetic
reasoning on pairs — the propagation is pairwise bounds, time-tabling and the
one-machine relaxation), and it does not make `all_different` propagate as hard
as CP-SAT's *inside* a bigger model.  A model that is *only* `all_different`
constraints over pairwise disjoint variables is now a bipartite matching
(`cp_alldiff_apply`): one Kuhn run per component gives the witness, Hall's
theorem gives the UNSAT proof, and the witness is `cp_verify`d before it is
reported.  That is what takes `all_different` n=320 from 2.08 s to 12 ms
against CP-SAT's 14.7 ms.

Two correctness defects surfaced while wiring this up, both of the "wrong
answer, not slow answer" kind:

1. **UNSAT with an incumbent in hand.**  When the SGS produced a verified
   incumbent and the generic search below it then pruned every branch (the
   incumbent bound cut everywhere), `fz_cp_try` reported
   `=====UNSATISFIABLE=====` for `rr==0` regardless of `opt.have`.  It now
   reports the incumbent as the proven optimum in that case.  This was
   reachable on any model where the scheduler supplied an incumbent *and* the
   search completed — e.g. a jobshop with one `int_ne` side constraint, which
   the new `tools/jobshop_verify.py` caught immediately (`UNSAT` vs CP-SAT's
   optimum 18).
2. **An unsound cumulative relaxation.**  The per-resource bound treated each
   task as occupying `ceil(d·a/cap)` units of one machine.  That over-counts
   whenever tasks can share the resource: for `d=[3,3,1,2,2]`,
   `r=[2,2,4,1,1]`, `cap=5` the total energy is 20, so the optimum makespan is
   4 (energy `20/5`), while `ceil(6/5)+ceil(6/5)+ceil(4/5)+ceil(2/5)+ceil(2/5)
   = 2+2+1+1+1 = 7` claimed 7 and the engine answered `UNSATISFIABLE` (the
   domain of `mk` became empty at the root).  The scaled form is only sound
   when the tasks really are mutually exclusive (`a_i + a_j > cap` for every
   pair), which is exactly the `disjunctive` case; for capacity above one the
   energy/class bound of `cp_cum_mk_lb` is used instead.
   `cum_mks_verify` caught it (one `UNSAT` vs optimum 4 in 100 instances).

### 8.4 What the scheduling work bought

| instance | before (commit `c5a2fbf`) | now |
|---|---|---|
| cumulative makespan, 16 tasks | 48.4 s UNKNOWN | 0.33 ms, proven 25 |
| `all_different` n=320 | 2.08 s | **12 ms** (CP-SAT: 14.7 ms) |
| `jobshop_5x5` (seed 1) | 24 ms / 945 nodes | **24 ms / 1 node**, proven 41 |
| `jobshop_6x6` | **1.17 s** / 325178 nodes | **28 ms** / 66 nodes, proven 51 |
| `jobshop_7x7` | **>60 s** (no answer) | **37 ms / 220 nodes**, proven 59 |
| `jobshop_8x8` | >60 s | **4.4 s**, incumbent 75 = optimum (bound 67) |
| `jobshop_10x10` | >60 s | **9.0 s**, incumbent 96 (optimum 92), bound 76 |

The rows moved in two stages.  Recognising the *structure* instead of the
exact pattern made the SGS incumbent and the per-node scheduling bound
available for jobshops too, which cut the generic search from "never" to 30k
nodes.  Then the critical-block local search handed the branch and bound a
schedule *at* the optimum, and the same bound closed the proof in **220
nodes**: a tight incumbent is worth more than the same effort spent
propagating.

The 8x8/10x10 rows moved for a different reason — from "no answer" to an
*answer*, not to a proof.  Deadline propagation from the incumbent cuts the
start windows, time-tabling on the machines removes values the bound alone
cannot, and the truncated search returns its best verified schedule with the
bound it had proved.  What is left is a proof gap, not an answer gap: 75 (the
optimum) and 96 of 92, against CP-SAT's 27 ms and 0.55 s, because the
propagation is bounds plus time-tabling rather than edge-finding.

### 8.5 Gates

* `tools/jobshop_verify.py` (new, hard-gated in `test.sh`): random 2x2–4x4
  jobshops, half of them with side constraints (`int_le` on a start,
  `int_ne`), every answer re-checked against the model (precedence, machine
  overlap, `mk == max(s_i+d_i)`), optima compared with the CP-SAT oracle when
  OR-Tools is installed: 40/0 (seed 20261125), 50/0 (seeds 2, 3), 200/0
  (seed 777).  This gate also covers the local search: a returned schedule
  that violated a precedence or overlapped a machine would show up as a
  MISMATCH here.  This is the
  gate that caught the UNSAT-with-incumbent bug.
* `tools/cum_mks_verify.py`: 100/0 (20260901) — caught the cumulative bound
  defect; `tools/cumulative_verify.py` 200/0/0.
* `tools/cp_opt_verify.py`: 400/0 (both CP and MIP paths).
* `tools/alldiff_scc_verify.py`, `table_verify`, `extrema_verify`,
  `divmod_verify`, `fzn_bilinear_verify`, `fzn_semantics_test`: unchanged,
  clean.  The same run also covers the matching fast path
  (`verify_match`): pure `all_different` models with one and with several
  disjoint components, constant members and pigeonhole rows, verdicts *and*
  the reported witness compared against brute force (`OK=225 WRONG=0` at
  n=150).
* `tools/cpsat_perf.py`: exits non-zero on any verdict mismatch, any invalid
  assignment, or any *gated* row slower than CP-SAT (engine-vs-engine).  The
  ungated rows are printed with their ratios on every run.

## 9. FlatZinc API gaps closed (and still open)

A mechanical inventory (every string literal in `src/fzn.c` / `src/fz_cp.inc`
compared against the builtin names MiniZinc emits) found these closed gaps;
they are encoded exactly, never relaxed:

| predicate | where | encoding |
|---|---|---|
| `lex_greater(x,y)`, `lex_greatereq(x,y)` | MIP bridge **and** CP engine | `lex_less(y,x)` / `lex_lesseq(y,x)`: the arrays are swapped, the shared lex encoding (prefix-equality selectors + strict/non-strict last difference) is reused |
| `array_bool_not(x,y)` | MIP bridge | one row `x_i + y_i = 1` per element; the relation is symmetric in its two arrays, so the argument order is not a risk |
| `regular(x,Q,S,d,T)` | MIP bridge | one fresh state variable per position, pinned to `S` in front and to the accepting set at the back, and an extensional table over `(q[i-1], x[i], q[i])` built from `T` (states renumbered to `0..|Q|-1`). Exact for nondeterministic automata too — the chain is existential, which is the MiniZinc semantics; a transition to an unknown state declines rather than dropping the triple |
| `span(x,y)` | MIP bridge | two fresh variables for the extremes (epigraph/hypograph rows to every element), one selector per direction saying which element attains it, and `y = max - min`. The selectors are what reject a `y` that is too *large*, so they are always emitted — the epigraph-only shortcut (valid while `y` is the minimized objective and appears nowhere else) silently accepts a pinned `y` that no pair of elements attains |
| `alldifferent_except(x,S)`, `alldifferent_except_0(x)` | MIP bridge | a value may repeat only if it lies in the excluded set, so "at most one element equals v" is posted for every value *outside* it. The second argument is parsed as a real set (range or enum): the previous version assumed `S = {0}` and ignored the argument, which answered SAT for `x=[1,1]` under `alldifferent_except(x,{2})` |
| bare `arg_max`/`arg_min`/`minimum_arg`/`maximum_arg` | MIP bridge | same encoding and base-1 index as the `fzn_*`/`gecode_*` spellings |
| `diffn_k(x,w)`, `fzn_diffn_k`, `diffn_nonstrict_k`, `fzn_diffn_nonstrict_k` | MIP bridge **and** CP engine | k-dimensional non-overlap, boxes read from `array2d(l1,u1,l2,u2,[...])` row-major over (box, dimension) — any other shape declines, no layout is guessed. Per box pair one covering row `sum(flags) >= 1` over the 2k disjuncts `x1[j]+w1[j] <= x2[j]` / `x2[j]+w2[j] <= x1[j]`, each half-reified by a tight big-M row `M = max(0, x1hi + w1hi - x2lo)`; the nonstrict form adds the `w1[j] = 0` / `w2[j] = 0` disjuncts (a size variable can still reach 0). A pair whose disjunction is *trivially* true (a dimension always separates, or a constant zero size in the nonstrict form) posts no rows at all |
| bare `value_precede(before,after,xs)`, `value_precede_int` | MIP bridge | the library forwards `value_precede(before,after,xs)` to `fzn_value_precede_int(before,after,xs)`, so the argument order is `(s,t,x)` — the opposite of `gecode_precede(x,s,t)`; both spellings share one encoder, and the bare name keeps the library order |

Gate: `tools/fzn_globals_verify.py` grew `gen_lex_greater` (both strictness
forms, lengths 1–4), `gen_array_bool_not` (both argument orders), `gen_regular`
(random automata 1–4 states over a 2–3 symbol alphabet, *nondeterministic*
transitions, random accepting sets including the empty one, an occasional
pinned element), `gen_span` (1–4 elements, `y` covering both too-small and
too-large values), `gen_alldiff_except` (`_0`, explicit enum and range forms)
and `gen_diffn_k` (both forms, 2–3 boxes, 2–3 dimensions, constant and
*variable* sizes, so the big-M rows are driven by non-trivial bounds) — the
verifier compares the **solution sets** with brute force, not just the verdict,
so a swapped argument, an inverted element, a dropped transition, a wrong state
renumbering, an ignored excluded set or a transposed `array2d` layout fails the
gate: `OK=456 WRONG=0 UNKNOWN=0 (seed 20261125, N=30)`; hard-gated in
`test.sh`.  Three pin families keep both `diffn_k` engines honest: the
zero-size strict/nonstrict pair runs on the CP engine; the same geometry plus
an unreferenced `var 0.0..0.0` float (which the integer-only CP engine
declines) runs through the big-M MIP encoding; and a pair with *variable* sizes
(0..2) drives the same MIP rows from size domains instead of constants.  Without
the float the pins would only ever exercise one of the two paths, and the
`-a`-dense instances that made this family expensive are exactly the ones CP
now enumerates.  The same generator also feeds an optimize spot-check that
minimizes the sum of every box coordinate and compares the objective against
the brute-force optimum on **both** lanes (the float marker forces the MIP
lane), so the big-M rows are gated under an objective as well as under `-a`.

**Why `diffn_k` is a CP kind as well.**  The big-M encoding is exact, but the
`-a` lane of the MIP bridge branches over *every* integer column, and the
disjunct flags are columns too: on a 3-box × 3-dimension instance over `0..2`
(18 flags, 18333 real solutions) it had not produced a single solution block
after 300 s, even though one solution takes 0.2 ms.  `CPK_DIFFNK` fixes the
direction of that cost: CP's all-solutions search branches over the decision
variables only (the disjunction lives in the propagator plus the leaf
verifier), so the same instance enumerates in 0.3 s and the number of printed
blocks equals the brute-force count exactly.  The MIP encoding stays — it is
what non-integer models and `solve minimize` fall back to — and the float-aux
pins above keep it gated.

Still unhandled, and honestly so (each returns `=====UNKNOWN=====`, never a
truncated relaxation):

* `float_floor`, `float_ceil`, `float_round`, `float2int`, `float_sqrt`: the
  rounding ones are *strict* inequalities (`y <= x < y+1`) and a MIP row cannot
  express the strict side exactly, so they are declined rather than
  epsilon-relaxed;
* `int_set_channel`, `element_set`, `array_set_element` and the set builtins in
  general: this bridge has no set variables at all;
* `mzn_div`/`mzn_mod`: `div`/`mod` rounding semantics are not the `int_div`/
  `int_mod` ones for negative operands, and guessing the version's rule is
  worse than UNKNOWN; `mzn_max`/`mzn_min` are left with them because the same
  version-dependent naming applies;
* the `ortools_*` variants of the same.

### 9.1 The expression grammar the reader accepts (products, and saying so)

Every constraint argument reaches the encoders as text, so the reader's
expression parser decides what a model may write.  It accepts constants,
variable and array-element references, `+`/`-`, array literals, `array2d(...)`,
and — since this round — `*`:

* **a constant factor is linear**: `k * form` folds into that form, with the
  constant on either side and chained (`2*q[1]`, `q[1]*2`, `2*-q[1]`,
  `q[1]*2*2`, and objectives such as `solve maximize 3*x + 2*y`).  Nothing is
  guessed: the fold only scales coefficients and the constant term, so the row
  is the same one the flattener would have emitted as `[2]`.
* **a product of two non-constant forms is nonlinear** and the constraint
  declines: `int_eq(q[1]*q[2], 4)` answers `=====UNKNOWN=====` instead of being
  linearized into something else.  (If the model says `int_times(a,b,c)`
  instead, the CP lane's divisor enumeration still applies — §2 Problem 5.)
* **`/` is lexed but not evaluated**, so `int_eq(q[1]/2, 3)` declines to
  UNKNOWN.  Integer division rounding is version-dependent (`mzn_div`); a
  silent reassociation would be worse than the honest decline.

The reason this needs stating: the lexer's symbol table had no `*` at all, so a
model containing a coefficient form failed the *whole read*, `fznsolve` exited
1, printed no verdict and said nothing.  Silence there is the worst possible
answer — an empty stdout with a nonzero status is indistinguishable from a
crash (and, under `-a`, from a model with no solutions), which is exactly how
the missing symbol survived a corpus that only ever wrote `int_lin_eq([2], ...)`.
A failed read now speaks:

```
flatzinc: line 2, column 20: unexpected character '@'
fznsolve: cannot read model.fzn: malformed model or a declaration the reader
          does not support (no verdict)
```

The first line comes from the lexer (line, column and the offending byte), the
second from the CLI, so every non-zero exit names the file.  Gates:
`tools/fzn_semantics_test.py` gained `test_scalar_products` (the coefficient
forms above plus the nonlinear decline and a product inside an objective) and
`test_unreadable_model_is_not_silent` (a model with an unknown character must
exit nonzero with an empty stdout *and* both diagnostics); both fail on the
pre-fix binary.  `tools/fzn_unknown_pins.py` pins `nonlinear_product` as
UNKNOWN in single mode and under `-a`.

## 10. Gap audit against OR-Tools CP-SAT: vocabulary, soundness, speed (2026-11-29)

§9 closed individual builtins as they were reported.  This section answers the
broader question — *what is still missing compared with `minizinc --solver
cp-sat`?* — from three directions that can each be re-run:
a name inventory (`tools/fzn_builtin_inventory.tsv`), a runtime audit of that
inventory (`tools/fzn_builtin_audit.py`), and pins for the features that are
deliberately absent (`tools/fzn_unknown_pins.py`).  All three are hard gates in
`test.sh`.

### 10.1 The vocabulary: 179 names, two sources

What can legally appear in a `.fzn` file is decided by two libraries:

* `ortools/flatzinc/mznlib/` in google/or-tools — the library
  `minizinc --solver cp-sat` compiles against.  It holds **58 bare builtins**
  (declarations *without* a body: predicates the solver must implement) and 55
  definitions *with* a body, which `mzn2fzn` inlines, so they never reach the
  solver (`fzn_cumulative_opt`, `fzn_disjunctive_*_opt`, `fzn_network_flow*`,
  `fzn_nvalue_reif` are all in that group — an earlier file-level diff counted
  them as gaps, which was wrong).
* `share/minizinc/std/flatzinc_builtins.mzn` in MiniZinc/libminizinc — the
  generic builtins: **127 declarations**.

Their union is 179 names (two annotation predicates are excluded: they are
accepted and correctly ignored, see below).  Coverage, measured mechanically by
matching the audit inventory against every predicate-name literal in
`src/fzn.c` and `src/fz_cp.inc`:

| vocabulary | implemented | missing |
|---|---|---|
| cp-sat bare builtins | **58 / 58** | 0 |
| MiniZinc std builtins | **94 / 127** | 33 |
| union (179 names) | **146 / 179** | 33 |

Every one of the 33 missing names answers `=====UNKNOWN=====` (verified by the
audit, not assumed).  The whole cp-sat vocabulary is covered: the four cp-sat
names that used to be missing were all set builtins, and set domains landed in
§10.6.  What is left is one set name and 32 float names:

| feature | names | why it is still declined |
|---|---|---|
| **float transcendentals** | 19: `float_{sin,cos,tan,asin,acos,atan,sinh,cosh,tanh,asinh,acosh,atanh,exp,ln,log2,log10,sqrt,pow}` | no linear row exists; the nonlinear path already declines these by design (§2), and answering would be a guess |
| **float strict / reified comparisons** | 10: `float_ne[_reif]`, `float_lin_ne[_reif]`, `float_{lt,le,eq}_reif`, `float_lin_{lt,le,eq}_reif` | the complement of every non-strict row is an *open* set, so `b=0` needs a strict row; same reason `float_lt`/`float_lin_lt` are declined — no arbitrary epsilon is invented |
| **`floor`/`ceil`/`round`** | 3 | `y = floor(x)` for continuous `x` needs the strict half `x < y+1`; with an integral `x` the compiler already folds it |
| **`float_dom`** | done | closed union of intervals, encoded exactly (§10.6) |
| **`float_set_in`** | 1 | needs a *float* set literal; the reader's set universes are integer (`set of int: S`), so the declaration is declined first |
| **2-D set element** | 1: `array_var_set_element2d_nonshifted` | 2-D arrays of sets are declined at declaration time: the membership columns are laid out flat and every set-element encoder resolves one index (`§10.6`) |

Everything else in the union is implemented, including all 7 `ortools_*`
scheduling/flow builtins, `diffn_k`, `regular`, `table`, `circuit`, `gcc`,
`nvalue`, `lex_*`, `disjunctive*`, `cumulative*`, `span`, `value_precede`,
`alldifferent_except`.  Two candidates that an earlier diff listed as missing
turn out to need no work: `redundant_constraint` and
`symmetry_breaking_constraint` are *annotations*, never constraint items, and
`fznsolve` already parses and ignores them (`x=1` for a pinned model with both
attached).  `fzn_network_flow` / `fzn_network_flow_cost` are forwarding
definitions (`min(index_set(balance))` as the base node) over the
`ortools_network_flow*` encoders that already exist.

### 10.2 Three soundness defects the audit found, and their fixes

Missing features are cheap to live with; a *wrong* answer is not.  The audit
found three paths where an unsupported construct was answered anyway:

1. **`var set of 1..4: S` was rejected by the reader, exit 1, no output.**
   The declaration parser accepted `int`/`float`/`bool` only, so `fz_read`
   returned −1 and the CLI printed nothing at all — a MiniZinc driver cannot
   tell that from a crash, and it reads like "no solution".  The parser now
   recognises set-typed declarations (`var set of`, `set of`, and arrays of
   either), records `FZModel.has_set_decl`, skips the declaration, and
   `fz_solve` answers `=====UNKNOWN=====` up front — no constraint is ever
   interpreted under a guessed type.
2. **`fzn_all_different_set` was answered SAT with a fabricated witness.**
   The CP all-different heuristic tested
   `strstr(p,"all_different") || strstr(p,"alldifferent")`, which also matches
   the *set* variant; the set constraint was encoded as an integer
   all-different and a witness printed (`a=1; b=2` for a constraint about sets).
   The test is now an exact-name whitelist (`all_different_int`,
   `fzn_all_different_int`, `alldifferent_int`, `fzn_alldifferent_int`, and the
   two bare names) and anything else leaves the heuristic inert.
3. **`ortools_array_var_set_element` was encoded as an integer element.**
   `strncmp(p,"ortools_array_",…) && strstr(p,"_element")` is a prefix
   catch-all that swallows every future `ortools_array_*_element*` name,
   including set-valued ones.  It is now the four exact names
   (`ortools_array_int_element`, `ortools_array_var_int_element`,
   `ortools_array_bool_element`, `ortools_array_var_bool_element`).

Both recogniser bugs are the same anti-pattern — *matching a name you do not
understand* — so `tools/fzn_builtin_audit.py` now checks the whole inventory:
a name with no implementation literal must answer UNKNOWN.  Note that this class
of bug is invisible to `fzn_globals_verify.py`, which only asks whether the
models it generates are solved correctly.

Gate: `fzn_unknown_pins: OK=73 WRONG=0 (37 cases × single/`-a`, 73 runs)` — the
pins grew with 11.21/11.22/11.26/11.28, the last of them a `-a`-only case with
its own node limit (11.29) — of which the
pre-change binary fails 9, and `fzn_builtin_audit: OK=179 WRONG=0 skipped=0
declined=61/179`.  The pins also cover the deliberate declines (`float_sin`,
`float_pow`, `float_floor`, `float_lt_reif`, `mzn_div`, `mzn_mod`, the
seven `ortools_array_var_set_element`-style set builtins) plus three positive
controls (`fzn_all_different_int`, `set_in(x,1..2)`, `fzn_diffn_k`) so the gate
cannot pass by declining everything.

### 10.3 Speed on the existing corpus

`tools/cpsat_perf.py --reps 3` (OR-Tools 9.x, `minizinc --solver cp-sat`
end-to-end, CP-SAT `workers=1`, same `.fzn`, engine time excluding process
startup):

| | fznsolve | CP-SAT | ratio |
|---|---|---|---|
| 45 gated instances, **geomean** | — | — | **0.078x** (we are ~13x faster) |
| 45 gated, median / worst / best row | — | — | 0.062x / 2.02x / 0.001x |
| 45 gated, total (end-to-end, incl. 1.27 ms floor) | 120.7 ms | 2418.8 ms | 0.050x |
| gated rows at least as fast as CP-SAT | 39/45 | | |

Representative engine-vs-engine rows (`fznsolve` / CP-SAT): `cumulative_opt_16`
2.37 / 1742.7 ms (728x), `circuit_22` 0.52 / 45.8 ms (87x), `nqueens_24`
2.03 / 29.3 ms (14x), `magic_square_4` 0.42 / 19.4 ms (47x), `gcc_40`
0.20 / 11.2 ms (57x), `element_24` 0.87 / 14.9 ms (17x), `nqueens_8`
0.43 / 4.64 ms (11x), `diffn_6` 0.11 / 3.70 ms (33x).  The wins are not
uniform: they come from exact encodings on instances where CP-SAT's
propagation does per-element work (scheduling tables, element, circuit, gcc)
while the same instances are a few hundred MIP rows here.  Rows with both
times under ~2 ms (`subset_sum_*`, `arith_*`, `sudoku_9x9_unsat`,
`alldiff_pigeonhole_*`) are process-startup dominated and only reported.

Where we are behind — 6 rows, ungated, 20.2x in total:

| instance | fznsolve | CP-SAT | ratio | note |
|---|---|---|---|---|
| `jobshop_5x5` | 23.4 ms | 3.74 ms | 6.3x | first solution |
| `jobshop_6x6` | 26.8 ms | 6.55 ms | 4.1x | first solution |
| `jobshop_7x7` | 34.5 ms | 9.90 ms | 3.5x | first solution |
| `jobshop_8x8` | 3379 ms | 27.2 ms | 124x | incumbent; objective == optimum |
| `jobshop_10x10` | 7201 ms | 451 ms | 16.0x | incumbent; objective 1.043x optimum |
| `alldiff_sat_320` | 9.41 ms | 10.83 ms | 0.87x | (now ahead; kept ungated as noise-bound) |

The job-shop rows are a search-quality gap, not a coverage gap: the incumbent
is optimal on 8x8 and 4.3% off on 10x10, and the models are fully supported
(`disjunctive`/`cumulative` + makespan objective).  CP-SAT reaches the same
incumbent two orders of magnitude faster because its LP-free propagation +
clause learning prune the makespan lower bound far harder than the
time-tabling propagator with GRASP dives and tabu local search
(§8.3) does.  That is the single largest remaining performance item, and it is
a different project from the vocabulary gaps: closing it means either a
stronger makespan lower bound (edge-finding/energetic reasoning) or
restart-based search with nogood recording.

### 10.4 What is *not* a gap, so nobody re-opens it

* `redundant_constraint`, `symmetry_breaking_constraint` — annotations;
  parsed and ignored (probe OK).
* `fzn_network_flow`, `fzn_network_flow_cost`, `fzn_cumulative_opt`,
  `fzn_disjunctive_opt`, `fzn_disjunctive_strict_opt`, `fzn_nvalue_reif`,
  `fzn_global_cardinality*` — definitions with bodies in the cp-sat library:
  `mzn2fzn` inlines them into the `ortools_*` names that are implemented.
* `bool_*_imp`, `array_bool_*_imp`, `bool_clause_imp` — *commented out* in
  `redefinitions-2.0.mzn`: cp-sat itself declines them, so MiniZinc
  decomposes them into clauses before emitting `.fzn`.
* `str_*` (`str_eq`, `str_nfa`, `str_dfa`, …) — MiniZinc's `nostrings.mzn`
  makes cp-sat reject strings, and this bridge does too; not a cp-sat gap.

### 10.5 Closing the gaps: what landed, and what is left

Items 1–2 of the original plan are done; the float item is done as far as it can
be done honestly.  The order still reflects payoff, not effort.

1. **Set domains — done (§10.6).**  All 27 set-typed builtins of the union
   answer exactly over small universes (`var set of 1..n`, `n ≤ 128`, at most 64
   sets and 4096 auxiliary columns per model), including the reified relation
   family and both element forms.  The one name that stays declined is
   `array_var_set_element2d_nonshifted`: 2-D arrays of sets are refused at
   declaration time rather than allocated as if they were 1-D.
2. **2-D element, nonshifted — done (§10.6).**  `array_var_{int,bool,float}_
   element2d_nonshifted` encode through one selector per cell, with both index
   sets taken from the declaration (or from the `array2d(...)` literal) and
   row-major flattening.
3. **Float functions — as far as it goes.**  `float_dom` is now exact (closed
   union of intervals, no epsilon).  The rest stays declined on purpose:
   `floor`/`ceil`/`round` of a *continuous* `x` and the reified/strict
   comparisons all need an open row (`x < y+1`, `x ≠ y`, `b=0 ⇒ lin > 0`), and
   the project does not invent an epsilon to close an open set — that is the
   same rule that keeps `float_lt`/`float_lin_lt` UNKNOWN.  The earlier note
   that `floor`/`ceil`/`round` could be made exact "via a disjunction per
   candidate value" was wrong: the disjunction still ends in a strict boundary,
   so it would only move the epsilon into the encoding.  The 19 transcendentals
   have no linear row at all.
4. **Job-shop search** (§10.3): the 124x/16x incumbent gap.  Largest remaining
   payoff (it is the only place we lose by >6x on a supported model) and
   independent of 1–3.

### 10.6 The set layer, and the two encodings it brought

`var set of 1..n` over a small universe is represented by one 0/1 column per
(value, set) pair; a parameter set is a bit mask, and a value outside the
universe is the constant 0, so membership never needs a special case.  Every
set predicate is a row (family) over those columns:

| construct | rows |
|---|---|
| `set_card(S, k)` | `Σ_v m(S,v) = k` |
| `set_eq` / `set_ne` | `Σ_v xor(S,T,v) = 0` / `≥ 1`, via a per-value xor column |
| `set_le` (subset), `set_lt` (proper) | `Σ_v (A\B) = 0`, plus a witness `g = a(1-b)` and `Σ g ≥ 1` |
| `set_subset` / `set_superset` (with `swap`) | the same two rows, argument order swapped |
| `set_union`, `set_intersect`, `set_diff`, `set_symdiff` | per value `= max`, `= min`, `= a(1-b)`, `= a+b-2ab` |
| `fzn_disjoint`, `fzn_all_disjoint` | per value `a+b ≤ 1` |
| `set_in(x, S)` | `x = Σ_v v·z_v`, `Σ z_v = 1`, `z_v ≤ m(S,v)` |
| `*_set_element(i, [S], T)` | one selector per set, `Σ z = 1`, `i = Σ (lo+k)·z_k`, and per value `m(T,v) = Σ_k z_k·m(S_k,v)` |
| `_reif` variants | the same rows with the reif literal added on the *false* side only |

The element form is where the two reader bugs of this section lived: an element
index was applied twice (once by the caller, once because the stored element
already carried its absolute offset), which silently bound `xs[1]` to
`xs[2]`'s column.  Elements now store absolute bases, and every encoder takes
only the *value* index, never a second element offset.

`array_var_{int,bool,float}_element2d_nonshifted` uses the same selector idea
without the set columns: `Σ z = 1`, `i1 = Σ (l1+r)·z`, `i2 = Σ (l2+c)·z`, and
`v = Σ z·cell` (or one big-M window per cell when the entries are not
constants).  `fz_read` now keeps both index sets (`index_lo2`/`n2`) and
`parse_array2d` supplies them for the literal form.

Gates: `tools/fzn_set_verify.py` compares the *whole solution set* of small set
models against a brute-force enumerator over all set pairs (19 generator
families: set ops, the relation family, `set_card`, `set_in` with variable and
constant `x` over variable and parameter sets, `_reif`, array elements,
`fzn_disjoint`, 2-D element), and is part of `test.sh`; the pins in
`tools/fzn_unknown_pins.py` and the audit
(`declined=33/179`, `cp-sat 58/58`) are unchanged in kind.


## 11. What the CP-SAT differential gate found (2026-11-25)

`tools/fzn_cpsat_verify.py` compares `fznsolve`, CP-SAT and a brute-force
oracle on the solution *sets* of nineteen families (`circuit`, `subcircuit`,
`inverse`, `count`, `global_cardinality`, `lex`, `nvalue`, `precede`,
`arg_max`, `table`, `element`, `bin_packing`, `cumulative`,
`cumulative_opt`, `disjunctive_strict_opt`, `network_flow`,
`network_flow_cost`, `regular`, `diffn`).  It used to be skipped on every
machine without the MiniZinc bundle, and its fallback oracle
(`tools/fzn_cpsat_ref.py`) was itself broken -- so those families had no
differential coverage at all.  Repairing both (see the last two bullets) turned
up four defects.

### 11.1 A zero-duration task may exceed the capacity (cumulative)

`cumulative` semantics charge a task's requirement to the time points it
occupies, `s <= t < s+d`; a `d = 0` task occupies none.  The CP engine's
time-table rule returned "inconsistent" as soon as `use > cap`, without
excluding `d == 0`, so

```
array [1..3] of var 0..4: s;
constraint fzn_cumulative(s, [0, 1, 2], [2, 1, 1], 1);
```

answered `=====UNSATISFIABLE=====` although `s = [0, 1, 2]` is a schedule, and
the `-a` enumeration of the same model with a variable capacity printed 80 of
its 205 solutions (every `b = 1` one).  The MIP encoder, the pairwise rule and
the brute-force oracle all skip `d == 0`, which is why the differential gate and
not the unit pins caught it.  Fixed in `cp_prop_cum_tt`; the class bound
`cp_cum_mk_lb` likewise drops `d <= 0` tasks from its clique, where a
zero-duration task must neither occupy time nor block anyone.
`tools/cumulative_verify.py` now generates `d = 0` tasks with `r > cap` and
compares the whole `-a` solution count, not just the verdict.

### 11.2 `ortools_regular` (six arguments) always answered UNKNOWN

The DFA form is `ortools_regular(x, Q, S, d, q0, F)`; it has its own handler
further down the chain.  The five-argument transition-table handler also
claimed the name, mis-parsed the shape (its transition array must be a multiple
of three) and returned "unhandled", which *stops* the chain -- so even a
trivially satisfiable automaton answered `=====UNKNOWN=====`.  The table form now
claims the name only for `nargs == 5`, so the six-argument call reaches its own
handler.

### 11.3 `subcircuit` allows several circuits

MiniZinc's `subcircuit` says "the path can be decomposed into multiple
circuits, and each vertex is either on one of the circuits or is a fixed
point", i.e. the successor array is any permutation of the nodes.  Both encoders
had a single-circuit reading:

* CP: the leaf check walked one cycle from the first non-self node and required
  it to contain every non-self node, so `[2, 1, 4, 3]` (the two 2-cycles
  `1<->2`, `3<->4`) was rejected; the partial-subtour rule also pruned any state
  where a closed cycle left another closed node outside it.  The leaf check is
  now "successors are distinct" (a permutation), and the subtour rule applies to
  `circuit` only.
* MIP: the MTZ rank block with "at most one anchor" forces one circuit.  A
  subcircuit needs none of it -- the row-sum and column-sum rows already make the
  successor array a permutation -- so the block is skipped for `subcircuit`.

`-a` on `subcircuit(xs)` over four nodes now prints all 24 permutations (21
before), and the semantics gate pins `[2, 1, 4, 3]` as satisfiable (it asserted
UNSAT, contradicting its own "six mappings for n = 3" pin).

### 11.4 Integer data beyond 2^53 declines instead of being rounded

Every number reaches the lanes through the reader's `Lin`, whose coefficients
and constants are doubles.  An integer literal above 2^53 therefore hits the
solver already rounded, and no lane can tell `9007199254740993` from
`9007199254740992`:

```
var 9007199254740992..9007199254740993: x;
var 1..1: y;
constraint int_lin_eq([9007199254740993, -1], [y, x], 0);
```

has the single solution `x = 9007199254740993`, and the double MIP lane used to
print `x = 9007199254740992` with a confident `----------` -- an infeasible
witness.  (The coefficient is above `CP_BIG = 2^50`, so the exact int64 CP lane
declines and the double lane answers; raising `CP_BIG` would not help, because
the *reader* has already lost the low bit.)

The reader now scans its token stream: an integer literal that a double cannot
represent exactly (|v| > 2^53, or outside int64) sets `FZModel.inexact_int`, and
`fz_solve` answers `=====UNKNOWN=====` for the whole model with

```
flatzinc: integer literal beyond 2^53 (exact-integer limit of the reader): no verdict
```

on stderr.  That is the same doctrine as `has_set_decl`: a model the bridge
cannot represent exactly gets no verdict rather than a verdict about a nearby
model.  Pinned in `tools/fzn_unknown_pins.py` (`inexact_int_above_2_53`).

### 11.5 64-bit overflow in the linear propagator

`cp_prop_lin` cast `__int128` bounds to `int64_t` unchecked, computed `rhs - 1`
and `rhs + 1` in `long long`, `cp_intersect` did `q++` up to `INT64_MAX`, and
`cp_remove_val` stepped a bound inward at the extremes -- all undefined
behaviour, reachable from ordinary models because an unbounded `var int` is
stored as `[INT64_MIN, INT64_MAX]`.  A wrapped bound could prune real values
away or empty an interval and report a false inconsistency.  All of these now go
through `cp_sat128` (saturating narrow: an unrepresentable bound prunes
nothing, so clamping is exact for filtering), `rhs ± 1` is kept in 128 bits, the
interval fill is index-driven, and removing the single value `INT64_MAX` (or
`MIN`) yields the usual empty marker.  `python3 tools/fuzz_fzn.py --iters 400
--seed 20261130` (ASan + UBSan) is clean.

### 11.6 The gate itself

`tools/fzn_cpsat_ref.py` (the stand-in for `fzn-cp-sat`) had been reading
several predicates through the wrong argument slots (circuit/subcircuit took the
base for the successor array; `bin_packing_capa`/`_load` took the weights from
the set slot; the four-argument element form, `1..3` range literals and the
`closed` flag of `global_cardinality` were ignored) and it printed arrays as one
`x[i] = v;` line per element, which no FlatZinc consumer parses.  It also let a
handler exception escape as a traceback instead of declining.  All of that is
repaired, the missing handlers (`arg_max`, `precede_chain`, `network_flow`,
`network_flow_cost`, `regular`, `cumulative_opt`, `disjunctive_strict_opt`,
`table_bool`, the bool element form) exist, and anything still untranslatable is
reported as `UNSUPPORTED` with exit status 3.

`FZN_CP_SAT=ref` runs that reference oracle in-process, and `test.sh` now uses
it when the MiniZinc bundle is absent but `ortools` is importable -- so the gate
runs instead of skipping:

`fzn_cpsat_verify: OK=152 WRONG=0 UNKNOWN=0 (seed 20261104, N=8)` and
`OK=114 WRONG=0 UNKNOWN=0 (seed 7, N=6)`, i.e. every family's solution set
equals both the brute-force set and CP-SAT's.

### 11.7 An annotated solve item used to lose its objective

`solve :: int_search(...) minimize e;` put the search annotation between `solve`
and the keyword.  The solve-item branch required an identifier immediately after
`solve`, so an annotated item fell through the whole block: the annotation was
never read, and neither was the objective.  For `satisfy` that is invisible (kind
0 is the default), but

```
var 0..5: x;
solve :: int_search([x], first_fail, indomain_min, complete) maximize x;
```

printed `x = 0` -- an arbitrary witness for a maximization problem, with no
optimality claim to warn the reader.  The annotation is now consumed (parens,
brackets and braces balanced, stopping at `satisfy`/`minimize`/`maximize`) and the
objective is read exactly as in an unannotated model.

**The annotation is now applied** for the part this engine has an exact
counterpart for.  The searches in `src/fz_cp.inc` and the CSP fallback in
`src/fzn.c` are branch-and-propagate loops, so a decision strategy is a *search
order*, and two of the four MiniZinc choices map onto theirs exactly:

| annotation | engine |
|---|---|
| `first_fail` (smallest domain) | the engine default, kept |
| `input_order` | first unfixed variable by index |
| `indomain_min` | the engine default (ascending) |
| `indomain_max` | descending |

The variables the annotation names are branched on first, in the annotation's
order (a whole array name expands to its elements).  `seq_search([s1, s2, ...])`
is honored through its **first** element: a complete search exhausts the space,
so `s2` and the rest can never fire -- honoring `s1` is exact, not an
approximation.  An unsupported first element (or an incomplete one) is reported.  Because these only reorder
the search, they can change *which* solution is found first and how fast -- never
which solutions exist, so every enumeration gate still sees the same set.

What is *not* applied is reported, not swallowed: an unsupported choice
(`dom_w_deg`, `occurrence`, `split`, `restart_*`, ...), a variable list with
subscripts (`[q[1], q[2]]`), a `seq_search` whose first element is not one of
the understood searches, and -- this one matters -- a model that a specialised
route answered without running the hinted search at all: the matching-based
`all_different` fast path (a matching assigns every variable at once, so there is
no branching order to steer -- the hint is reported rather than faked by
re-ordering the matching), the scheduling construction, or any non-CP lane:

```
fznsolve: search annotation not applied (unsupported strategy, or the answering lane has no decision strategies): int_search(q, input_order, indomain_max, complete)
```

Pinned in `tools/fzn_semantics_test.py` (`test_solve_annotations`): the same
table model prints `[1,1]` unannotated, `[3,3]` under `indomain_max` and `[1,1]`
under `indomain_min` (with no notice); `int_times` moves from `a = 2` to `a = 6`
under `input_order` + `indomain_max`; `dom_w_deg`, `occurrence` and a subscripted
variable list are solved but reported.

### 11.8 A truncated search says which limit truncated it

status 4 ("a search limit stopped the search") prints `=====UNKNOWN=====` like
every other honest decline, but the MIP lane's default node cap (200 000) was
invisible: a model that hit it just answered UNKNOWN, with nothing to suggest
that `-n` lifts it or that the model needs a bound.  The CLI now reports it:

```
fznsolve: search truncated after 1 nodes (node limit 1, time limit 0 ms): no proven verdict
```

Pinned in `test_solve_annotations` (a `-n 1` run of an integer program).

The deadline had a worse version of the same problem: `-t` only reached the
lanes that poll `psolve_stop()` (the LP/MIP core and the CSP fallback).  On the
CDCL lane it did nothing at all -- pigeonhole 11/10 ran until something outside
the process killed it -- and the CP search noticed it only when it fell through
to another lane, 20-100x later than asked.  Both now poll:

* `sat_solve` returns **2** ("stopped", distinct from SAT and UNSAT, because a
  stopped run proves nothing) every 256 conflicts, and the bridge reports it as
  status 4 -- a limit, never a refutation.  A `-a` enumeration stopped this way
  prints no `==========`, since the set it printed is not the whole set;
* the CP search returns a distinct `-2` code (so the existing node-cap
  semantics are untouched) and the caller reports status 4.

PHP(11,10) under `-t 200` now stops at ~0.2 s with `=====UNKNOWN=====`; the same
model under `-t 500` on the CP-heavy reading stopped at 0.5 s where it used to
run 50 s.  Pinned in `test_solve_annotations` with the pigeonhole instance.

`-n` had exactly the same hole -- it reached only the MIP lane -- and is fixed
the same way: `sat_set_conflict_budget` bounds CDCL by conflicts (a stopped run
returns the same 2), and the CP search compares against the user budget before
its own cap, returning `-2`.  Both print the truncation notice:

```
fznsolve: search truncated after 125 nodes (node limit 100, time limit 0 ms): no proven verdict
=====UNKNOWN=====
```

An `-a` enumeration cut by either budget prints the solutions found so far and
**no** `==========` -- the set is visibly incomplete (`-a -n 50` on 8-queens: two
blocks, no marker).  Pinned alongside the `-t` case.

### 11.9 An unreadable objective used to be answered as `satisfy`

`parse_lin` is what turns the objective text of a solve item into columns and
coefficients.  When it failed -- `solve minimize x*x;`, an objective naming
something that is not a variable, `x div 2` -- the reader set `solve_kind = 0`
and carried on.  The model was then answered as a satisfaction problem: an
arbitrary witness was printed, with no `==========` and no stderr line, which is
indistinguishable from a correct answer to anyone reading the output.

Such a model is now declined (status 2, `=====UNKNOWN=====`):

```
flatzinc: objective is not a linear expression ("x*x"): no verdict
```

Representable objectives are untouched -- constants (`solve minimize 5;`),
negation (`-x`), coefficient products (`2*x + 1`) and array elements
(`maximize q[1]`) all still solve, and are pinned next to the three declines in
`test_solve_annotations`.

### 11.10 `-a` under an objective enumerates every optimal solution

MiniZinc's `-a` means "all solutions"; for an optimization model the driver
expects *every optimal solution*.  Only satisfaction models reached the
enumeration lane (`all_solutions && solve_kind == 0`; the MIP lane only branches
out lattice points when `stop_at_feasible` is set), so an optimization model went
through the ordinary optimum search and `-a` printed the last improving node --
one optimum, with the rest silently missing:

```
$ fznsolve -a all_different(q) maximize q[1]+q[2]   # over 1..4, before
q = array1d(1..4, [3, 4, 2, 1]);   # three optima not printed
```

The enumerated point was optimal, so this under-reported rather than
misreported, but the driver contract was not met.  `-a` under an objective is now
two-phase:

1. an ordinary single-solution solve proves z\* (or hands back exactly what a
   non-enumerating run would: UNSAT, UNKNOWN, a limit's incumbent);
2. the model is re-solved with the objective pinned as a row (`sum c_i x_i = z*`;
   no big-M, no tolerance -- z\* came from the same rows) and the enumeration
   lane lists every point that satisfies it.

```
$ fznsolve -a all_different(q) maximize q[1]+q[2]   # after: all four optima
q = array1d(1..4, [3, 4, 2, 1]);
q = array1d(1..4, [4, 3, 2, 1]);
q = array1d(1..4, [3, 4, 1, 2]);
q = array1d(1..4, [4, 3, 1, 2]);
==========
```

Details that matter: a **constant objective** needs no pinning row (every
solution is optimal, so phase 2 is a plain enumeration); a **unique optimum**
still prints one block; **auxiliary columns** (SOS1 set-domain selectors,
element selectors) are deduped on the output projection, so `var {1,3,5}: x;
solve maximize 7;` prints three blocks, not nine; an **infeasible** model prints
`=====UNSATISFIABLE=====`; and a model with a **continuous output** has
infinitely many optima, so it declines with a reason instead of showing one
vertex:

```
flatzinc: -a under an objective with a continuous output has infinitely many optima: no enumeration
```

Pinned in `tools/fzn_semantics_test.py::test_solve_annotations`, and gated in
`tools/fzn_allopt_verify.py`: eleven hand-written models whose encodings
introduce auxiliaries (int and var element selectors, reification, table
supports, set membership, `bool2int`, cumulative/disjunctive literals, linear
ties, and an infeasible model), each compared against its own brute force for
projective equality on the optimal set.  On the pre-change binary 8 of the 11
fail.

### 11.11 A bare relation constraint item was dropped, or read as a predicate

FlatZinc's constraint item is `constraint <boolean expression>;`, and a relation
is a boolean expression: `constraint x = 4;` is legal, and MiniZinc emits the
`constraint 2 * x = 8;` shape for a multiple of a variable.  The reader required
an identifier immediately after `constraint` and used it as the *predicate name*,
with two consequences:

* `constraint x = 4;` became a call to a predicate named `x`, which no handler
  knows, so the model was UNKNOWN -- and, before this change, with nothing on
  stderr to say why;
* an item that started with anything else (`constraint 2 * x = 8;`) failed the
  same test and then fell off the end of the constraint branch, so **the item
  was silently dropped** and the solver answered a model that is missing a
  constraint:

```
var 1..5: x :: output_var; constraint 2 * x = 8; solve satisfy;
before: x = 1;      # the constraint is gone; 2 * 1 != 8
after:  x = 4;
```

The second is the serious one: it is an answer to a different model, which is
exactly what this engine must never print.  The reader now captures the whole
item, strips redundant outer parentheses, splits at the relation operator at
bracket depth 0 (`=`, `==`, `!=`, `<`, `<=`, `>`, `>=` -- the last six were not
even lexed before, so `constraint x < 4;` was a hard read error), and rewrites
the two sides into the matching predicate, choosing the `bool_*` family when an
operand is `true`/`false`; a lone boolean variable means `b = true`.
Everything it still cannot represent -- `constraint not b;`,
`constraint b1 \/ b2;`, two relations in one item -- is recorded in
`FZModel.bad_constr` and the run declines naming the item **as written**:

```
flatzinc: constraint item "not b" is not a form this reader represents (a bare boolean formula): no verdict
=====UNKNOWN=====
```

The same sweep gave every other silent default a reason, because an UNKNOWN with
an empty stderr leaves the reader unable to tell a hard model from an unsupported
one: a set-typed declaration, a constraint no lane can encode (now quoted by its
source text, not by the synthesised predicate), a continuous output under `-a`, a
mixed-integer or simplex lane with no verdict, an infeasibility that cannot be
certified at the model's scaling, and an unbounded variable that makes
UNSATISFIABLE uncertifiable.

Pinned in `tools/fzn_semantics_test.py::test_bare_relation_constraint_items`:
the relations (`x = 4`, `2 * x = 8`, `x = 2 + 2`, `(x = 4)`, a float `x = 2.5`, a
subscripted `a[1] = 4`, `b = true`, a bare `b`, and every operator --
`x < 4` gives 1, `x <= 4` gives 4, `x > 3` gives 4, `x >= 3` gives 3, `x == 4`,
`x != 3` over `3..3` is UNSAT, `b < true` is `b = false`, and a chain
`a[1] < a[2] < a[3]`), a two-variable `-a` enumeration
of `a[1] = a[2]` that must print both points and the completion marker, and the
three declines (`not b`, `b -> b`, a set equality) which must quote the item and
print no model.  On the pre-change binary the first assertion fails.

### 11.12 An empty array, and a name declared twice

`array [1..0] of var 1..3: a;` is an empty array -- MiniZinc emits exactly this
shape when an index set is empty.  The extent parser required `hi >= lo`, so the
extent fell through to the default and the declaration was reset to **one
element**: the answer invented a decision variable the model does not have.

```
array [1..0] of var 1..3: a :: output_array([1..0]); solve satisfy;
before: a = array1d(1..1, [1]);
after:  a = array1d(1..0, []);
```

Keeping `n = 0` was only half of it: the printer skipped any declaration whose
first element could not be read, so an empty
`:: output_array` disappeared from the answer entirely (and a file with an empty
array *and* a normal one printed only the normal one).  Both are fixed -- the
extent accepts `hi == lo-1`, and the printer emits the empty extent instead of
dropping the name.  A subscript into the empty array (`constraint a[1] = 2;`)
declines naming the item, and `all_different_int` over an empty array is
trivially true.

Two declarations of one name used to be silently answered as two variables:
`var 1..3: x; var 1..9: x; constraint x = 2;` printed `x = 2; x = 1;` -- one
name with two values, because `find_decl()` bound the constraint to the first
declaration while the printer printed both.  FlatZinc forbids redeclaration, so
the reader records it (`FZModel.dup_decl`) and the run declines:

```
flatzinc: the name "x" is declared more than once: no verdict
```

Pinned in `tools/fzn_semantics_test.py::test_empty_array_declaration`: the empty
extent and the empty extent next to a normal array, the single-point `-a`
enumeration, `all_different_int` over no variables, a three-element array as a
regression guard, an out-of-range subscript into the empty array, and the
duplicate declaration (which must print no model at all).  On the pre-change
binary the first assertion fails.

### 11.13 UNKNOWN is never unexplained, and never two solve items

The decline sweep above (11.11) covered the paths whose cause was known.  A
model no lane can certify still reached the driver with an empty stderr:

```
var 1000000000..2000000000: x; var 1000000000..2000000000: y; var int: z;
constraint int_times(x, y, z); constraint x = 1500000000; constraint y = 1500000000;
solve satisfy;
before: =====UNKNOWN=====            # nothing on stderr
after:  fznsolve: no lane could certify a verdict for this model (an unsupported
        form, or values outside the exact range): no verdict
```

The bridge now counts the diagnostics it emits (`fz_diagnosed()`), and the
driver adds that one line when a status 2 arrives without any: a specific reason
where one exists, exactly one line either way (a truncation notice from `-t`/`-n`
is not doubled).

Two solve items used to be answered as the last one -- `solve minimize x; solve
maximize x;` printed the maximum -- which is an answer to one half of a
contradictory model.  The reader counts them and the run declines:

```
flatzinc: more than one solve item: no single answer is defensible: no verdict
```

Pinned in `tools/fzn_semantics_test.py::test_unknown_always_explains`: the huge
product must print UNKNOWN with a reason and no model, and the `not b` decline
must report exactly one line (a reason, not a reason plus a generic parroting).
The pre-change binary prints the first one with an empty stderr.

### 11.14 A 2-D declaration owns n*n2 variables (a false UNSAT)

`array [1..2, 1..2] of var 1..3: a;` declares four cells.  The reader added
**only the first dimension's extent** to the variable count:

```c
m->nvars += d->n;          /* 2, for a 2x2 array */
```

so the second row of every `gecode_int_element2d` encoding indexed past the end
of the solution vector, and a satisfiable model came back refuted:

```
array [1..2,1..2] of var 1..3: a;
constraint gecode_int_element2d(2,2,a,1..2,1..2,3);
constraint gecode_int_element2d(2,1,a,1..2,1..2,2);
before: =====UNSATISFIABLE=====
after:  a = array2d(1..2, 1..2, [1, 1, 2, 3]);
```

A false UNSAT is the worst verdict this engine can print -- it denies solutions
the model has.  The count is now `fz_decl_cells(d)` = `n * n2`, and every other
place that walked a declaration element by element (`fz_decl_val_at`, the `-a`
dedupe key, the MIP/CSP/CP domain building, the printed shape) walks the cells
too, because the same mistake showed up three more ways:

* the answer described the array as `array1d(1..2, [1, 3])` -- one extent, half
  the cells;
* the cells that were never allocated printed the internal `-1000000000` bound
  as if it were a value;
* `-a` deduped on the first two cells, so the four free cells of a 2x2 array over
  1..2 would not have produced sixteen distinct output tuples.

A 2-D array now prints the way MiniZinc writes it --
`array2d(l1..u1, l2..u2, [..])`, row-major -- including a view
(`= array2d(..)` over introduced variables), which keeps its declared index sets.

Pinned in `tools/fzn_semantics_test.py::test_two_dimensional_arrays`: the two
element2d constraints above (the pre-change binary answers UNSATISFIABLE), the
sixteen-point `-a` enumeration with its completion marker, an offset view that
keeps `array2d(2..3, 5..6, ..)`, and a 2-D parameter element as a regression
guard.

### 11.15 A set-array element (`s[i]`) is a set argument

The set layer resolves a set argument as a bare name -- a whole set, an array of
sets -- or as a literal.  MiniZinc writes per-element set constraints as
`set_card(s[i], k)`, and that text is not a bare name, so it fell through to the
literal parser, failed, and took the whole model with it:

```
array [1..2] of var set of 1..3: s;
constraint set_card(s[1], 2); constraint set_in(1, s[1]); constraint set_in(2, s[1]);
constraint set_card(s[2], 0);
before: =====UNKNOWN=====
after:  s = array1d(1..2, [{1, 2}, {}]);
```

A constant subscript now resolves to that element's membership columns
(`base + (i - index_lo)*vw`, with the parameter case offsetting into `pset`).  A
*variable* index still declines -- walking the array would need an
element-over-sets encoding -- and so does an out-of-range subscript, which names
the constraint.  The whole-array forms (`set_card(s, 1)`) were never affected.

Pinned in `tools/fzn_semantics_test.py::test_set_array_elements`: the pinned
model above, the eight-point `-a` enumeration of a card-1 element with two free
set cells and its completion marker, a parameter set array element, `set_union`
over two elements, and the out-of-range decline.  On the pre-change binary the
first one answers UNKNOWN.

### 11.16 An empty file is not a model

A file with no declaration, no constraint and no solve item was answered
`----------` -- a satisfied model with nothing in it.  There is no model on disk
to be satisfied, and a driver that reads the marker cannot tell it from a real
empty satisfaction model:

```
$ : > empty.fzn && fznsolve empty.fzn
before: ----------
after:  flatzinc: the file contains no declarations, no constraints and no solve item: no verdict
        =====UNKNOWN=====
```

`solve satisfy;` alone still answers `----------` (that *is* an empty
satisfaction model), and a file with declarations but no solve item is still
read as `satisfy`, as before.

Pinned in `tools/fzn_semantics_test.py::test_unreadable_model_is_not_silent`,
which now also covers an empty file, a comment-only file and a whitespace-only
file (all UNKNOWN with a reason, none of them printing `----------`), plus the
`solve satisfy;`-only case that must still be solved.  The pre-change binary
answers `----------` for all four.

### 11.17 `a[i, j]`, and a printed answer that respects its own domains

Two follow-ons from 11.14, both about the 2-D surface:

* **The subscript.** `a[i, j]` -- the shape MiniZinc writes for a declared 2-D
  array -- was not readable: `parse_primary` took one index and required `]`, so
  every such model answered UNKNOWN.  A second constant index now flattens
  row-major, `elem = (i - l1)*n2 + (j - l2)`, for the variable and the parameter
  case alike; a variable index, a fractional one and an out-of-range subscript
  all still decline (the last one naming the item).
* **The cells a lane walks.**  The CP lane's output pinning and its `-a` dedupe
  key still looped over `decl->n`, i.e. the first extent.  Cells past the first
  row were never pinned by the search, so they printed their calloc value:

```
array [1..2,1..2] of var 1..3: a;
constraint int_lin_eq([1,1],[a[1,1], a[2,2]], 5); constraint a[1,1] = 2;
before: a = array2d(1..2, 1..2, [2, 1, 0, 3]);      # 0 is outside var 1..3
after:  a = array2d(1..2, 1..2, [2, 1, 1, 3]);
```

The dedupe key had the mirror-image problem: `fz_seen_output` filled one word
per cell while that lane sized the key by `decl->n`, a buffer overrun for any
2-D output under `-a`.

**The invariant that should have caught it.**  Nothing checked the assignment
before printing, so "SAT" could be a model that violates the model on disk.
`fz_domains_ok_assign` now walks every *output* declaration -- declared bounds,
integrality, boolean 0/1, the exact set-domain list, and set-membership columns
for 0/1 -- and the driver refuses to print a verdict otherwise:

```
fznsolve: the assignment violates a declared domain (a variable left unassigned or out of range): no verdict
=====UNKNOWN=====
```

In `-a` mode the same check runs inside the dedupe filter (solutions are printed
as they are found), and a rejected solution makes the run end UNKNOWN without
the completion marker.  The check can only ever *remove* a claim: it never
rounds a value or invents one, and it is restricted to output declarations
because a non-output variable is never printed.  Restoring the pinning bug in a
scratch build reproduces the UNKNOWN, which is how the guard was verified.

The rewrite itself is now pinned for *equivalence*, not just acceptance: 30
seeded models are written twice, once as bare relations (parenthesised, or with
a coefficient product on the left) and once as the predicate form the reader
should produce, and the two runs must print byte-identical output.

`test_two_dimensional_enumeration_differential` keeps the gap closed: 40 seeded
models over random index sets (`[0..1, 3..4]`, `[2..3, 3..3]`, ..), domains and
linear rows are solved with `-a`, and the printed projection set must equal the
brute-forced one cell for cell, with the completion marker and no duplicate
blocks.  On a build with the pinning reverted it reports `printed 0 of 4 cell
tuples`.

Pinned in `tools/fzn_semantics_test.py`: `test_two_dimensional_arrays` now also
covers `a[1, 1]`, an offset `a[2, 6]`/`a[3, 5]` pair, a linear row over two
subscripts (the model whose answer used to print `0`), a 2-D parameter
subscript, and the out-of-range decline; `test_unknown_always_explains` pins
that an infeasible `-a` run still says UNSATISFIABLE and that a valid `-a`
enumeration is not swallowed by the new check.

### 11.18 Constant arguments: three answers that were not the model on disk

Every differential gate passed *variables* to a predicate, so none of them
reached the `x.n == 0` branches -- the paths that fold a constant argument and
decide the constraint on the spot.  Pinning a random subset of each generated
instance's variables (`tools/fzn_const_verify.py`, checked against brute force
over the free domains with the generators' own `check()`) reached them, and
three encoders were answering SAT to a model whose own semantics is false:

```
float_dom(5.0, [0.0, 1.0]);                       # constant outside every interval
before: x = 0; ----------                          # the "infeasible" row was
after:  =====UNSATISFIABLE=====                    # written as 0 <= 1, satisfiable

ortools_network_flow([3,4,4,3], [-1,1,2,-2], 1, f) # node 3 has balance 2 ...
before: f = array1d(1..2, [2, 0]); ----------      # ... but no arc touches it, and
after:  =====UNSATISFIABLE=====                    # rows were emitted per arc node

ortools_network_flow([1,2,2,1,1,2,1,2], [0,0], 1, [1,3,2,1])   # constant flows
before: ----------                                 # net(1) = 1+2+1-3 = 1 != 0, but
after:  =====UNSATISFIABLE=====                    # the row was skipped for R.n == 0
```

Each is the same shape: a row that had become constant was written in a form
that shifted to something satisfiable (`float_dom`), or was skipped because the
guard asked only whether any *variable* survived (`R.n>0||bval!=0.0`).  The
rule the encoders now follow: emit the row whenever it is not trivially `0 = 0`,
and make a proven infeasibility an explicit `0 = 1` row (`b_put(b,'=',1.0,&z)`),
which is what the more recent encoders already did.

Pinned in `test_constant_arguments_are_decided`: the constant outside a
`float_dom` union, a balance on a node no arc touches (and the same network with
that balance moved onto a real node, which stays satisfiable), and constant
flows that do and do not balance.

`tools/fzn_const_verify.py` runs 5 instances per family (4 pin samples plus a
spread of fully-pinned assignments) in `test.sh`, and carries a hand-written
table of 21 constant-only models whose verdicts come from the semantics above.
The table is what makes the gate *discriminating*: the random generators alone
reach these shapes only by luck — a balance on an untouched node or a zero
balance with a non-zero constant flow needs a particular draw, which is why the
three encoders were answered SAT for years without a red gate — while the table
fails four cases on the pre-change binary.

### 11.19 A float relation with constant arguments is a truth value

The strict/reified float relations decline on purpose: `float_lt(x, 0.5)` is an
open half-space, and representing `x < c` with a closed LP row needs an
arbitrary epsilon.  That reasoning says nothing about a relation whose *both*
sides are numbers, yet the encoders declined those too, taking the whole model
to UNKNOWN:

```
constraint float_lt(0.25, 0.5);              before: =====UNKNOWN=====
                                             after:  ----------
constraint float_lt(0.5, 0.5);               before: =====UNKNOWN=====
                                             after:  =====UNSATISFIABLE=====
constraint float_lt_reif(0.25, 0.5, b);      before: =====UNKNOWN=====
                                             after:  b = true;
var 0..2: i; constraint floor(0.75, i);      before: =====UNKNOWN=====
                                             after:  i = 0;
```

With constants there is no row to write: the comparison is a number, decided
exactly on the doubles the model states.  Exact means exact -- `float_ne(0.5,
0.5000000000000001)` is true, one ulp apart; the 1e-6 feasibility tolerance
belongs to the LP rows, and there are none here.  The reified forms are the same
observation once removed: the reified truth value is a number, so `b` is pinned
(`b = 1` / `b = 0`) and no open half-space appears.  `floor` and `ceil` of a
constant are the exact integer rows `i = floor(x)` / `i = ceil(x)` (the
sign convention matters: `floor(-0.25) = -1`, so it is infeasible on `0..2`).

Everything with a variable argument still declines, and that is pinned rather
than assumed: `float_lt(x, 0.5)`, `float_ne(x, 0.5)`, `floor(x, i)`,
`float_eq_reif(x, 0.5, b)` and `float_lin_lt([1.0], [x], 0.5)` all answer
UNKNOWN naming the predicate.

### 11.20 `set_card` of a set *array* counted one element (wrong answers)

`fzn_set_card` takes a set argument, and `fz_set_arg` happily hands back an
array of sets -- `set_card(s, k)` on `array [1..3] of var set of 1..3: s` is
legal FlatZinc.  The encoder added `|s[0]|` and stopped, so every model that
used a set array with `set_card` got an answer of the wrong model:

```
array [1..2] of var set of 1..2: s :: output_array([1..2]);
var int: k :: output_var;
constraint set_in(1, s[1]); constraint set_in(1, s[2]);
constraint set_card(s, k);
solve satisfy;
     before: k = 1;      (the sum of the cardinalities is 2)
     after:  k = 2;
```

A three-element maximisation is the same bug with more room: the objective came
back 2 instead of 6.  The fix is the reading MiniZinc itself gives the argument
(`sum(i)(card(s[i]))`): the linear form sums the membership columns of *every*
element, not just the first.  `set_card_reif(s, k, b)` is now encoded as well --
`b <-> sum(card(s[i])) = k`, the linear-cardinality expression through
`add_int_reif` -- so the reified form no longer takes a model to UNKNOWN, and
`b = false` together with `set_card(s, 2)` is correctly UNSATISFIABLE.

The bug survived because the tool that should have caught it encoded the bug:
`test_set_array_elements` asserted `set_card(s, 1)` beside a model whose two
sets both contain 1 -- MiniZinc regenerates that expectation from the old
answer, so the test agreed with the encoder, and both were wrong.  The line is
now `set_card(s, 2)`, and `test_set_card_of_an_array_is_a_sum` pins the array
sum, the elementary cards adding up, the maximised sum, the reified truth value,
the `-a` partition (1 true / 3 false) and the UNSAT case.

### 11.21 Reified counts: `count_*_reif` and `among_reif`

The plain `count_eq(x, v, n)` family was exact but its reified counterparts all
declined:

```
constraint count_eq_reif([1, 1, 2], 1, 2, b);   before: =====UNKNOWN=====
                                               after:  b = true;
constraint among_reif([1, 2, 3], {1, 3}, 2, b); before: =====UNKNOWN=====
                                               after:  b = true;
```

Both are the same object: a sum of 0/1 selectors (`x_i = v` resp. `x_i in S` --
the selectors the plain forms already build) and an integer relation on that sum.
`add_int_reif` is exactly the reification `int_lin_*_reif` uses, so `b <-> sum
rel n` for all six relations; `count_le_reif`/`count_ge_reif` and
`count_leq_reif`/`count_geq_reif` are accepted as the same predicate, as the
plain forms already did.

The Boolean argument no longer has to be a bare variable.  A constant or an
affine Boolean expression (`1 - b`) gets a fresh 0/1 column pinned to it
(`r - b_expr = 0`), which is exact and turns the constant-only shapes into
decisions instead of declines:

```
constraint count_ne_reif([1, 1, 3], 1, 1, true);        =====UNSATISFIABLE=====
constraint count_eq_reif([1, 1, 2], 1, 3, false);       ----------  (SAT)
constraint among_reif([1, 3, 4], {1, 3}, 2, false);     =====UNSATISFIABLE=====
var set of 1..3: S; set_eq(S, 1..2);
constraint set_card_reif(S, 2, false);                  =====UNSATISFIABLE=====
```

`fzn_const_verify` grew nine of these (`count_eq_reif_true`,
`count_eq_reif_false`, `count_eq_reif_false_ok`, `count_gt_reif_false`,
`count_ne_reif_true`, `among_reif_true`, `among_reif_false`,
`set_card_reif_true`, `set_card_reif_false`); the table went 30 -> 39 exact and
the pre-change binary answers 9 of them UNKNOWN.  `test_reified_count_and_among`
does more than spot-check: it compares the whole solution set printed by `-a`
against brute force for all nine spellings and for `among_reif` over random
variable arrays.

### 11.22 `fzn_partition_set`: a variable universe is one row per value

`fzn_partition_set(S, U)` -- the sets in `S` partition `U` -- was encoded one row
per value of the span, with `U`'s membership read as a *constant*, and it refused
a variable universe outright ("a variable universe is not modelled").  The rows
are `sum_i m_i(v) = m_U(v)`; nothing about them needs `m_U(v)` to be a constant,
and a 0/1 right-hand side already carries disjointness (the sum cannot exceed
`m_U(v) <= 1`), so the predicate is exactly those rows:

```
var set of 1..2: A, B, U;
constraint set_eq(A, 1..1); constraint set_eq(B, 2..2);
constraint fzn_partition_set([A, B], U);
     before: =====UNKNOWN=====
     after:  U = {1, 2};            (one solution over `-a`)
```

That also exposed the sibling of 11.20: `U` as an *array* of sets was read as
element 0 and the rest dropped, so `fzn_partition_set(s, [{1,2}, {1}])` answered
SAT -- agreeing with one universe out of two, which no reading allows.  It now
declines, naming the predicate, like `fzn_disjoint` already did for an array
argument.

`tools/fzn_set_verify.py` grew the two generators that would have caught both
(`gen_card_array`, `gen_partition_var`, 19 -> 21); on the pre-change binary it
reports 12 WRONG, on the fixed one 126/0.  `gen_card` alone could not see the
array reading -- it only ever built a scalar set.

### 11.23 `bool_and`/`bool_or`/`bool_xor` are written with an array argument

The FlatZinc library declares these three with an array and a result --
`bool_and(x[], r)` -- and `array_bool_and(x[], r)` is the deprecated alias.  Only
the alias reached an encoder, and the 3-argument *binary* form of the same name
answered "not mine" for a 2-argument call, ending the dispatch before the array
form could be reached.  The result was that every shape of the canonical spelling
declined:

```
constraint bool_and([true, true], b);     before: =====UNKNOWN=====
                                          after:  b = true;
constraint bool_xor([true, true], b);     before: =====UNKNOWN=====
                                          after:  b = false;
constraint bool_or([], b);                before: =====UNKNOWN=====
                                          after:  b = false;
```

The rows were already in the tree -- the conjunction/disjunction ones exact over
0/1 arguments, with constant elements folded (`bool_and([true, v], b)` pins `b`
and leaves `v` free, which is what stops the fold from over-constraining).  The
parity had no array form at all, so it gets one: a pairwise fold with the same
four rows as the binary `bool_xor` (`t <= a+b`, `t >= a-b`, `t >= b-a`,
`t+a+b <= 2`), which is linear in the array length and needs no enumeration --
the SAT lane's parity clause generation is exponential and capped, this is not.
Writing `t >= a`/`t >= b` instead would be the *disjunction* (it makes
`[true, true]` infeasible, which is how the first draft of this fold failed);
`bool_xor([true, true], b)` now answers `b = false` and `bool_xor([true, true, v],
b)` answers `b = v`.

`fzn_const_verify` grew nine of these (table 39 -> 48; the pre-change binary
answers nine of them UNKNOWN), and `test_canonical_bool_folds` pins the constants,
the empty folds, the two "a constant decides the fold, the variable stays free"
cases, the cancelled-parity case, the binary form, and the whole `-a` solution set
against brute force over random models mixing constants and variables.

### 11.24 A parameter matrix as an element array: routing, not encoding

`array_*_element2d_nonshifted` was routed to its encoder only under the
`array_var_*` names, so the shape MiniZinc writes for a cost table -- `m[i, j]`
with a 2-D *parameter* array -- declined even though the encoder already folds a
fully constant cell array into a single row:

```
array [1..2,1..2] of int: m = array2d(1,2,1,2,[1,2,3,4]);
constraint array_int_element2d_nonshifted(i, j, m, y);
     before: =====UNKNOWN=====
     after:  4 solutions over -a, m[2,2] = 4
```

The encoder needed nothing: the selection rows are the same whether the cells are
variables, constants, or a mixture, so the fix is the three parameter spellings
(`array_int_`, `array_bool_`, `array_float_element2d_nonshifted`) in the
dispatch.  A constant value now pins the index pair (`m[2,1] = 3`, so a constant
`4` is UNSATISFIABLE) and the index sets need not start at 1 (`[2..3, 5..6]`).

Two false leads worth recording.  The first probes used the *printer's* spelling
on input, `array2d(1..2, 1..2, [..])`, which the reader does not accept -- its
literal form is the FlatZinc one, `array2d(l1,u1,l2,u2,[..])`; the solver printed
"cannot be encoded" for what was in fact a malformed argument, and the diagnostic
is about the predicate, not the argument.  The second was a belief that the
parameter *declaration* loses its second extent: it does not, `[1..2,1..2]` sets
it, and the name path resolves through it.

`fzn_const_verify` gained three cases (`elem2d_par_const_ok`, `_bad`,
`elem2d_par_index_only`; table 48 -> 51, the pre-change binary answers all three
UNKNOWN) and `test_parameter_matrix_element` pins the named matrix, the inline
literal with shifted index sets, the constant-value pin and the infeasible
constant, the bool and float matrices, and the whole `(i, j, y)` solution set
against the table over random shapes.

### 11.25 The conjunction row under-counted a repeated element

`array_bool_and(x[], r)` wrote `r >= sum(x) - (n-1)` by subtracting **one per
entry of the linear form** instead of the entry's coefficient.  With distinct
elements every coefficient is 1 and the row is right; with a repeated one the
form carries the multiplicity, so the subtraction under-counted:

```
var bool: x; var bool: r;
constraint x = true;
constraint array_bool_and([x, x], r);
     before: r free -- two solutions, one of them violating r = x
     after:  r = true
```

The row was `r >= x - 1` (vacuous) instead of `r >= 2x - 1`.  `lin_term`
accumulates coefficients for a repeated index, which is what makes the
coefficient the right thing to subtract; the loop that built the row read
`sum.idx[i]` and ignored `sum.coef[i]`.  The disjunction had the same shape of
error (`r <= sum` with unit coefficients) but stayed exact, because its
per-element rows `r >= x_i` already pin the result.

Why no gate caught it: a pure-Boolean model is answered by the SAT lane, whose
clause encoding of `array_bool_and` is exact for repeated elements, so the row
only ever ran when the model had a non-Boolean variable in it, and the generators
that reach the CP lane use distinct variables.  `tools/fzn_bool_diff.py` covered
the 3-argument binary form exhaustively but had no array cases at all; it now
sweeps the canonical array forms (every mix of constants and variables over
arrays of length 0..3, the deprecated aliases, the asserted `array_bool_xor`,
longer parities at 6..10 elements -- which cross the SAT lane's 8-operand cap and
hand the model to the CP fold -- and constant results), 496 -> 1492 models.  It
reports the `[x, x]` case on the pre-change binary.

### 11.26 Every gate drew its array elements from distinct variables

The bug in 11.25 survived because of a property none of the generators had: they
build arrays out of *distinct* variables.  With distinct elements every
coefficient in a linear form is 1, so "subtract one per entry" and "subtract the
coefficient" agree, and a handler that conflates the array length with the number
of distinct variables is invisible.  `tools/fzn_dup_verify.py` closes that
blind spot: eleven families, each with at least one repeated variable inside the
array argument, exhaustive over the free domains, compared as **solution-set
equality** (not a verdict, not a witness) --

`count_e{q,leq,geq,lt,gt,ne}`, `fzn_among`, `array_int_minimum`/`maximum`,
`fzn_sort`, `nvalue`, `all_equal`/`increasing`/`strictly_increasing`,
`global_cardinality`, `fzn_value_precede_int`, `set_card([S, S], k)` (the
cardinality of a multiset of sets: `k = 2|S|`), `fzn_all_disjoint([S, S])` (a set
disjoint from itself is empty) and `int_lin_le` with the same variable twice (the
coefficients add).

It is not a formality: on `1e252ee` -- the tree before 11.20 -- `gen_set_card_dup`
reports four solution-set mismatches, because `set_card([S, S], k)` answered
`k = |S|`.  On the current tree it is 44/0 over any seed, and `test.sh` runs it
next to `fzn_bool_diff.py`.

Two probe mistakes are worth recording, both of which looked like declines and
were not.  `fzn_among` takes its arguments as `(n, xs, S)` -- writing
`among(xs, S, n)` is a type error against the bridge, not a gap -- and `at_most`,
bare `sort`, `fzn_arg_sort` and `fzn_minimum` are not FlatZinc builtin names: the
inventory's spellings (`fzn_sort`, `fzn_value_precede_int`, `array_int_minimum`)
are the ones that exist, and they encode.

### 11.27 The optimal-set gate now runs the new encodings through an objective

`tools/fzn_allopt_verify.py` pins `-a` under an objective by hand: prove z\*,
then re-solve with the objective fixed and enumerate -- so a missing or duplicated
*optimum* fails, which a satisfaction gate cannot see.  It had no case for the
set-array cardinality, the reified counts, the canonical Boolean folds or the
parameter-matrix element, and a wrong objective is the worst failure mode (the
11.20 bug was first seen as a three-element maximisation answering 2 instead of
6).  Five cases were added (11 -> 16):

* `set_card_array` -- `set_card([A, B], k)` maximised.  On `1e252ee` it maximises
  **2 instead of 4** and prints four bogus "optimal" solutions, i.e. the array
  reading through the objective;
* `set_card_reif_ties` -- the reified form with six optima, so the enumeration
  has to survive the reification columns rather than just find z\*;
* `count_dup` -- `count_eq([x, x, y], 1, n)` maximised: positions, not distinct
  variables;
* `bool_xor_ties` -- the canonical parity fold with two optima;
* `param_matrix_element` -- `m[i, j]` over a parameter matrix, maximising the
  cell that is read.

All five are answered correctly now; on `1e252ee` four of them fail (`WRONG=4`),
three by declining and one by returning the wrong optimum.  A sixth case pins the
canonical parity fold with an integer companion variable (six optima, so a
duplicated or dropped optimum fails on the count), because an objective keeps the
model off the SAT lane (§11.28, §11.29); 11 -> 17.

### 11.28 `fail=1` ended the SAT build: the canonical folds never reached the lane

11.23 taught the CP encoders the canonical `bool_and/or/xor(xs, r)` spelling.
The SAT lane (`fz_sat_try`, §12) has its own dispatch, and there the same names
never arrived: its *binary* handler -- `bool_and`/`bool_or`/`bool_xor` with three
arguments -- tested the name alone and failed a two-argument call:

```c
if(!strcmp(p,"bool_and")||!strcmp(p,"bool_or")||!strcmp(p,"bool_xor")){
    if(c->nargs<3){fail=1;break;}                 /* but 2 args is the array form */
```

With two arguments that is the canonical array form, and `fail=1` abandons the
whole CNF build, so the array case further down the dispatch was never reached:
the lane was dead for every pure-Boolean model that used the canonical spelling
and `fz_cp_try` answered instead.  Nothing was ever *wrong* -- CP has the exact
fold (11.23), which is why every satisfaction gate stayed green -- what was lost
was the lane.  The CP fold is linear, its *search* is not, and under `-a` that
search runs into the node cap:

| `bool_xor(xs, b)`, `b = true` | before (`b58ebfd`) | after |
| --- | --- | --- |
| k = 10 | 512 blocks, CP fold (`intVariables=20`) | 512 blocks, `intVariables=11` |
| k = 12 | 2048 blocks, CP | 2048 blocks, `intVariables=13` |
| k = 13 | 4096 blocks, CP | 4096 blocks, `intVariables=14` |
| k = 14 | **0 blocks, `=====UNKNOWN=====`**, ~45 s | 8192 blocks, 0.11 s |
| k = 16 | **0 blocks, `=====UNKNOWN=====`** | 32768 blocks, 0.74 s |
| k = 18 | -- | 131072 blocks, 7.9 s |

(pre-fix stderr: `search truncated after 200000 nodes (node limit 200000, time
limit 0 ms): no proven verdict`.)  The boundary is the CP node budget, not the
model: k = 13 squeaks through, k = 14 does not.  `%%mzn-stat: intVariables` names
the lane -- the SAT lane encodes exactly the model's own variables (`k + 1`), the
CP fold one auxiliary column per element (`2k`).

The fix is two lines plus the encoding: the binary handler is guarded with
`&& c->nargs>=3`, the array case accepts the canonical names as well as the
deprecated `array_bool_*` aliases, and the parity fold gets a linear CNF -- one
fresh auxiliary per operand, `t = prev xor xs[i]` through the same four rows as
the binary `bool_xor` (`satc_conn2`), then a single `satc_rel2` to the result --
so it needs no enumeration and is not subject to `SATC_XORCAP`.  The asserted
one-argument `array_bool_xor(xs)` keeps its enumeration and its cap (past the cap
the lane declines and CP answers; k = 14 there was already 8192 blocks).

The chain is fed by *streaming* the parsed array rather than staging the operands
in the lane's clause buffer (`SATC_MAXLIT` = 256), so the three-fold family's
operand count is no longer the clause limit: parities of 300 and 1000 operands
answer in 3-4 ms each, and the two extremes are exact (299 of 300 pinned true
with `b = true` is SAT, 300 of 300 is UNSATISFIABLE; likewise 999/1000).  Before
that, 257+ operands fell to the CP fold, where a node costs ~50 ms: `-a -n 10`
needed 5.7 s just to reach the tenth node, and with the default 200 000-node cap
the run looked hung -- a spread of a few minutes with no verdict rather than a
decline.

The degenerate folds keep the FlatZinc semantics and are checked on both lanes:
`bool_xor([], b)` is `b = false` (`satc_rel2(bb, false)`), `bool_and([], b)` is
`b = true`, `bool_or([], b)` is `b = false`, `bool_xor([v], b)` is `b = v`, and
`bool_xor([], b)` together with `b = true` is UNSATISFIABLE -- not UNKNOWN.

The gate is `tools/fzn_sat_lane_verify.py` (28 cases in `test.sh`: 25
brute-forced plus three count/lane pins for the 300- and 1000-operand models
above, which are too large to enumerate): the parity folds k = 10..14, the free-result parity, the pinned
`bool_and`/`bool_or` folds in both polarities, a constant result for each of the
three names (the non-reified side of `satc_rel2`), repeated operands and constant
*elements* inside the parity array (the chain feeding the same literal twice),
the empty and single-operand folds, and a parity with a non-Boolean companion
variable so the CP lane keeps its own case.  It also requires the lane itself:
`intVariables` must equal the model's variable count, so a decline to CP fails
even where CP gets the right answer.  Discriminating: on `b58ebfd` it reports 13
wrong (`parity_xor_10..14`, `xor_free_4`, `xor_const_true`, `xor_repeat_pair`,
`xor_repeat_then_var`, `xor_constant_elements` and the three large-parity pins
answered through the CP fold, with `parity_xor_14` still 0 blocks / UNKNOWN after
51 s); the fixed binary passes all 28 in 0.7 s, and clean under ASan+UBSan.
`tools/fzn_bool_diff.py` gains the twelve-operand parity (1492 -> 1498 models).

### 11.29 A parity next to an integer variable is still exponential

11.28 fixed the canonical folds for pure-Boolean models.  The SAT lane's contract
is "all decision variables Boolean" (§12), so one integer variable is enough to
send the same parity back to the CP fold -- and there the chain of linear rows
propagates from one end only, so the search grows by roughly a factor of two per
operand:

| `bool_xor(xs, true)` + `var 0..1: k; k = 1;` | nodes under `-a` | result |
| --- | --- | --- |
| k = 10 | 13 311 | 512 models |
| k = 11 | 28 671 | 1024 models |
| k = 12 | 61 439 | 2048 models, 3.3 s |
| k = 13 | 100 000 (cap) | **declines**, 0 blocks |
| k = 14 | 200 000 (cap) | **declines**, 0 blocks, 43 s |
| k = 16 | -- | no model found in 300 s; `-t 3000` declines after 17 156 nodes |

Nothing is wrong here: the decline is explicit (`=====UNKNOWN=====` plus
`search truncated after … nodes`, no `==========`, no block that would pretend
the enumeration is complete), and `-n`/`-t` bound it -- `-a -n 2000` answers
UNKNOWN in 0.13 s.  What it is, is a capability gap: the same parity as a
pure-Boolean model answers in 0.11 s (11.28).  The contract is why: the lane
declines as soon as one variable is not Boolean, and the CP fold is a linear
encoding with weak propagation, not a parity propagator.

`tools/fzn_unknown_pins.py` gains `parity_mixed_14_nodecap` (a `-a`-only case
with `-n 2000`, so the pin runs in 0.2 s) to keep it that way: a truncated
enumeration of the parity must stay UNKNOWN rather than be rounded up into a
complete verdict, which is the failure mode a "just print what you have" change
would introduce.  The pin tool itself now accepts per-case options and a mode
restriction for cases whose single-solve answer is cheap and correct while only
the enumeration must decline.

A real fix needs one of two things, neither of which is an encoding change: a
parity propagator (count the assigned trues; the last unassigned operand is
forced) to replace the chain in the CP lane, or extracting the pure-Boolean
sub-problem and handing it to the SAT lane -- which means giving the lane a
mixed-integer interface it deliberately does not have.  Both are listed in
docs/ROADMAP.md rather than attempted here.

### 11.30 A truncated enumeration is not a silent one

`-a` + a limit has three possible endings: all models then `==========`, no model
then `=====UNSATISFIABLE=====`, or a search that stopped early.  The third was
half-implemented -- `fz_print_solution` printed `=====UNKNOWN=====` only when
`num_solutions == 0`:

```
$ ./fznsolve -a -n 5 parity20.fzn        # bool_xor(xs, b), b = true, 20 operands
xs = array1d(1..20, [... b = true;
----------                       (5 blocks, then nothing: no ========== and no
                                  =====UNKNOWN===== either)
$ ./fznsolve -a -n 200 mixed_parity7.fzn
=====UNKNOWN=====                (0 blocks: the same truncation, with a verdict)
```

so a driver got a partial model set with no line saying it was partial.  The
same gap covered the CP lane (`-a -n 500` on 8-queens stops at 24 of 92 models
and ended silently).  Now every incomplete enumeration ends with
`=====UNKNOWN=====`, and only a complete one prints `==========`.

The *reason* was wrong as well, for the SAT lane's `-a` budget path: it set
status 2, which the CLI reports as

```
fznsolve: no lane could certify a verdict for this model (an unsupported form,
or values outside the exact range): no verdict
```

-- a false diagnosis for a model that lane had just answered five times over
(the model is neither unsupported nor out of range; the *limit* stopped it).
Status 4 is "a search limit truncated the search", so the CLI now says
`search truncated after 5 nodes (node limit 5, time limit 0 ms): no proven
verdict`, exactly like the CP and MIP lanes.  The separate decline path -- a
CDCL model that does not re-check against its own clause set -- prints its own
sentence instead of borrowing the generic line.

The same rule matters most under an objective, where a partial stream is a
partial set of *optima*: `sum(x) = 5` maximising `x[1]` has 126 optima, and
`-a -n 500` prints 39 of them -- with `=====UNKNOWN=====` and no `==========`,
where before the fix the stream simply stopped.

Gate: `tools/fzn_truncation_verify.py` (7 cases in `test.sh`) runs both lanes
into both limits and checks four things per run: the model count, the
`=====UNKNOWN=====` line, the absence of `==========`, and that stderr names a
limit and never the "no lane" fallback.  The `-a` cases are the SAT lane with
`-n 5` (exactly 5 blocks) and `-t 200` (an unpredictable count, so a range), the
CP lane with `-a -n 500` on 8-queens (24 of 92 models) and the objective case
above (39 of 126 optima), and single-solve truncation on both lanes (PHP(6,5)
under `-n 5`, 20-queens under `-n 10`).  It then fuzzes the invariant itself --
48 seeded `-a` runs over five families (pure-Boolean parity, parity with an
integer companion, n-queens, knapsack under an objective, set cardinality,
pigeonhole as `bool_clause`) with random `-n`/`-t`/no limit, requiring that every
run ends with **exactly one** verdict line and that it is the last one.  Six of
the 55 checks fail on `b58ebfd`: the SAT `-a` cases (no verdict line *and* the
generic diagnosis), both hand-written partial streams, and two fuzzed runs that
end on a bare `----------`.

### 11.31 The fold must answer the same on both lanes

`bool_and/or/xor(xs, r)` has two encodings in this bridge: the SAT lane's clause
chain (11.28) and the CP/MIP fold rows (11.23, 11.25). Which one answers depends
on something the model's *author* never chose -- whether the model happens to
mention a single integer variable. That is how the 11.25 row bug survived: the
conjunction row under-counted a repeated element, and every gate that fed the
rows a repeated element also handed the SAT lane a pure-Boolean model, so the row
never ran. A gate over "the folds" that only ever exercises one lane is half a
gate.

`tools/fzn_fold_lane_verify.py` builds each random model **three times from the
same fold**: pure Boolean (the SAT lane answers), the same fold plus an integer
companion variable with a small interval constraint (the SAT lane declines, so the
rows answer), and the same fold plus a *continuous* companion (`var 0.0..1.0: t;
constraint t = 0.5;`, not an output variable) for the LP/MIP lane. Every run is compared against the same brute force over
`(xs, b)` / `(xs, b, c)`, and `%%mzn-stat: intVariables` must show the *expected*
lane for each variant -- if a routing change made both variants use one lane, the
other encoding would silently stop being covered, which is the failure mode this
whole section is about. Operand counts run 0..4 with constants, repeated variable
references and mixed element kinds.

The asserted one-argument `array_bool_xor(xs)` gets the same treatment as a
sweep over k = 1..13: it is enumerated on the SAT lane up to `SATC_XORCAP` (8)
operands and past the cap by the CP parity row or the rows, so the sweep pins
every encoding *and* the boundary (2^(k-1) models on every leg, and
`intVariables` equal to k exactly when the clause enumeration answered).  The
past-cap legs, and what changed there in 11.32, are described in 11.32.

380 checks (120 models x 3 lanes + the 18 asserted-parity checks described in
11.32) in 1.2 s, `OK=380 WRONG=0`; 11.33 grows the tool to 419 by adding the
AND/OR enumeration legs and the binary spellings. Discriminating: on
`de1a2e7` -- the tree just before the 11.25 fix, which does have the canonical
encoder -- it reports 9 wrong out of the first 11 models, e.g.
`bool_and([x1, x1, x1, x1])` printing six models where four exist (the extra two
are `b = false`, which a conjunction of all-true operands cannot have), and the
SAT-lane variants of the canonical spelling declining to the rows at all.

### 11.32 Enumeration of mixed Boolean models: two bugs, one behind the other

11.29 ends with a mixed parity that needs about `2^k` nodes and declines under
`-a` past 13 operands, and 11.31 with the fold rows as the encoding that answers
it.  Taking that apart found two independent defects, and the second was hidden
behind the first.

**The `-a` completeness gate refused every model that declares a `var bool`.**
Before the CP engine enumerates, it checks that every declared variable is
finitely bounded (`if(!decl->has_lo || !decl->has_hi) return 0;`), because an
enumeration over an unbounded domain cannot be proven complete.  A `var bool`
carries no explicit bound in the declaration: the reader records its 0..1 domain
in its own `has_bound[]` array (fzn.c, the set-membership loop), not in
`decl->has_lo/has_hi` -- while the CP engine's own domain materialisation
intersects every bool cell with 0..1 a few lines below the gate.  So the gate
refused *any* model with a bool in it, and every mixed Boolean model was
enumerated by the MIP all-solutions catalog instead.  Only `FZ_K_BOOL` is now
exempt: a bool is bounded by construction.

**The CP builder had no parity encoding.**  With the gate open, `array_bool_xor`
still fell through to the row encoder, so the model went back to the MIP catalog.
`CPK_PARITY` is a record `terms[0] <-> XOR(terms[1..n))` with (a) the result
forced when every operand is fixed and the branch cut on disagreement, (b) the
single free operand forced when the result is fixed, (c) operand domains narrowed
to `0..1`, plus a `cp_verify` case (a kind missing from the verify switch is
silently satisfied -- 11.20) and builder cases for all three spellings
(`bool_xor(xs, r)`, `bool_xor(x, y, r)`, asserted `array_bool_xor(xs)`).

Measured with both changes in place (`-s -a`, same model sets as before -- every
gate below compares against brute force):

| model                                   | before                        | after               |
|-----------------------------------------|-------------------------------|---------------------|
| `array_bool_and(xs, b)` + companion, k=12 | 53 248 models, 7.11 s, 114 687 nodes | 53 248, 0.23 s, 61 439 nodes |
| asserted parity + companion, k=12        | 26 624 models, 4.54 s, 100 123 nodes | 26 624, 0.12 s, 34 815 nodes |
| asserted parity + companion, k=13        | 50 432 of 57 344, then `=====UNKNOWN=====` at the 200 000-node cap (56.8 s) | 57 344, complete, 0.27 s |
| asserted parity + companion, k=14        | truncated (>90 s)             | 122 880, complete, 1.29 s   |
| asserted parity, no companion, k=15      | 8.4 s at k=14, ~4x per operand | 16 384 models, 0.20 s, 65 535 nodes |

Without a companion the node count is now exactly `2^(k+1)-1` for k = 12..15, and
the time grows linearly with the model count (2048 / 0.04 s, 4096 / 0.05 s,
8192 / 0.09 s, 16384 / 0.20 s): one branch per enumerated model, which is the
minimum a complete enumeration can do.  The 11.29 growth is gone because it was
never a propagation problem -- it was the MIP catalog's.

A method note worth keeping: measuring the parity row *alone* makes it look
inert.  It is built, it propagates, and every `-a` run comes out bit-identical to
the previous build -- because the gate above was refusing those models for an
unrelated reason, so the rows lane answered both times.  The lane was established
with a debug build (`fz_cp_try_body` returning 0 with a print after it, then 1),
not inferred from identical output; two "identical" measurements in a row are a
reason to check which code ran, not a result.

The remaining limit is the same 200 000-node cap against the model count: with a
free companion at k=16 the enumeration prints 161 898 blocks and stops with
`=====UNKNOWN=====` and `search truncated after 200000 nodes ... no proven
verdict` -- never `==========` (11.30, `tools/fzn_truncation_verify.py`, whose
`cp_all_mixed_parity` case now expects a partial stream where it used to expect
none, because the CP lane used to decline this model).

Pinned by `tools/fzn_fold_lane_verify.py`:

* `past_cap_enumeration()` -- mixed parity at k = 12 and 13, exact solution set
  and completion marker.  Discriminating: on `a2bafcd` it reports
  `mixed parity k=13 solution set differs: printed=50432 want=57344;
  marker=====UNKNOWN=====`.
* `asserted_sweep()` now runs k = 1..13: below `SATC_XORCAP` the plain Boolean
  model must be answered by the clause enumeration (`intVariables == k`), past it
  the plain model is the CP parity row's job (set equality), and past it the same
  parity plus a continuous companion (`t = 0.5`) is a route neither the SAT lane
  nor the CP engine can take, so the fold rows must enumerate that leg.  Without
  the last leg, a regression that let the CP row answer everything would silently
  stop covering the rows encoding -- the failure mode 11.31 exists for.

380 checks in 1.2 s, `OK=380 WRONG=0` at the time; 11.33 adds the AND/OR legs
and the binary spellings on top of these (419 in all).

The same distinction had to be carried into `tools/fzn_unknown_pins.py`.  Its
`parity_mixed_14_nodecap` case pinned "UNKNOWN and no blocks" for a model the CP
lane could not take at all; the CP engine now enumerates it, so `-n 2000` stops it
part way -- models, then UNKNOWN, with the limit named on stderr.  `classify()`
accepts blocks next to UNKNOWN exactly when the run was an `-a` enumeration *and*
stderr names the limit (the 11.30 rule), and still rejects them for a single-solve
UNKNOWN or a model that could not be encoded.  73/0 on both builds: the relaxation
does not license anything the old build was doing wrong.

### 11.33 The rest of the fold family, in every spelling

11.32 opened the CP engine's `-a` gate to models that declare a `var bool` and
gave parity an encoding.  That left an asymmetry visible in one measurement: at
k = 12 with an integer companion, `-s -a` took 0.33 s for `array_bool_and(xs, b)`
and 0.24 s for `bool_xor(xs, b)` -- and 7.8 to 10 s for everything else in the
same family, at 114 687 nodes instead of 61 439:

| spelling | before | after |
|---|---|---|
| `array_bool_and(xs, b)` | 0.33 s, 61 439 nodes | unchanged |
| `bool_and(xs, b)` (canonical) | 9.98 s, 114 687 nodes | 0.27 s, 61 439 |
| `array_bool_or(xs, b)` | 8.72 s, 114 687 nodes | 0.29 s, 61 439 |
| `bool_or(xs, b)` (canonical) | 7.81 s, 114 687 nodes | 0.23 s, 61 439 |
| `bool_and(xs[1], xs[2], b)` (binary) | 8.90 s, 114 687 nodes | 0.22 s, 61 439 |
| `bool_or(xs[1], xs[2], b)` (binary) | 8.26 s, 114 687 nodes | 0.24 s, 61 439 |

The 114 687-node figure is the MIP all-solutions catalog; 61 439 is one branch per
enumerated model.  The CP builder had an encoder for exactly one of the six
spellings -- `array_bool_and`, the deprecated alias -- so the canonical name of
the same constraint, both spellings of OR, and every binary form fell through to
the row encoder.  One branch now covers the family:

* `bool_and` / `array_bool_and` produce a `CPK_AND` record (`cp_prop_and`, 11.23);
* `bool_or` / `array_bool_or` produce a new `CPK_OR` record with `cp_prop_or`, the
  dual of `cp_prop_and`: a fixed-1 operand forces the result to 1, a result fixed
  to 0 forces every operand to 0, and a result fixed to 1 with all other operands
  fixed to 0 forces the last one.  Terms with an affine offset are never forced,
  and `cp_verify` checks the kind (11.20: a kind missing from the verify switch is
  silently satisfied);
* the binary form (`bool_and(x, y, r)`, `bool_or(x, y, r)`) is the same record
  with two operands.

An empty operand list is still declined (`narr < 1`), so `array_bool_and([])` and
`bool_or([])` keep the rows lane, which already answers them; and a non-Boolean or
non-enumerable operand still fails `cp_term_from_lin` and falls back, never
approximates.

Model sets are unchanged -- the probe compares every one of these spellings against
the previous build on the same models (SAT counts, UNSAT verdicts, repeated
references, constant operands, `true`/`false` literals, mixed and/or combos) and
the gate below compares against brute force.

Pinned by `tools/fzn_fold_lane_verify.py`, which is now 419 checks:

* `past_cap_enumeration()` adds `bool_and`, `array_bool_or` and `bool_or` at
  k = 13 next to the parity sizes: 114 688 models each, exact set and a completion
  marker.  Discriminating: on `4099638` (the tree before this section) the three
  report `solution set differs: printed=83617 want=114688; marker=====UNKNOWN=====`
  -- the MIP catalog stopping at the 200 000-node cap;
* `binary_spellings()` sweeps `bool_and/or/xor(x, y, r)` on all three lanes
  against brute force, including `(x, x)` and constant operands, because the
  binary form is a different parser branch in the CP builder and a different
  clause shape in the SAT lane;
* the 120-model randomised loop keeps covering the two-argument array spellings
  on all three lanes; its CP leg now exercises `cp_prop_or` instead of the rows;
* `optimization_legs()` adds the objective forms described below.

Two further legs cover the same folds under an objective, because a non-linear
record also flips *optimization* onto the CP engine's branch-and-bound: `solve
maximize b`, `solve maximize c` and `solve minimize c` at k = 3, 4 for the array
and binary spellings, on a CP lane and a continuous lane, with the optimal set
from brute force.  A fold record that mis-stated the optimum, or an `-a` optimum
enumeration that printed a non-optimal model, fails there.

479 checks in 13 s, `OK=479 WRONG=0`.

### 11.34 A Boolean row is cheap; an integer row is not (2026-11-25)

The fold family of §11.33 covers `bool_and/or/xor` over arrays and pairs.  This
section is the rest of the Boolean vocabulary a mixed model reaches for --
`bool_not`, `bool2int`, `bool_clause_reif`, and the six scalar relations in both
their asserted and reified spellings -- with an integer companion so the model
cannot take the pure-SAT lane:

    array [1..k] of var bool: xs :: output_array([1..k]);
    var bool: b :: output_var;
    var 0..k: c :: output_var;
    constraint <one Boolean constraint>;
    constraint int_le(c, k);
    solve satisfy;

`-s -a`, k = 12, before (`4099638`, i.e. the tree of §11.32-11.33) and after.
The model counts are identical throughout; only the lane changes.

| constraint | before | after |
|---|---|---|
| `bool_not(xs[1], b)` | 7.81 s (114 687 nodes) | **0.22 s** (61 439) |
| `bool2int(xs[1], c)` | 4.45 s (32 767) | **0.05 s** (16 383) |
| `bool_clause_reif([xs[1]], [xs[2]], b)` | 7.62 s (106 501) | **0.22 s** (61 439) |
| `bool_le(xs[1], xs[2])` | 41.74 s (159 745) | **0.38 s** (92 159) |
| `bool_eq(xs[1], xs[2])` | 7.43 s (106 499) | **0.21 s** (61 439) |
| `bool_le_reif(xs[1], xs[2], b)` | 0.24 s | 0.23 s (already CP) |
| `int_le(xs[1], xs[2])` -- control | 40.56 s | 42.27 s (**unchanged**) |
| `int_le_reif(xs[1], xs[2], b)` -- control | 0.22 s | 0.22 s |

Three changes, and the controls say what they are scoped to.

* **Marking.**  The CP builder already encoded `bool_not`, `bool2int` and the six
  scalar Boolean relations, but did not mark them `motivating`, so a model whose
  only structure was one of those rows stayed on the MIP all-solutions catalog.
  `motivating=1` moves an enumeration that visits one catalog node per model onto
  the CP engine, which reaches the same models in a binary branch tree -- the node
  counts halve exactly as they did for the fold family.
* **`bool_clause_reif` had no CP branch at all.**  `r <-> (v pos  or  not v neg)`
  linearises as

      sum(pos) - sum(neg) >= 1 - |neg|      with r = 1, or r = 0 for the negation

  so it is one `CPK_REIF` record with a `Lin` and a reified term, reusing
  `cp_prop_reif` and `cp_verify` unchanged.  The result argument may arrive as
  `1 - x` (MiniZinc negates reifications of negated clauses), which
  `cp_term_from_lin` reports as `-2`; the builder then flips the relation code
  (`rel 2` normally, `rel 3` for the flipped form) instead of declining.  53 248
  models at k = 12, 61 439 nodes -- one branch per model, the same count as
  `array_bool_element` and `int_eq_reif`.
* **Integer relations are deliberately left alone.**  `int_le` is not a 0/1 row:
  the CP engine holds a `Lin` over general integer variables and legitimately does
  not beat the LP/MIP catalog for the plain assertion, so `int_le(xs[1], xs[2])`
  is still 42 s and `int_le_reif` still runs on its own CP branch.  Marking it
  would have been a regression dressed as a speed-up, and the control line in the
  table exists to catch that.

**The bug the probe found on the way.**  Writing the differential probe, a model
with `bool_le(xs[1], xs[2], b)` -- three arguments to a two-argument predicate --
printed *both* `b = false` and `b = true` for `xs = [false, false]`, where
`x1 <= x2` holds and the reification forces `b = 1`.  The CP and row lanes read
`c->nargs < 2`, encoded the assertion from the first two arguments, and dropped the
third; the SAT lane read three arguments as the reified form.  One model therefore
meant two different things depending on which lane answered it, and on the mixed
lanes the dropped argument could only show up as extra models under a `==========`
marker -- a wrong verdict, not an `UNKNOWN`.

The reader now normalises a three-argument `bool_eq/ne/le/lt/ge/gt` and
`int_eq/...` to the `_reif` name (the reading the SAT lane always had), and every
lane checks the arity exactly: two arguments for the bare name, three for `_reif`.
A model with 1, 4, or two arguments to `_reif` is refused with
`constraint "bool_le" cannot be encoded exactly by any lane` and
`=====UNKNOWN=====`, printing no model -- the malformed-arity case is the one shape
where guessing an arity is indistinguishable from dropping a constraint.

Gate: `boolean_relations()` in `tools/fzn_fold_lane_verify.py`.  It pins spelling
equivalence (`bool_le(x, y, r)` and `bool_le_reif(x, y, r)` must print the same set
on all three lanes, six relations x three lanes), the four malformed-arity refusals
(no model, `UNKNOWN`, constraint named on stderr), and k = 13 completions for
`bool_not`, a reified clause and `bool_le`, where `4099638` stops at the 200 000
node cap with 83 617 / 91 806 / 87 712 of 114 688 / 114 688 / 172 032 models.
`OK=512 WRONG=0` on this tree, `OK=187 WRONG=25` on `4099638`.

### 11.35 The argument count comes from the declarations, not from the handler (2026-11-25)

§11.34 ended with a reader bug found by a differential probe: `bool_le(x, y, r)`,
three arguments to a two-argument predicate, was the reified relation on the SAT
lane and the plain assertion on the CP and row lanes.  The cause was not that one
branch: *every* handler in the bridge tested `nargs < expected` before reading its
arguments, so an argument no handler read was dropped without a word.  A sweep over
38 predicates with one extra argument appended found 24 that answered anyway, under
a `==========` marker:

| constraint | what it answered |
|---|---|
| `int_abs(xs[1], k, true)` | the models of `int_abs(xs[1], k)` |
| `int_lin_eq_reif(as, xs, k, r, true)` | the models of the four-argument form |
| `array_int_element(k, [1, 2], k, true)` | the models of the three-argument form |
| `set_in(xs[1], 1..2, true)` | the models of `set_in(xs[1], 1..2)` |
| `fzn_all_different_int([xs[1], xs[2]], true)` | the models of the one-argument form |

Each of those is a verdict about a model that is not the model on disk, under a
completion marker.

**The fix is a table, not a sweep of 134 guard sites.**  Guessing an arity from the
code is what produced the bug, so the arities are read from the declarations:
`tools/gen_fz_arity.py` reads `share/minizinc/std/flatzinc_builtins.mzn` from
`MiniZinc/libminizinc` and writes `src/fz_arity.inc` -- the 96 names of the FlatZinc
builtin vocabulary that this bridge handles -- and the reader compares the parsed
argument count with it.  A mismatch declines the model whole:

    flatzinc: constraint "int_abs(xs[1], k, true)" has 3 arguments, but int_abs takes 2 -- no verdict

**Why only that one file, and not the whole stdlib.**  A first version of the
generator took every `predicate` declaration under `share/minizinc/std` (740 files,
801 names, 246 names of interest) and `fzn_globals_verify` immediately failed with
60 new `UNKNOWN`s.  The reason is worth recording, because it is a trap for any
name-keyed table: the `fzn_*` globals carry different meanings in different solver
generations.  `fzn_at_most1` is declared in the current library as at-most-one over
*an array of sets*, one argument (`share/minizinc/std/fzn_at_most1.mzn`), and the
Gecode generation this bridge implements spells at-most-one over a *Boolean array
with a value*, two arguments.  `fzn_span` is four arguments of optional types there
and three integers here.  A table built from the library therefore refused working
models -- and answering that with a name-prefix rule (`fzn_` stripped and looked up
again, `gecode_` not) made it worse, because `fzn_at_most1` then picked up the
*set* form's arity.

`flatzinc_builtins.mzn` does not have that problem: it is the FlatZinc builtin
vocabulary, the predicates MiniZinc emits for any solver, one stable signature per
name.  Everything else keeps the old behaviour and is listed by the gate: the
globals (`all_different`, `at_most1`, `span`), the `fzn_*`/`gecode_*`/`ortools_*`
alias families, `*_imp`, `bool_lin_ne`, and `bool_ge`/`bool_gt` (MiniZinc rewrites
`x >= y` to `bool_le(y, x)`, so those names are this bridge's own).  A guessed entry
for any of them would be the same mistake in a new place.

Two smaller decisions:

* **Every declared arity is allowed**, because a name can be declared more than once
  in the builtins file (`int_lin_eq` style overloads are not present, but
  `bool_and`/`bool_or`/`bool_xor` are declared binary and this bridge also accepts
  the deprecated array spelling under the canonical name, §11.33).  The table can
  only refuse counts that nothing declares, so it cannot turn a model MiniZinc emits
  into `UNKNOWN`.
* **The three-argument relation spelling stays a tolerance** (§11.34): it is
  normalised to `_reif` *before* the arity check, so `int_eq(x, y, r)` is the
  reified relation on every lane rather than a call that dropped `r`.

Gate: `tools/fzn_arity_verify.py`.  52 checks over 27 predicates: the well-formed
model is answered, and the same model with an argument added -- or dropped, where
the shorter count is itself declared -- is `=====UNKNOWN=====` with no model block,
the predicate named and the counts on stderr.  A tolerated-spelling leg compares each
three-argument relation with its `_reif` form on every lane (18 checks), and the
unchecked names are printed in the summary so the gap stays visible.  `OK=69
WRONG=0` on this tree, `OK=6 WRONG=63` on `4099638`.  The one gate leg that had to
change with it is the malformed-arity leg of §11.34's `boolean_relations()`, which
asserted the older `cannot be encoded` wording; it now accepts any message that
names the constraint.

### 11.36 A declaration can answer, or it can decline -- never neither (2026-11-25)

`fz_read` returning nonzero makes the CLI exit 1 with
`cannot read <file>: malformed model or a declaration the reader does not support
(no verdict)`.  That line is honest about *what happened*, but an exit status with no
verdict is exactly what a MiniZinc driver cannot distinguish from a crash -- the same
gap §11.30 closed for truncated enumeration and the set-declaration pin closed for
`var set of 1..4`.  Two declaration shapes were still in it.

**An empty domain is a verdict: unsatisfiable.**  `var 5..1: x` (and the array, the
parameter, and the float form) aborted the read.  But nothing about it is malformed:
a declaration with no admissible value makes the model unsatisfiable whatever the
constraints say, which is a *stronger* answer than `UNKNOWN`, not a weaker one.  The
reader now records the empty domain and `fz_solve` answers:

    flatzinc: a declaration has an empty domain: unsatisfiable
    =====UNSATISFIABLE=====

with no model block, exit status 0, and a zero exhaustion stamp (`nodes=0`,
`node_limit=0`) so the certificate lane's `check_exhaustion` sees "no search was
needed" rather than a truncated one -- an exhausted search that visited nothing is
exactly what an unsatisfiable-by-declaration model is.

**An optional variable is not representable: unknown.**  `var opt 0..3: x`, an array
of them, and `opt int: p = 3;` were worse than misplaced: the first two killed the
read, and the third was *silently dropped* -- the declaration fell through the
keyword dispatch, so the model was answered as though the parameter were not there.
MiniZinc represents an optional value as a value plus an "absent" flag; no lane here
can, so the reader records `has_opt_decl` and `fz_solve` declines with
``an optional variable (`var opt`) is outside this bridge's representation``.

The split between those two is the point: an empty domain is *representable* (no
value satisfies it, so the answer follows from the declarations), an optional
variable is not (its absent state has no integer encoding).  Answering the first
`UNKNOWN` would be timid; answering the second `UNSATISFIABLE` would be wrong.

**Junk after a declaration is not skipped either.**  `var 1..2..3: z` kept the
domain `1..2`, dropped the `..3` and answered a model whose domain the file never
declared: the reader looked for a `;` after a declaration and, when it found
something else, simply continued, so the leftovers were consumed by the generic
"unknown item" skip (which exists for constructs like `predicate` declarations that
this bridge ignores on purpose).  A declaration now has to end with `;`; anything else
rejects the file, and `fz_leak_test`'s accept/reject table covers both the junk suffix
and a missing `;` at end of file.

One neighbouring behaviour was left alone deliberately, and is recorded here so it is
not mistaken for the same bug: a file that has declarations but no solve item is read
as `solve satisfy` (`fz_read`, "no solve item is read as `solve satisfy`"), so
`var 0..3: x :: output_var;` enumerates four models.  A file with *nothing* in it
still declines (§11.16).  That is a documented choice about an input no compiler
produces, not a dropped item.

Gates: `test_empty_domain_is_unsatisfiable` and the junk-suffix legs of
`test_unreadable_model_is_not_silent` in `tools/fzn_semantics_test.py` -- seven
declaration shapes (scalar, array, parameter, float, negative, beside a satisfiable
variable, under an objective) x single and `-a`, each requiring exit 0, an
`UNSATISFIABLE` verdict, no model block and the reason on stderr, plus a one-value
domain control that must still be solved; and three `opt` pins in
`tools/fzn_unknown_pins.py` (scalar, array, parameter), requiring `UNKNOWN`, no model
and a reason.  Both are discriminating: on `4099638` the empty-domain test reports
`scalar: exited 1 instead of answering`, and the three `opt` pins report
`exit 1 with no verdict` (the two `var opt` forms) and `printed 4 solution block(s)
for an unsupported feature` (the parameter form).

### 11.37 An element subscripts with the array's index set, not with a constant (2026-11-25)

`array_var_int_element(i, x, c)` means `c = x[i]`, and `i` ranges over *`x`'s* index
set.  Both encoders instead carried a constant offset -- `1` for the plain forms, `0`
for the `_nonshifted` ones -- and never looked at the array argument's declaration.
For the two commonest shapes that is invisible (`array [1..3]` with the plain form,
`array [0..2]` with `_nonshifted`), which is why it survived: the tests were shaped
like the bug.  Every other combination answered a *shifted* model.

With `array [1..3] of var 1..3: x` fixed to `[2,3,1]`:

    array_var_int_element_nonshifted(i, x, c)   answered  i=1,c=3  i=2,c=1
                                                truth     i=1,c=2  i=2,c=3  i=3,c=1

-- off by one *and* missing a model, because the subscript `i - 0` ran off the end of
the array for `i=3`.  Over `array [2..4]` the plain form answered `(2,3),(3,1)` where
the truth is `(2,2),(3,3),(4,1)`, and the parameter form `array_int_element(i, p, c)`
answered `(2,8),(3,9)` for `p=[7,8,9]`.  A pure-Boolean model (`array_var_bool_element`
over `array [0..1]`) reached the same defect through the CP lane, which holds its own
copy of the constant: one model, `i=1`, where the truth has two.

The subscript is `i - index_lo(array)`, and `index_lo` comes from the declaration.
`fz_array_arg_lo` resolves a bare array-identifier argument (`fz.c`'s
`find_decl_scalar`) and returns the declared lower bound; an inline literal is `1..n`
by FlatZinc convention, and anything that is not a bare name (a nested call, a
`[...]` literal) keeps the convention.  Both lanes -- the row encoder in `src/fzn.c`
and the CP encoder in `src/fz_cp.inc` -- now build the offset from that value, so
`_nonshifted` is right on `[0..2]`, `[1..3]` and `[2..4]`, and the `gecode_*_element`
forms are untouched because they carry the offset as an explicit argument.

What the plain forms do over a non-1-based array is the other half of the fix.  The
plain `array_*_element` builtins are specified for a 1-based array -- that is exactly
why the `_nonshifted` spellings exist, "with MiniZinc index set" (`array_var_int_element`
in `flatzinc_builtins.mzn` has no index-set parameter at all) -- and MiniZinc emits a
re-indexed alias when it needs to.  So a plain form over `array [2..4]` is not a model
this bridge has to accept by position: encoding it as `i - 1` would answer the shifted
model that was the bug.  It declines instead, naming the predicate, the declaration and
the lower bound, and the model answers `=====UNKNOWN=====`:

    flatzinc: array_var_int_element needs a 1-based array, but "x" is indexed from 0
    (use the _nonshifted form): no verdict

That is the same rule the rest of the bridge follows: one model means one thing on
every lane, and a shape that has no exact encoding declines instead of answering a
different model.  Nothing MiniZinc or Gecode emits is lost: their plain-form arrays are
1-based.

Gate: `test_element_uses_the_declared_index_set` in `tools/fzn_semantics_test.py` --
four index sets (`1..3`, `0..2`, `2..4`, `7..9`) x `array_var_int_element` and
`array_int_element` (plain and `_nonshifted`) x three lanes' array element
(`array_var_bool_element` over `1..2`, `0..1`, `2..3`), each enumerated with `-s -a`
against the exact model set, plus the decline cases (exit 0, `UNKNOWN`, no model block,
predicate named on stderr) and a literal-array control that must stay 1-based.  It is
discriminating: on `c428c87` it reports

    array_var_int_element_nonshifted over array [1..3] gave [(1, '3'), (2, '1')],
    want [(1, '2'), (2, '3'), (3, '1')]

### 11.38 `array1d(1..3, [..])` is an array argument, not a call to nothing (2026-11-25)

Every predicate that takes an array goes through `parse_array`.  It understood `[..]`,
`array2d(l1,u1,l2,u2,[..])` and a bare declared name -- but not
`array1d(<index set>, [..])`, the one spelling FlatZinc has for an array literal with
an explicit index set.  The wrapper fell through to the expression parser as an
unknown function call, so *the whole vocabulary* declined such a model at once:
`int_lin_eq`, `int_lin_le`, `int_lin_ne`, `bool_clause`, `array_bool_and`,
`all_different_int`, `array_int_maximum`, and every element form, each reporting
"cannot be encoded exactly by any lane".  Nothing about the model is doubtful -- Gecode
reads it, and a driver emits the wrapper whenever it inlines an array whose index set
is not 1..n -- so this was a refusal, not a decline.

`parse_array` now strips `array1d(<index set>,` up to the matching `]` (depth-counted,
so a table's `[[1],[2]]` rows survive), requires that only `)` and the end of the
argument follow, and parses the inner list.  The index set is not discarded where it
matters: `fz_array_arg_lo` reads it too, so `array_int_element_nonshifted` over
`array1d(2..4, [7,8,9])` subscripts with 2 (`i=2 -> 7`, `3 -> 8`, `4 -> 9`), while the
plain form over a wrapper that is not 1-based declines with the §11.37 message -- now
phrased for a literal instead of pasting the whole list into stderr:

    flatzinc: array_int_element needs a 1-based array, but the array argument is
    indexed from 2 (use the _nonshifted form): no verdict

An *enumerated* index set (`array1d({1,3}, [7,8])`) is not an index set FlatZinc
allows, and position arithmetic cannot express it: `fz_array_arg_lo` returns -2, as it
does for a lower bound that is not a literal number (`array1d(lo[1]..3, [..])`), and the
element forms decline rather than guess which element `i=3` means or which base a
parameter names.  Positional predicates are unaffected: they never read the index set.

One neighbouring question was checked and left alone, recorded here so it is not
mistaken for the same gap: a single-solution satisfaction answer prints
`----------` and **no** `==========`.  That is the specified behaviour, not a missing
marker -- the FlatZinc spec defines `==========` as "a solution was found and the
search then explored the whole space", and its own example for `solve satisfy` with one
solution shows exactly one block and no equals line.  Optimisation (where the single
answer is a proven optimum) and `-a` still print it.

Gate: `test_indexed_array_literals` in `tools/fzn_semantics_test.py` -- seven
predicates x (`[..]`, `array1d(1..n, ..)`, `array1d(0..n-1, ..)`), comparing the
solution stream byte for byte (statistics excluded, they are not the answer), the
element family over `array1d(1..3/0..2/2..4, [7,8,9])` against the exact model set,
and three decline cases (a plain form over a 2-based wrapper, an enumerated index set)
requiring `=====UNKNOWN=====` with the predicate named on stderr.  It is
discriminating: on `ede4680` -- the commit that fixed the element offset but still
refused the wrapper -- it reports

    int_lin_eq: array1d(1..3, [1,2,3]) disagrees with [1,2,3]
    plain:      s = 6; ---------- ==========
    array1d:    =====UNKNOWN=====

### 11.39 A parameter array's length comes from its literal, not from its commas (2026-11-25)

The declaration reader sized a parameter array by counting the commas in its
initialiser text, then called the array parser and kept the result *if* the two counts
happened to agree:

    nel = 1; for (p = rhs; *p; p++) if (*p == ',') nel++;     /* the text */
    if (parse_array(m, rhs, &arr, &narr) == 0 && narr == nel) fill(d->par, arr, nel);
                                                             /* else: zeros stay */

Both spellings a driver emits miss that count.  `array [1..3] of int: p = array1d(1..3,
[7, 8, 9]);` counts the wrapper's own comma (four cells against three values), and
`array [1..3] of int: q = p;` -- a whole-array alias, which the reader otherwise handles
for `var` arrays -- has no comma at all (one cell against three).  In both the fill was
skipped and `calloc`'s zeros were left in place, and the model was *answered* with them:

    array [1..3] of int: p = array1d(1..3, [7, 8, 9]);
    var 1..3: i :: output_var;  var 0..99: c :: output_var;
    constraint array_int_element(i, p, c);   solve satisfy;
    ->  i = 1; c = 0;   i = 2; c = 0;   i = 3; c = 0;   ==========

with `c` constrained to `7..9` instead the same file answered a confident
`=====UNSATISFIABLE=====`.  Neither is a decline or a slow answer: the bridge invented a
parameter and then reported what followed from it.  Counting had a second cost, in the
other direction: the text was allowed to override the declaration, so
`array [1..4] of int: p = [7, 8, 9];` quietly became a three-element array and
`array [1..2] of int: p = [7, 8, 9];` dropped the 9.

The initialiser is now parsed first and is authoritative:

* the values and the length come from `parse_array`, which reads `[..]`,
  `array1d(l..u, [..])` (§11.38), `array2d(...)` and a bare array name;
* a literal that disagrees with a non-empty declared extent rejects the file -- an
  initialiser FlatZinc itself requires to match, so there is nothing to guess;
* a non-constant element rejects the file: a parameter's initialiser is a constant, and
  leaving `0.0` there is exactly the fabrication above;
* `array [1..0] of int: p = [];` still reads (an empty table is a value, not an error);
  only a non-empty declaration with an empty literal rejects.

Gates: `test_parameter_array_initialisers` in `tools/fzn_semantics_test.py` -- seven
spellings of the same three values (`[..]`, `array1d(1..3, ..)`, `array1d(0..2, ..)`, a
whole-array alias, an implicit extent, and two 2-based forms under `array_int_element` /
`_nonshifted`) each against the exact `(i, c)` set; four reject legs (short literal, long
literal, non-constant initialiser, 2-D extent mismatch) requiring exit 1, no verdict and
no model block, with the reason on stderr; and two controls (an empty parameter array,
a float parameter array through `array1d`).  It is discriminating: on `ce66161` the
first leg reports

    parameter array via array1d(1..3) gave [(1, 0), (2, 0), (3, 0)],
    want [(1, 7), (2, 8), (3, 9)]

### 11.40 A parameter's value comes from its initialiser, or there is no model (2026-11-25)

§11.39 removed the invented parameter from the array branch.  The scalar branch had the
same shape, in three variations:

    d->par = calloc(1, sizeof(double));
    Lin l;
    if (parse_lin(m, rhs, &l) == 0) { d->par[0] = l.constant; ... }   /* else: zero */

* the initialiser does not parse: `int: p = [1, 2];`, `float: f = [1.0];` -- the zero
  stays and the model is answered with `k = 0` / `y = 0`;
* the initialiser parses but is not constant: `int: p = q;` where `q` is a *variable* --
  `l.constant` is the constant part of a linear form, so `p` becomes 0 and the variable
  is dropped without a word;
* the declaration has no initialiser at all: `int: p;` -- `d->par` is never allocated and
  every later read of `p` invented 0 (the allocation is why this one never crashed).

An integer parameter whose initialiser was fractional was silently rounded the other
way: `int: p = 3.7;` defined `p = 4`.  A parameter array could do the same through its
cells (`array [1..2] of int: p = [1.5, 2.5];`).

The reader now parses the initialiser and requires it to be a constant, finite value --
integral when the declaration's kind is `int` -- and rejects the file otherwise.  A
parameter declaration with no initialiser rejects too: the value is not in the file, so
there is no model to answer, which is the same distinction §11.36 drew for junk after a
declaration (unreadable) versus an empty domain (unsatisfiable) versus `var opt`
(unknown).  Nothing is refused that FlatZinc can write: `int: p = 7 + 1;` (a folded
expression), `int: p = q;` with `q` a *parameter*, `float: f = 2;` and negative literals
all still read, and `var` declarations are untouched (a `var` array without an
initialiser owns its extent, as before).

Gates: `test_parameter_values_come_from_the_initialiser` in
`tools/fzn_semantics_test.py` -- seven reject legs (no initialiser, an array
initialiser, a float array on an `int` parameter, an initialiser naming a variable, a
fractional `int` parameter, a fractional `int` array, a parameter array without an
initialiser) each requiring exit 1, no verdict, no model block and the reason on stderr,
plus six controls that must still read; and nine accept/reject rows in
`tools/fz_leak_test.c` so the new reject paths are leak-checked under LSan.  The gate is
discriminating: on `b8b89fe` its first leg reports

    no initialiser: expected a read error, got rc=0
    stdout:
    k = 0;
    ----------
    ==========

## 12. Pure SAT: the CDCL core (see docs/SAT_GAP.md)

`fznsolve` now has a SAT lane: `src/sat.c` is a MiniSat/Glucose-class CDCL core
(two-watched-literal propagation, VSIDS with phase saving, 1-UIP learning with
minimisation, LBD restarts, tiered clause-DB reduction) and `fz_sat_try` routes
every pure Boolean model to it -- all decision variables Boolean, every
constraint one of `bool_clause`, `bool_clause_reif`, `bool_not`,
`bool_and/or/xor` in both the three-operand form and the canonical array form
`bool_and/or/xor(xs, r)` (§11.28), `array_bool_and/or/xor`,
`bool_eq/ne/le/lt/ge/gt` (and their
`_reif` forms, plus the `int_*` comparisons when every variable is Boolean, and
`bool_lin_*`/`int_lin_*` rows with their `_reif`/`_imp` forms -- so a `sum` over
Booleans no longer drops the model out of the lane), and `solve satisfy` --
including `-a` all-model enumeration, which the lane now
answers itself by re-solving under a blocking clause per model (the printed
solution set is deduplicated on the output array, so `-a` output does not depend
on which lane answered).  Each predicate is encoded to CNF by forbidding the
assignments it excludes, except the linear rows, which use a threshold counter
(`S[i][t] <-> "the first i terms sum to at most t"`, divided by the gcd of the
weights and bounded by an auxiliary-variable cap); models it declines keep the
previous behaviour (CP engine, then LP-based MIP).  `bool2int` and
`array_bool_element` are the Boolean vocabulary this lane still hands to the
CP/MIP lanes.

Measured against CaDiCaL 1.5.3 on the standard families, the gap on clause
search went from 10³-10⁴x to a small constant factor: random 3-SAT 0.7x-8x
(r3_200_unsat: >600 s before, 151 ms now, i.e. 0.8x), pigeonhole 1.4x-3.8x at
every size up to n = 10 (12.8 s vs CaDiCaL's 4.4 s), with no timeouts and no
UNKNOWNs left in the suite.  `./sat-selftest` (core
vs exhaustive truth tables, pigeonhole by counting, permutation check on
satisfiable pigeonhole) and `tools/fzn_sat_verify.py` (routing, witnesses,
`-a` enumeration equality through the same lane, with `k!` as the oracle on
satisfiable pigeonhole and a no-repeats check) are hard gates in `test.sh`;
`tools/sat_gap_bench.py` reproduces the table and fails on any verdict
mismatch, on any row a fallback lane answered, and on any enumeration whose
count is off.  What is still missing -- inprocessing, `bool2int`/element,
clause-heavy models that mention integer variables, DRAT, assumptions, a DIMACS
front end -- is listed in §11.4 of docs/SAT_GAP.md.
