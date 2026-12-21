#!/usr/bin/env bash
# Correctness test suite.
set -e
cd "$(dirname "$0")"

echo "[0/7] PGS boxed-QP (real-time physics kernel) unit test..."
gcc -O2 -march=native -I src tools/pgs_test.c src/pgs.c -o /tmp/pgs_test -lm
/tmp/pgs_test

echo "[0.5/7] Fixed-point PGS (integer) unit test + determinism..."
gcc -O2 -march=native -I src tools/pgs_fixed_test.c src/pgs_fixed.c src/pgs.c -o /tmp/pgs_fixed_test -lm
/tmp/pgs_fixed_test

echo "[1/7] Dense LU unit test..."
gcc -O2 -march=native -I src tools/unit_test.c src/lu.c src/kernels.c -o /tmp/unit_test -lm
/tmp/unit_test
gcc -O2 -march=native -I src tools/api_test.c src/solver.c src/qp.c src/mip.c src/fx.c src/pgs.c src/pgs_fixed.c src/fzn.c src/sat.c src/splu.c src/lu.c src/kernels.c src/err.c src/parser.c -o /tmp/api_test -lm
/tmp/api_test

echo "[1.5/7] Sparse LU unit test..."
gcc -O2 -march=native -I src tools/splu_test.c src/splu.c src/lu.c src/kernels.c src/err.c -o /tmp/splu_test -lm
/tmp/splu_test

echo "[2/7] Example problems (objective values)..."
echo -n "  diet (expect 1.32):       "; ./lpsolve examples/diet.lp      | grep objective
echo -n "  prodplan (expect 26):     "; ./lpsolve examples/prodplan.lp  | grep objective
echo -n "  transport (expect 94.5):  "; ./lpsolve examples/transport.lp | grep objective
echo -n "  free variable (expect 3): "; ./lpsolve examples/free_vars.lp | grep objective

if command -v glpsol >/dev/null 2>&1; then
  echo "[3/7] Canonical sweep vs GLPK (bounded, well-conditioned)..."
  python3 tools/sweep.py | tail -1

  echo "[4/7] Differential test vs GLPK (incl. infeasible/unbounded)..."
  python3 tools/difftest.py 120 0.4 2>&1 | head -1
else
  echo "[3-4/7] GLPK differential tests SKIPPED (glpsol not installed)"
fi

echo "[5/7] QP solver vs scipy (analytic + randomized)..."
gcc -O2 -march=native -I src tools/qp_test.c src/qp.c src/err.c src/lu.c src/splu.c src/solver.c src/kernels.c -o /tmp/qp_test -lm
/tmp/qp_test
gcc -O2 -march=native -I src tools/qpsolve.c src/qp.c src/err.c src/lu.c src/kernels.c src/splu.c src/solver.c src/cert.c -o /tmp/qpsolve -lm
# The randomized QP oracle is optional tooling, not a shipped dependency.
# Keep the analytic C test above as the always-on gate, but do not turn a
# missing numpy/scipy installation into forty misleading FAIL results.
if python3 -c 'import numpy, scipy' 2>/dev/null; then
  ok=0; fail=0
  for s in $(seq 1 40); do
    if python3 tools/qp_gen.py "$s" 2>/dev/null | grep -q '^OK'; then ok=$((ok+1)); else fail=$((fail+1)); fi
  done
  echo "  QP vs scipy: OK=$ok FAIL=$fail"
  [ "$fail" -eq 0 ] || { echo "QP randomized differential: FAIL"; exit 1; }
else
  echo "  QP scipy-backed randomized differential SKIPPED (numpy/scipy not installed)"
fi
# qp_gen only builds strictly positive-definite Q.  qp_diff also covers
# singular PSD Q, Q=0, m=0 and duplicated rows, and certifies the answer with
# the KKT conditions (necessary AND sufficient for a convex QP) plus an exact
# recession-direction test, so it catches infeasible/unbounded/non-stationary
# points that an objective comparison against SLSQP cannot.
if python3 -c 'import numpy, scipy' 2>/dev/null; then
  out=$(python3 tools/qp_diff.py 200 4242 2>&1)
  echo "$out" | head -2
  # A differential test whose verdict is only printed is a diff test that can
  # regress in silence, and a missing scipy is not a solver failure: gate on the
  # first explicitly and skip on the second.
  # WRONG is a wrong answer; UNCONFIRMED is the other failure mode: the engine
  # emitted evidence (a ray) its own checker refused, which the CLI then
  # downgrades to KKT_FAIL -- honest, but a producer/checker disagreement that
  # must never happen (CURV_PS_PLAN 1.12).
  case "$out" in
    *"WRONG=0 UNCONFIRMED=0"*) : ;;
    *"UNCONFIRMED=0"*) echo "qp_diff: WRONG answers (see above)"; exit 1 ;;
    *"checked="*) echo "qp_diff: engine evidence its own checker refused (see above)"; exit 1 ;;
    *) echo "qp_diff: no summary line produced"; exit 1 ;;
  esac
else
  echo "  QP differential SKIPPED (numpy/scipy not installed)"
fi

echo "[5.1/7] QP Phase-I on the degenerate UI-layout class + the host-facing bridge..."
# Two gates for the Phase-I rework (docs/CURV_PS_PLAN.md P0.1):
#  [1] a model that is feasible by construction must be solved OPTIMAL in all
#      three ways a layout front end can encode the same constraints -- before
#      the rework, the encodings disagreed and N>=16 claimed INFEASIBLE;
#  [5] a model that is infeasible by construction must return status -1 WITH a
#      Farkas certificate, which the tool re-verifies from the model's own data
#      (A^T lambda ~ 0, b^T lambda < 0, lambda >= 0) and whose positive weights
#      must name a minimal conflicting subset.
# Both run --strict so a regression fails this script rather than only printing.
gcc -O2 -march=native -I src -I tools tools/ui_qp_probe.c src/qp.c src/err.c src/lu.c src/splu.c src/solver.c src/kernels.c -o /tmp/ui_qp_probe -lm
/tmp/ui_qp_probe --strict --only 1 --nmax 24
/tmp/ui_qp_probe --strict --only 5
# The bridge is where a consumer re-derives psolve's semantics, so its contract is
# tested here rather than assumed: warm start accepted and scale-free, -1 kept apart
# from a proof, per-call budget returning an incumbent, arena path, status names.
# Compiled natively against the same sources tools/wasm_build.sh puts in the module.
gcc -O2 -march=native -I src -I tools tools/psw_test.c tools/psolve_web.c \
     src/qp.c src/err.c src/lu.c src/splu.c src/solver.c src/kernels.c -o /tmp/psw_test -lm
/tmp/psw_test
# QP convexity-gate differential (roadmap 6.5): the pre-change gate screened
# only 1x1/2x2 principal minors, so n>=3 symmetric indefinite Q whose
# negativity lives in a larger minor PASSED (diag 1, off-diag -0.9: 2x2
# minors 0.19, eigenvalue -0.8), and the active-set printed the stationary
# origin as an "optimum" on problems unbounded below.  Now a complete
# symmetrized complete-pivoting elimination scan certifies PSD (negative
# pivot, or an off-diagonal tail beyond the scaled tolerance, refuses with
# QP_NON_CONVEX).  Discriminating: on the pre-change binary the tool
# reproduces 103 fabricated status-0 verdicts (25 with objectives wrong vs
# the true box optima); post-change it must see 0, keep 120 asymmetric/tiny-
# perturbation over-refusals paperwork-free, and not over-block scale-mixed
# genuine PSD.  Hard gate: rc matters.
echo "[5.2/7] Dual simplex warm-restart battery (roadmap 7.2)..."
# Bounded-variable dual simplex behind solver_set_*: verdict parity against
# fresh cold solves on 2x4000 random LPs (tighten / widen / pin->widen
# lanes), bit-deterministic state hashes; declines are only tolerated where
# the untouched pre-change engine produces the identical decline (see
# docs/DUAL7_NOTES.md).  rc matters: any warm-vs-fresh verdict disagreement
# aborts the suite.
gcc -O2 -march=native -I src tools/dual_test.c src/solver.c src/splu.c src/lu.c src/kernels.c src/err.c -o /tmp/dual_test -lm
/tmp/dual_test 4000 20260921 >/dev/null && echo "  dual_test seed=20260921: ALL OK"
/tmp/dual_test 4000 424242 >/dev/null && echo "  dual_test seed=424242:   ALL OK"

echo "[5.3/7] Dual simplex branching-walk strict adjudicator..."
# The DFS branch-and-bound walk through solver_set_bounds + warm_solve (the
# MipWarm pattern): every optimal node is re-adjudicated against a FRESH
# solver on the identical node box, --strict fails rc=1 on any objective
# divergence.  Proven gating: on the reconstructed pre-fix semantics (warm
# entry snapping only the value, not the nonbasic status) this exact run
# reproduces the 14 fabricated optima that motivated the status
# reconciliation fix (docs/DUAL7_NOTES.md, kd=20 node=96 class).
gcc -O2 -march=native -I src tools/dual_bench.c src/solver.c src/splu.c src/lu.c src/kernels.c src/err.c -o /tmp/dual_bench -lm
/tmp/dual_bench --strict 40 77031 1500 > /tmp/dual_bench_gate.out && \
    grep -q "tree_hash=3ee8adb03f07d5ae" /tmp/dual_bench_gate.out && \
    echo "  dual_bench --strict: ALL OK (deterministic tree hash 3ee8adb0)" || \
    { echo "dual_bench --strict: FAIL"; cat /tmp/dual_bench_gate.out; exit 1; }

if python3 -c 'import numpy, scipy' 2>/dev/null; then
  python3 tools/qp_psd_verify.py 120 20260815 || { echo "qp_psd_verify: FAIL"; exit 1; }
else
  echo "qp_psd_verify: SKIPPED (numpy/scipy not installed)"
fi

echo "[5.15/7] QP infeasibility proof through the unified evidence checker (roadmap 6.4)..."
# The QP's INFEASIBLE claim is printed by the CLI only when psv_cert_check
# confirms the Farkas vector over the model's own A and b.  The checker is tested
# adversarially rather than by acceptance, because its whole job is refusing the
# claims that look right: sign-flipped, zeroed, non-finite, checked against
# another rhs, row-cleared, missing payload -- and a hand-rolled "proof" against
# a system that is feasible, which is the class of bug a producer-side verifier
# would otherwise share with itself.
gcc -O2 -march=native -I src tools/qp_cert_test.c src/qp.c src/cert.c src/solver.c \
    src/splu.c src/lu.c src/kernels.c src/err.c -o /tmp/qp_cert_test -lm
/tmp/qp_cert_test 20
# End to end: x <= 1 together with -x <= -2 is empty and must come back proven;
# the same model with -x <= 2 is feasible and must not claim a proof.
printf '1 2\n0\n2\n1\n-1\n1\n-2\n' > /tmp/qp_empty.qp
printf '1 2\n0\n2\n1\n-1\n1\n2\n'  > /tmp/qp_feas.qp
out=$(/tmp/qpsolve /tmp/qp_empty.qp)
case "$out" in
  *"PROVEN 1"*) : ;;
  *) echo "  qpsolve did not confirm an empty-system proof"; echo "$out"; exit 1 ;;
esac
case "$out" in
  *"PROVEN 0"*) echo "  qpsolve printed an unconfirmed proof"; exit 1 ;;
  *) : ;;
esac
out=$(/tmp/qpsolve /tmp/qp_feas.qp)
case "$out" in
  *"PROVEN"*) echo "  a feasible model claimed an infeasibility proof"; exit 1 ;;
  *) : ;;
esac
echo "  qp_cert_test + the CLI PROVEN line: OK"

echo "[5.16/7] QP unboundedness certificate: one-sided ray admission (CURV_PS_PLAN 1.12)..."
# The ray test used to admit any direction whose curvature was small relative to
# ||Q|| ||p||^2, which is scale-blind: the Newton step of a bounded model passes
# it, and the model comes back UNBOUNDED (docs/CURV_PS_PLAN.md 1.12 -- measured
# on qp_diff.py 400/99001 it=53 under PSOLVE_QP_PHASE1_LP_FIRST=1, optimum
# -7.3939738094380649).  All three parts of the certificate are now decided over
# the caller's own data -- the base point's feasibility, curvature in
# double-double, rows over each row's cancellation scale -- and both layers
# (engine and evidence checker) are pinned on FROZEN data from that run, so the
# regression cannot depend on a seed.  qp_ray_test's section [F] pins the third
# part on two frozen models whose iterates had drifted out of the feasible set,
# which the engine used to certify rays from (upstream main does too: run it with
# PSOLVE_QPSOLVE pointed at an older binary and the sweep reports UNCONFIRMED).
gcc -O2 -march=native -I src tools/qp_ray_test.c src/qp.c src/cert.c src/solver.c \
    src/splu.c src/lu.c src/kernels.c src/err.c -o /tmp/qp_ray_test -lm
/tmp/qp_ray_test
# the same model through the shipped binary and the .qp parser, in both Phase-I
# orders: no order may call this bounded model unbounded (and the default one
# must still find the optimum scipy agrees with).  The in-process test above
# covers the engine; this covers the model as a file, which is how a user meets
# it.
/tmp/qp_ray_test --emit-qp /tmp/qp_ray_case53.qp >/dev/null
for _order in default lpfirst; do
  if [ "$_order" = lpfirst ]; then
    _out=$(PSOLVE_QP_PHASE1_LP_FIRST=1 ./qpsolve /tmp/qp_ray_case53.qp)
  else
    _out=$(./qpsolve /tmp/qp_ray_case53.qp)
  fi
  # qpsolve prints a STATUS line for every status but 0 (SOLUTION/OBJ/ITERS)
  _st=$(printf '%s\n' "$_out" | awk '/^STATUS/{print $2}')
  [ -n "$_st" ] || _st=0
  if [ "$_st" = "1" ]; then
    echo "  qpsolve ($_order order) called the 1.12 model UNBOUNDED"
    printf '%s\n' "$_out"
    exit 1
  fi
  if [ "$_order" = default ]; then
    _obj=$(printf '%s\n' "$_out" | awk '/^OBJ/{print $2}')
    if [ "$_st" = "0" ] && [ "$_obj" != "-7.3939738094380649" ]; then
      echo "  qpsolve (default order) got objective $_obj, want -7.3939738094380649"
      printf '%s\n' "$_out"
      exit 1
    fi
    echo "  qpsolve on the emitted model (default order): status=$_st obj=${_obj:-n/a}"
  else
    echo "  qpsolve on the emitted model (LP-first order): status=$_st (1 would be the bug)"
  fi
done
# and the seed-dependent reproduction itself (its verdicts must be honest: the
# differential test fails on any wrong answer, and this order is where the wrong
# one was found)
if python3 -c 'import numpy, scipy' 2>/dev/null; then
  out=$(PSOLVE_QP_PHASE1_LP_FIRST=1 python3 tools/qp_diff.py 400 99001 2>&1)
  echo "  LP-first sweep: $(echo "$out" | head -1)"
  case "$out" in
    *"WRONG=0 UNCONFIRMED=0"*) : ;;
    *"UNCONFIRMED=0"*) echo "qp_diff (LP-first): WRONG answers (see above)"; exit 1 ;;
    *"checked="*) echo "qp_diff (LP-first): engine evidence its own checker refused (see above)"; exit 1 ;;
    *) echo "qp_diff (LP-first): no summary line produced"; exit 1 ;;
  esac
else
  echo "  LP-first sweep SKIPPED (numpy/scipy not installed)"
fi
echo "  ray test + frozen 1.12 regression: OK"

echo "[5.2/7] QP cooperative stop + millisecond-precision time limits (Phase 4)..."
gcc -O2 -march=native -I src tools/qp_stop_test.c src/qp.c src/err.c src/lu.c src/splu.c src/solver.c src/kernels.c -o /tmp/qp_stop_test -lm
/tmp/qp_stop_test
# Verifies the CLI -t/--time-limit budget is ITIMER_REAL (microsecond
# resolution), not alarm() (whole-second, rounds up): a 50ms budget must fire
# sub-second.
gcc -O2 -march=native -I tools tools/tlimit_test.c -o /tmp/tlimit_test -lm
/tmp/tlimit_test

echo "[5.3/7] Re-entrant zero-malloc arena (QP/LP/fx, Phase 4)..."
# Links --wrap=malloc/calloc/realloc/free so every libc heap call is counted;
# verifies the solve paths make ZERO libc heap calls while an arena is active.
gcc -O2 -march=native -DARENA_TEST_WRAP -I src tools/arena_test.c src/qp.c \
    src/mip.c src/fx.c src/err.c src/solver.c src/splu.c src/lu.c src/kernels.c \
    src/parser.c -Wl,--wrap=malloc -Wl,--wrap=calloc -Wl,--wrap=realloc \
    -Wl,--wrap=free -o /tmp/arena_test -lm
/tmp/arena_test

echo "[5.4/7] Arena over the FlatZinc/CP/MIP bridge (Phase 4 port coverage)..."
# Same zero-libc-heap guarantee, extended to the CP engine, table/cumulative
# encodings and the MIP bridge, plus bit-identical arena-vs-libc results.
gcc -O2 -march=native -DARENA_TEST_WRAP -I src tools/arena_fzn_test.c src/fzn.c \
    src/sat.c src/mip.c src/fx.c src/err.c src/solver.c src/splu.c src/lu.c src/kernels.c \
    src/parser.c -Wl,--wrap=malloc -Wl,--wrap=calloc -Wl,--wrap=realloc \
    -Wl,--wrap=free -o /tmp/arena_fzn_test -lm
/tmp/arena_fzn_test
# Missed free-routing is a libc abort in the wrapped build; the sanitizer
# build turns it into a precise ASan diagnostic.
gcc -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -I src \
    tools/arena_fzn_test.c src/fzn.c src/sat.c src/mip.c src/fx.c src/err.c src/solver.c \
    src/splu.c src/lu.c src/kernels.c src/parser.c -o /tmp/arena_fzn_asan -lm
/tmp/arena_fzn_asan

echo "[5.45/7] Error protocol: caller-owned per-thread frames (Phase 6.3, AUDIT #2)..."
# The retired process-global jmp_buf/active/code triple refused a second
# thread's handler outright and made any concurrent failure a cross-thread
# longjmp.  Caller-owned PSolveErrFrame storage + thread-local chain state
# closes that; these tests pin both the single-thread semantics (nested
# frames, realloc/calloc guards, no-frame exit, checked pop violation) and
# 8-thread concurrent solves + forced OOM recoveries + per-thread stop
# callbacks.  Discriminating: neither test compiles against the pre-change
# err.h (API absent); an old-API reproducer showed psolve_try() refusing a
# second thread's handler.
gcc -O2 -march=native -Wall -Wextra -I src tools/err_proto_test.c src/err.c -o /tmp/err_proto_test -lm
/tmp/err_proto_test || { echo "err_proto_test: FAIL"; exit 1; }
gcc -O2 -march=native -Wall -Wextra -pthread -I src tools/err_mt_test.c src/err.c \
    src/solver.c src/splu.c src/lu.c src/kernels.c src/parser.c -o /tmp/err_mt_test -lm
/tmp/err_mt_test || { echo "err_mt_test: FAIL"; exit 1; }
# FlatZinc has its own per-solve diagnostic/search scratch in addition to the
# generic error protocol.  Exercise SAT and UNKNOWN models concurrently so a
# future file-scope counter cannot hide a decline or manufacture one.
gcc -O2 -march=native -Wall -Wextra -pthread -I src tools/fzn_mt_test.c src/fzn.c \
    src/sat.c src/mip.c src/fx.c src/err.c src/solver.c src/splu.c src/lu.c \
    src/kernels.c src/parser.c -o /tmp/fzn_mt_test -lm
/tmp/fzn_mt_test || { echo "fzn_mt_test: FAIL"; exit 1; }
# Same multithreaded test under ThreadSanitizer: must produce no reports.
# (Skipped with a note if this toolchain lacks TSan.)
if gcc -O1 -g -fsanitize=thread -pthread -I src tools/err_mt_test.c src/err.c \
    src/solver.c src/splu.c src/lu.c src/kernels.c src/parser.c -o /tmp/err_mt_tsan -lm 2>/dev/null; then
    /tmp/err_mt_tsan || { echo "err_mt_tsan: FAIL"; exit 1; }
else
    echo "err_mt_tsan: SKIP (no -fsanitize=thread on this toolchain)"
fi
# Objective archive gate: the whole library now exports ZERO non-TLS mutable
# data symbols (pre-change err.o alone had four: psolve_env/psolve_active/
# psolve_code/psolve_stop_fn); the remaining statics are _Thread_local.
if nm -g --defined-only src/err.o src/solver.o src/mip.o src/fzn.o src/qp.o \
     src/fx.o src/parser.o src/splu.o src/lu.o src/kernels.o 2>/dev/null | \
     awk '$2 ~ /[BCDGS]/ {found=1} END {exit found?0:1}'; then
    echo "global-state gate: FAIL (library exports mutable data symbols)"
    exit 1
else
    echo "global-state gate: no exported mutable data symbols in the library"
fi

echo "[5.5/7] MIP solver (branch-and-bound) vs brute force..."
gcc -O2 -march=native -I src tools/mip_test.c src/mip.c src/fx.c src/err.c src/solver.c src/splu.c src/lu.c src/kernels.c src/parser.c -o /tmp/mip_test -lm
/tmp/mip_test
# Contradictory variable bounds (l > u => certified INFEASIBLE) and duplicate
# sparse triplets (merged by summation), each vs an independent reference.
if python3 -c 'import numpy, scipy' 2>/dev/null; then
  echo -n "lp_form_verify (l>u bounds + duplicate triplets, vs scipy): "
  python3 tools/lp_form_verify.py 150 20260815 | sed 's/.*: //'
else
  echo "lp_form_verify: SKIPPED (numpy/scipy not installed)"
fi
# mip_diff.py is the dependency-free MIP gate: it checks statuses, objective,
# integrality, bounds, rows, and the returned point against exhaustive search.
# Its optional scipy/numpy cross-check appears below after the presolve gates.
python3 tools/mip_diff.py 400 12345 | head -2
# Farkas fast path: Phase-I dual ray re-verified with directed rounding; must
# certify the pinned cycle relaxations with zero exact re-solves and keep
# brute-force verdict parity everywhere (discriminating: fails on a
# pre-change binary because it has no fast path).  Hard gate: rc matters.
python3 tools/farkas_verify.py 150 20260815 || { echo "farkas_verify: FAIL"; exit 1; }
# Exact-or-UNKNOWN promotion for scale-mixed LPs (AUDIT not-done #4, roadmap
# 6.1): exactly-feasible instances with ~1e-13 coefficients against ~1e25
# bounds must never be reported INFEASIBLE (the pre-change fabrication of
# record); exactly-infeasible ones keep their verdict only when the directed-
# rounding box certificate proves it, else honest NUMERICAL_FAILURE/UNKNOWN;
# well-scaled data must be untouched (scipy verdict parity).  Discriminating:
# on the pre-change binary it reproduces 6 fabricated INFEASIBLE verdicts.
# Hard gate: rc matters.
python3 tools/lp_scale_verify.py 60 20260815 || { echo "lp_scale_verify: FAIL"; exit 1; }
# Ruiz equilibration + geometric-mean scaling, with --noscale/--scalestat
# A/B lanes and an evidence-preserving raw-data fallback (roadmap 7.5):
# default vs raw must print identical verdicts on well-scaled data (scipy
# oracle cross-check), the conditioning proxy must never get materially
# worse and must halve the median high-spread ratio, a raw-path OPTIMAL
# may never be LOST by the default path on extreme entry-mixed data
# (fallback re-solves on raw data whenever scaled evidence cannot be
# certified against ORIGINAL data), at least one seeded instance must be
# RESCUED (raw LU stall -> scaled certified OPTIMAL), and the shipped
# examples are A/B-identical.  Discriminating: the pre-change binary
# rejects --noscale/--scalestat, failing the lane probe loudly.  Hard
# gate: rc matters.
python3 tools/scale_verify.py 200 20260818 || { echo "scale_verify: FAIL"; exit 1; }
python3 tools/scale_verify.py 200 777 || { echo "scale_verify (seed 777): FAIL"; exit 1; }
# Roadmap 7.1 presolve + postsolve hard gate: planted per-reduction
# verdict cases (each exact-ray family must certify with iterations: 0,
# the touched-row family must decline presolve and still answer, the
# fallback family must degrade with a psv note yet never change the
# answer), default vs --nopresolve parity + bit-identical objective
# lines + scipy oracle on the random families, and example-file A/B
# identity.  Discriminating: the pre-change binary rejects
# --nopresolve/--prestat, failing the lane probe loudly.  Hard gate.
python3 tools/presolve_verify.py 400 20260819 || { echo "presolve_verify: FAIL"; exit 1; }
# 7.1 record-level unit harness (apply -> restore bookkeeping: primal
# replayfeasibility, pivot-column dual stationarity, complementarity guard,
# stats accounting; does not exist on the pre-change tree, so it is
# structurally discriminating).
make presolve_selftest >/dev/null 2>&1
./presolve_selftest >/dev/null || { echo "presolve_selftest: FAIL"; exit 1; }
# Keep the older scipy/numpy oracle as an optional cross-check when its
# dependencies are present; the dependency-free mip_diff gate above remains
# mandatory in minimal environments.
if python3 -c 'import numpy, scipy' 2>/dev/null; then
  python3 tools/mip_verify.py 0
else
  echo "mip_verify: SKIPPED (numpy/scipy not installed)"
fi
# Adversarial differential test for the sound FBBT bound tightening: mixes
# tiny coefficients (1e-13) with large variable magnitudes and all three
# relation types, checking status + objective + returned point vs brute force,
# plus the audit counterexample (1e-13*x + y <= 1 with x=-1e13 must yield y=2).
python3 tools/fbbt_verify.py 200 4242 | tail -1

echo "[5.75/7] Fully free LP/MIP variables + incremental API..."
gcc -O2 -march=native -I src tools/free_var_test.c src/mip.c src/fx.c src/err.c src/solver.c src/splu.c src/lu.c src/kernels.c -o /tmp/free_var_test -lm
/tmp/free_var_test

echo "[6/7] Incremental solving (warm starts vs fresh solves)..."
gcc -O2 -march=native -I src tools/incr_test.c src/err.c src/solver.c src/splu.c src/lu.c src/kernels.c src/parser.c -o /tmp/incr_test -lm
/tmp/incr_test
gcc -O2 -march=native -I src tools/incr_rand.c src/err.c src/solver.c src/splu.c src/lu.c src/kernels.c src/parser.c -o /tmp/incr_rand -lm
/tmp/incr_rand | tail -1

echo "[7/7] Fuzz malformed inputs under ASan/UBSan..."
if command -v gcc >/dev/null; then
  python3 tools/fuzz_inputs.py --iters 80 --seed 7
  python3 tools/fuzz_fzn.py --iters 120 --seed 7
  echo -n "fz_leak_test (fz_read partial-model cleanup, needs LSan): "
  gcc -std=gnu11 -g -O1 -fsanitize=address,undefined -fno-sanitize-recover=all -I src \
      -o /tmp/fz_leak_test tools/fz_leak_test.c src/fzn.c src/sat.c src/mip.c src/err.c src/solver.c \
      src/splu.c src/lu.c src/kernels.c src/parser.c src/fx.c -lm
  # the accept/reject verdict is printed by the tool; the leak verdict is
  # LeakSanitizer's exit code (the tool erases its stack so dead-frame
  # pointers cannot hide a leaked partial model from the root scan)
  ASAN_OPTIONS=detect_leaks=1 /tmp/fz_leak_test >/dev/null 2>&1 \
      && echo "OK (no leaks, accept/reject correct)" \
      || { echo "FAIL"; exit 1; }
else
  echo "  (skipped: gcc not available)"
fi

echo "[8/8] FlatZinc reader + solver bridge (Phase 3, linear subset)..."
make fznsolve >/dev/null 2>&1
./fznsolve examples/fzn/satisfy_lin.fzn | grep -E "x1 =|x2 =" | tr '\n' ' '
echo "(expect x1=6 x2=4)"
./fznsolve examples/fzn/min_lin.fzn | grep -E "x1 =|x2 =" | tr '\n' ' '
echo "(expect x1=1 x2=1)"
./fznsolve examples/fzn/max_lin.fzn | grep -E "x1 =|x2 =" | tr '\n' ' '
echo "(expect x1=0 x2=12)"
./fznsolve examples/fzn/bool_logic.fzn | grep -E "a =|b =|andr|orr" | tr '\n' ' '
echo "(expect a=0 b=1 andr=0 orr=1)"
./fznsolve examples/fzn/mip_max.fzn | grep -E "x1 =|x2 =" | tr '\n' ' '
echo "(expect x1=4 x2=0, MIP integral)"
./fznsolve examples/fzn/float_lin.fzn | grep 'x = array1d'
echo "(expect float array [1, 1.5])"
./fznsolve examples/fzn/table.fzn | grep 'x = array1d'
echo "(expect table tuple [2, 3])"
./fznsolve examples/fzn/circuit.fzn | grep 's = array1d'
echo "(expect a Hamiltonian successor cycle)"
# `-f` is a real free-search policy, not an accepted no-op: it removes the
# solve-item annotation before the CP lane chooses its deterministic default.
cat >/tmp/psolve_free_search.fzn <<'EOF'
array [1..2] of var 0..1: x :: output_array([1..2]);
constraint int_lin_eq([1,1], [x[1],x[2]], 1);
solve :: int_search(x, input_order, indomain_max, complete) satisfy;
EOF
./fznsolve -f /tmp/psolve_free_search.fzn >/tmp/psolve_free_search.out 2>/tmp/psolve_free_search.err
grep -q 'x = array1d' /tmp/psolve_free_search.out
! grep -qE 'ignored|not applied' /tmp/psolve_free_search.err
echo "free-search: annotation disabled and default search used  OK"
./fznsolve examples/fzn/table_sat.fzn | grep -E "x1 =|x2 =" | tr '\n' ' '
echo "(expect a table row, e.g. x1=1 x2=2)"
./fznsolve examples/fzn/table_opt.fzn | grep -E "x1 =|x2 =|x3 =|obj =" | tr '\n' ' '
echo "(expect row (6,5,3) with obj=14)"
if ./fznsolve examples/fzn/table_unsat.fzn | grep -q "=====UNSATISFIABLE====="; then
  echo "table_unsat: UNSATISFIABLE (expect UNSATISFIABLE)  OK"
else
  echo "table_unsat: FAIL (expected UNSATISFIABLE)"
fi
echo "  cumulative_sat:"
./fznsolve examples/fzn/cumulative_sat.fzn | grep -E "s1 =|s2 =" | tr '\n' ' '
echo "(expect two non-overlapping 2-timestep tasks on a capacity-1 resource)"
echo "  cumulative_unsat:"
if ./fznsolve examples/fzn/cumulative_unsat.fzn | grep -q "=====UNSATISFIABLE====="; then
  echo "cumulative_unsat: UNSATISFIABLE (expect UNSATISFIABLE)  OK"
else
  echo "cumulative_unsat: FAIL (expected UNSATISFIABLE)"
fi
echo "  cumulative_exact (exact-solver fallback regression):"
if ./fznsolve examples/fzn/cumulative_exact.fzn | grep -q "=====UNKNOWN=====\|=====UNSATISFIABLE====="; then
  echo "cumulative_exact: FAIL (returned UNKNOWN/UNSAT; must find a feasible schedule)"
else
  echo "cumulative_exact: solved (expect a feasible schedule)  OK"
fi
echo -n "cumulative_verify (randomized, vs brute force): "
python3 tools/cumulative_verify.py 200 777 | sed 's/.*: //'
echo -n "cp_opt_verify (CP B&B + MIP bridge optimization, vs brute force, both paths): "
python3 tools/cp_opt_verify.py 250 20260814 | sed 's/.*: //'
# makespan/cumulative scheduler (serial-SGS branch and bound): the claimed
# optimum must equal an exhaustive brute-force optimum (CP-SAT oracle when
# OR-Tools is installed) and the reported schedule is re-checked slot by slot.
echo -n "cum_mks_verify (makespan scheduler vs brute force): "
python3 tools/cum_mks_verify.py 120 20260901 | sed 's/.*: //'
# Jobshop shape (disjunctive machines + precedence chains): the serial-SGS
# shop engine claims a proven optimum when the model *is* the structure and a
# verified incumbent plus a scheduling bound otherwise.  Every reported
# schedule is re-checked (precedence, machine overlap, mk == max completion)
# and the optimum must match the CP-SAT oracle when OR-Tools is present.
echo -n "jobshop_verify (shop scheduler vs CP-SAT, schedule re-checked): "
python3 tools/jobshop_verify.py 40 20261125 | sed 's/.*: //' || { echo "jobshop_verify: FAIL"; exit 1; }
# Régin all_different filtering via residual SCCs: -a solution sets must stay
# exactly equal to brute force (no valid value may be filtered).
python3 tools/alldiff_scc_verify.py 200 271828 || { echo "alldiff_scc_verify: FAIL"; exit 1; }

echo "[8.25/8] FlatZinc strict/reified-int + float + table/circuit semantics..."
python3 tools/fzn_semantics_test.py
python3 tools/fzn_bool_diff.py
# Repeated variables in array arguments: every other generator uses distinct
# variables, which is exactly the blind spot that hid the array_bool_and row bug
# (docs/MINIZINC_ANALYSIS.md 11.25).  Solution-set equality, so a per-entry
# subtraction or a position counted once cannot pass.
echo -n "fzn_dup_verify (repeated array elements vs brute force): "
python3 tools/fzn_dup_verify.py 20261201 | sed 's/.*: //' || { echo "fzn_dup_verify: FAIL"; exit 1; }
echo -n "table_verify (randomized, vs brute force): "
python3 tools/table_verify.py 250 20240607 | sed 's/.*: //'
echo -n "extrema_verify (randomized, vs brute force): "
python3 tools/extrema_verify.py 300 4242 | sed 's/.*: //'
echo -n "divmod_verify (trunc-div/mod + pow + sets/among + edge regressions, vs brute force): "
python3 tools/divmod_verify.py 200 20260808 | sed 's/.*: //'
# Bilinear int_times(x,y,z) with two var operands (exact binary-decomposition +
# McCormick binarization in the MIP bridge) and int_div/int_mod with a VARIABLE
# divisor (a = b*q + r, b != 0, |r| <= |b|-1, sign(r) = sign(a) or r = 0).
# Randomized differential vs brute force over both solver paths (pure-int CP
# engine and the MIP bridge forced by a non-output float dummy), plus the
# channel's acceptance pins.  Hard gate: rc matters.
python3 tools/fzn_bilinear_verify.py 250 20261101 || { echo "fzn_bilinear_verify: FAIL"; exit 1; }

# Phase 11.2 wave 2: the stdlib globals that reach FlatZinc as builtins and
# were previously UNHANDLED (counting at_most/at_least/exactly/at_most1,
# value-precede family, arg-min/max, sort/arg_sort, sliding among,
# gecode_int_element2d).  Randomized differential vs brute force with exact
# solution-set equality on -a, single-run verdict/witness checks, a sort
# optimize check, pins, and MiniZinc-compiled end-to-end -a solution-set
# equality vs the bundled fzn-gecode oracle.  Hard gate: rc matters.
python3 tools/fzn_globals_verify.py 20 20261102 || { echo "fzn_globals_verify: FAIL"; exit 1; }

# Honest-verdict pins for the features this bridge does NOT implement
# (docs/MINIZINC_ANALYSIS.md §10).  Each unsupported predicate must answer
# =====UNKNOWN===== with no solution block, and every model must print *some*
# verdict line -- `var set of 1..4: S` used to make the reader fail and exit 1
# with no output at all.  Two real soundness defects are pinned here: fzn_all_different_set
# was answered SAT by a substring match in the CP all-different heuristic, and
# ortools_array_var_set_element was encoded as an integer element by a prefix
# catch-all.  Discriminating: on the pre-change binary 9/62 checks fail.
# Set domains and the 2-D element family (docs/MINIZINC_ANALYSIS.md §10.6):
# randomized differential against a brute-force enumerator over every set pair,
# with *exact solution-set equality* rather than SAT/UNSAT agreement.  19
# generator families: the set operations, the relation family and its reified
# forms, set_card, set_in (var and constant x, var and parameter sets),
# array set elements, fzn_disjoint, 2-D element.
# A wrong row here is a wrong answer, not a slow one, so this is a hard gate.
python3 tools/fzn_set_verify.py 6 7 || { echo "fzn_set_verify: FAIL"; exit 1; }

# Pure-CNF lane (src/sat.c, docs/SAT_GAP.md): `bool_clause` models go to the
# CDCL core.  Two gates, both hard:
#   sat-selftest   the core alone vs exhaustive truth tables and pigeonhole
#                  (an UNSAT family that brute force cannot reach at n>=6);
#   fzn_sat_verify the routing through the bridge: verdicts, witness validity,
#                  the connective and linear-row encodings (random + exhaustive
#                  sweeps vs truth tables), that the CDCL lane -- not a fallback
#                  -- produced each verdict, `-a` enumeration through that same
#                  lane (the printed set must equal the brute-force/pigeonhole
#                  oracle, each model once), and a cross-lane differential
#                  against the CP engine on the same models.
make sat-selftest >/dev/null 2>&1
./sat-selftest >/dev/null || { echo "sat-selftest: FAIL"; exit 1; }
python3 tools/fzn_sat_verify.py 8 20261125 || { echo "fzn_sat_verify: FAIL"; exit 1; }

python3 tools/fzn_unknown_pins.py || { echo "fzn_unknown_pins: FAIL"; exit 1; }

# A malformed argument list is refused, not reinterpreted (docs/MINIZINC_ANALYSIS.md
# 11.35).  Every handler tested `nargs < expected`, so an argument it did not read was
# dropped silently: `int_abs(xs[1], k, true)` answered with the models of
# `int_abs(xs[1], k)`, and `bool_le(x, y, r)` was the reified relation on the SAT lane
# and the plain assertion on the CP and row lanes.  The argument counts now come from
# the FlatZinc declarations (src/fz_arity.inc, generated by tools/gen_fz_arity.py).
python3 tools/fzn_arity_verify.py || { echo "fzn_arity_verify: FAIL"; exit 1; }

# Mechanical audit of the whole builtin inventory (179 names extracted from the
# cp-sat mznlib and MiniZinc's std builtins, tools/fzn_builtin_inventory.tsv):
# every name is invoked with synthesized well-formed arguments.  Gates that a
# verdict is always printed and that a name with no implementation literal in
# src/fzn.c / src/fz_cp.inc answers UNKNOWN -- this is the invariant that the
# substring/prefix recognisers above broke.
python3 tools/fzn_builtin_audit.py || { echo "fzn_builtin_audit: FAIL"; exit 1; }

# cp-sat (ortools_*) parity batch: differential verifier against the bundled
# fzn-cp-sat oracle + brute force (solution-set equality, UNKNOWN = failure).
# The oracle ships with the MiniZinc bundle, which is not always installed;
# like the GLPK and minizinc sections below, the gate is skipped (loudly) when
# the binary is absent, and `FZN_CP_SAT=/path/to/fzn-cp-sat` enables it.
if [ -x "${FZN_CP_SAT:-/home/user/mz/bin/fzn-cp-sat}" ]; then
  LD_LIBRARY_PATH="${MZ_LIB:-/home/user/mz/lib}" python3 tools/fzn_cpsat_verify.py 8 20261104 || { echo "fzn_cpsat_verify: FAIL"; exit 1; }
elif python3 -c "import ortools" 2>/dev/null; then
  # No MiniZinc bundle, but OR-Tools is importable: run the same gate against
  # the reference oracle (tools/fzn_cpsat_ref.py).  The families it covers --
  # regular, cumulative, circuit/subcircuit, bin packing, network flow -- had NO
  # differential coverage on machines without the bundle, and that is where
  # three solver bugs were found (variable-capacity cumulative, six-argument
  # regular, subcircuit with two disjoint circuits).
  echo "fzn_cpsat_verify: using the in-process reference oracle (ortools, no fzn-cp-sat)"
  FZN_CP_SAT=ref python3 tools/fzn_cpsat_verify.py 8 20261104 || { echo "fzn_cpsat_verify: FAIL"; exit 1; }
else
  echo "fzn_cpsat_verify: SKIPPED (no fzn-cp-sat oracle at ${FZN_CP_SAT:-/home/user/mz/bin/fzn-cp-sat} and no ortools; set FZN_CP_SAT=ref after installing ortools)"
fi

# FlatZinc CONSTANT-FOLDING gate: the same generated instances with a random
# subset of their variables pinned into constant declarations, checked against
# brute force over the free domains with the generators' own semantics.  The
# gates above always pass variables, so they never reach the `x.n == 0`
# branches -- where three encoders used to answer SAT to a model whose own
# semantics is false (float_dom with a constant outside every interval, and
# network flow with an unbalanced node no arc touches or with constant flows).
# Discriminating: on the pre-change binary it reports WRONG verdicts.
if python3 -c "import ortools" 2>/dev/null || [ -x "${FZN_CP_SAT:-/home/user/mz/bin/fzn-cp-sat}" ]; then
  python3 tools/fzn_const_verify.py 5 20261125 4 || { echo "fzn_const_verify: FAIL"; exit 1; }
else
  echo "fzn_const_verify: SKIPPED (needs ortools for tools/fzn_cpsat_verify.py generators)"
fi

# FlatZinc OUTPUT-layer round-trip (roadmap 6.7): re-parse every emitted
# byte; each printed assignment must satisfy every constraint and stay in
# its declared domain (int: exact Fractions; float: scaled 1e-6 LP
# feasibility tolerance), marker protocol exact, -a enumeration matches the
# brute-forced projection set / improving incumbents, UNSAT is
# cross-checked.  This gate caught the cp_set_vals replace-semantics
# fabrication (int_abs printed x1=-5, outside its declared domain, as
# SATISFIABLE) plus a heap-buffer-overflow in the fixed propagator.
# Discriminating: on the pre-change binary it fails 4 pins and 34/2000
# fuzzed models; post-change WRONG=0 over 19500 models (10k+4k+4k across 3
# seeds plus a 1.5k ASan/UBSan/LSan sweep).  Hard gate: rc matters.
python3 tools/fzn_output_check.py 2000 20260815 8 || { echo "fzn_output_check: FAIL"; exit 1; }

# `-a` under an objective enumerates every OPTIMAL solution (two-phase: prove z*,
# then re-solve with the objective pinned and enumerate).  Seventeen hand-written
# models whose encodings introduce auxiliaries -- element selectors (int, var and
# 2-D param), reification, table supports, set-domain membership, bool2int,
# duplicate array entries, cumulative/disjunctive literals, linear and parity ties
# (the parity one with an integer companion variable, so the two-phase enumeration
# runs on the CP lane with six optima) -- each compared against its own brute
# force (projective equality on the optimal set).  Discriminating: 4 of the 17
# fail on 1e252ee (three declines plus an optimum of 2 where the answer is 4).
python3 tools/fzn_allopt_verify.py || { echo "fzn_allopt_verify: FAIL"; exit 1; }
# The Boolean SAT lane has to carry the canonical array folds
# `bool_and/or/xor(xs, b)` -- NOT only the deprecated `array_bool_*` aliases.
# Regression (docs/MINIZINC_ANALYSIS.md 11.28): the lane's binary handler matched
# the bare name with nargs == 2 and set fail=1, which aborts the whole CNF build,
# so every canonical fold in a pure-Boolean model lost the lane and the CP fold
# answered instead.  Up to 13 operands that is invisible (CP finishes); at 14 the
# CP search hits its 200000-node budget and `-a` prints `=====UNKNOWN=====` after
# ~45 s instead of the 8192 parity solutions.  Each case is brute-forced here,
# including the k = 0/1 degenerate folds, a constant result, repeated operands and
# constant elements, a non-Boolean companion variable, and three count/lane pins
# for 300- and 1000-operand parities (past the lane's 256-operand clause buffer,
# where the CP fallback costs ~50 ms per node); the %%mzn-stat: intVariables line
# must also equal the model's own variable count, so a fallback to the CP fold
# fails the case even where CP answers correctly.  Discriminating: 13 of the 28
# cases fail on b58ebfd (parity_xor_14 with 0 blocks / UNKNOWN after 51 s among
# them).
python3 tools/fzn_sat_lane_verify.py || { echo "fzn_sat_lane_verify: FAIL"; exit 1; }
# The same fold on *every* lane (docs/MINIZINC_ANALYSIS.md 11.31): each random
# model is built three times -- pure Boolean (SAT lane), with an integer companion
# (CP/MIP rows) and with a continuous companion (LP/MIP rows) -- and compared
# against the same brute force, with the answering lane asserted from the stats;
# plus a sweep of the asserted array_bool_xor over
# k = 1..13, which pins the SATC_XORCAP boundary and every encoding either side of
# it (a continuous companion past the cap forces the rows leg, so a CP row that
# swallowed everything would be caught).  Then the mixed-parity enumeration at
# k = 12/13, which the CP lane only answers since 11.32/11.33 -- it used to
# truncate at 50 432 of 57 344 (parity) and 83 617 of 114 688 (AND/OR) -- so a
# regression in the `-a` boolean gate, the CP parity row or the CP AND/OR folds
# fails on the exact solution set.  `bool_and/or/xor(x, y, r)` are swept on all
# three lanes too: the binary form is its own parser branch -- and so are the same
# folds under `solve maximize/minimize`, where the optimal set must match brute
# force (a non-linear fold record also flips optimization onto the CP engine).  Half a gate otherwise: every
# earlier repeated-element fold case fed the SAT lane a pure-Boolean model, which
# is exactly how the 11.25 row bug stayed invisible.  The same gate pins the rest
# of the Boolean row vocabulary (11.34): `bool_le(x, y, r)` and `bool_le_reif(x, y, r)`
# must print the same set on every lane, a malformed arity must answer UNKNOWN
# without printing a model, and several of these rows must enumerate past k = 13.
python3 tools/fzn_fold_lane_verify.py || { echo "fzn_fold_lane_verify: FAIL"; exit 1; }
# A truncated search is never a silent one (docs/MINIZINC_ANALYSIS.md 11.30):
# `-a` used to print =====UNKNOWN===== only when it had printed *no* model, so a
# partial stream ended on a `----------` with no verdict at all, and the SAT
# lane's own `-a` budget reported status 2 -- which the CLI turns into the false
# "no lane could certify a verdict (an unsupported form ...)" line.  Both lanes
# are driven into both limits here, including a truncated enumeration *of optima*
# (39 of 126); every run must name the limit, print the verdict line, and never
# close an incomplete enumeration with ==========.  The tool then fuzzes the
# invariant over 48 seeded runs in five families: exactly one verdict line, last.
python3 tools/fzn_truncation_verify.py || { echo "fzn_truncation_verify: FAIL"; exit 1; }

# orbit_len global (procstates 16-bit automaton, docs/PROCSTATES.md):
# 8 pins (incl. honest-decline on oversized index tables), the real
# 65536-state instance re-checked state-by-state against the independent
# C/Python ground truth (max orbit 44 at start 51641), and a 3-mode fuzz.
# Discriminating: on the pre-change binary the run at 60 fuzz models
# reports WRONG=68 (7 pin failures + the real instance + all 60 fuzzed;
# every orbit model is declined UNKNOWN);
# post-change pins OK, real instance OK, 300 fuzzed models WRONG=0 plus a
# 150-model ASan/UBSan/LSan sweep clean.  Hard gate: rc matters.
python3 tools/procstates_orbit_verify.py 120 20260816 || { echo "procstates_orbit_verify: FAIL"; exit 1; }

# functional-graph constraint family (orbit_len / orbit_transient /
# orbit_cycle_len / orbit_on_cycle / orbit_len_capped / array_bool_and,
# docs/FUNCTIONAL_GRAPH.md): pins incl. honest declines, real-instance
# spot checks, and a 4-mode fuzz against an independent Python oracle
# (identity orbit = transient + cycle_len checked inside the models).
# Discriminating: on the pre-change binary it reports pins_bad=5,
# real_bad=7, WRONG=112 at 60 fuzzed models; post-change WRONG=0 at 200
# plus an ASan/UBSan/LSan sweep.  Hard gate: rc matters.
python3 tools/fgraph_verify.py 120 20260818 || { echo "fgraph_verify: FAIL"; exit 1; }

# presolve orbit-chain detector (docs/FUNCTIONAL_GRAPH.md): positive
# mutation suite (maximize / minimize / two-chain / satisfy -a projection)
# where the exact rewrite must fire and the answer must match a Python
# evaluation of the emitted model, plus negatives (extra pin on an
# intermediate, missing AND pair, mutated reif/sum rhs, mixed tables,
# broken chain, output-pinned or objective intermediates) where it must
# stay silent and the generic engine must still answer correctly.
# Discriminating: on the pre-change binary WRONG=16 at 40 cases (positives
# decline UNKNOWN or time out); post-change WRONG=0 at 100.  Hard gate.
python3 tools/orbit_detect_verify.py 60 20260818 || { echo "orbit_detect_verify: FAIL"; exit 1; }

# tolerance semantics sheets (docs/DESIGN.md section 8, roadmap 6.8):
# grep-provable closure - every tolerance-class literal in src/ carries a
# TOLSHEET tag, every tag resolves to a documented sheet row, and no sheet
# row is stale.  Adding a tolerance without documenting it (or
# documentation rotting past a refactor) fails this gate.
python3 tools/tolsheet_check.py || { echo "tolsheet_check: FAIL"; exit 1; }

# unified evidence objects (roadmap 6.4): every verdict-printing CLI exit
# (LP OPTIMAL/INFEASIBLE/UNBOUNDED, MIP point + proven-optimal bound
# stamp, QP optimal/unbounded KKT+recession, fzn optimize/UNSAT lanes)
# now passes a PsvCert claim through psv_cert_check; REJECT/DEFER degrade
# the print to the honest class.  cert_inject drives the REAL engines on
# randomized instances and must (a) accept 100% of TRUE claims - any
# legit false-rejection is a certificate-layer bug, (b) reject 100% of
# large corruptions (out-of-box pushes, objective drifts, integer
# off-by-one, negated/permuted rays, feasible-but-suboptimal false
# OPTIMAL claims, row-normal point corruption, flipped statuses), (c)
# reject 100% of directed 1-ulp corruption on the zero-width
# snapped-integer MIP surface; the tolerance-absorbing LP/QP ulp lanes
# are reported honestly, not asserted (see AUDIT addendum 12).
# Discriminating: pre-change binaries cannot build this (cert.h absent);
# during development the harness caught 9/20 legit mipsolve-class
# false-rejects (symmetric bound-coherence vs the root integrality gap)
# and two non-adversarial injection families.  Hard gate: rc matters.
make cert_inject >/dev/null 2>&1
./cert_inject 200 20260818 || { echo "cert_inject: FAIL"; exit 1; }
./cert_inject 200 777 || { echo "cert_inject (seed 777): FAIL"; exit 1; }
# CLI-lane pin: the MIP certificate's bound-coherence stamp is
# DIRECTIONAL (an upper bound never sits below a max incumbent; mirror
# for min), because the engine's best_bound keeps the root-relaxation
# bound forever - the residual |bb - obj| of a proven optimum IS the
# model's integrality gap.  This 0-1 knapsack has root relaxation 11.75
# vs integer optimum 10: a symmetric |bb - obj| window false-rejects it.
make mipsolve >/dev/null 2>&1
mip_pin=$(./mipsolve examples/knap_gap.lp 2 0 1 --print)
echo "$mip_pin" | grep -q "status: OPTIMAL"  || { echo "knap_gap cert pin: FAIL (no OPTIMAL)";  exit 1; }
echo "$mip_pin" | grep -q "objective: 10"    || { echo "knap_gap cert pin: FAIL (objective)";    exit 1; }
echo "$mip_pin" | grep -q "x\[1\] = 0"       || { echo "knap_gap cert pin: FAIL (point)";        exit 1; }
echo "  knap_gap: OPTIMAL 10 through the MIP certificate lane  OK"

if command -v minizinc >/dev/null 2>&1; then
  echo "[8.5/8] MiniZinc differential (compile .mzn -> fzn -> psolve vs Gecode)..."
  python3 tools/mzn_diff.py | tail -1
  echo "[8.75/8] MiniZinc full benchmark suite..."
  python3 tools/mzn_bench.py | tail -2
else
  echo "[8.5/8] MiniZinc differential SKIPPED (minizinc not installed)"
fi

echo "[9/10] Fixed-point exact-rational LP solver (fxsolve) vs double lpsolve..."
make fxsolve >/dev/null 2>&1
./fxsolve examples/prodplan.lp | grep -E "objective \(dec\):" | tr '\n' ' '; echo "(expect 26)"
./fxsolve examples/diet.lp | grep -E "objective \(dec\):" | tr '\n' ' '; echo "(expect 1.32 exact)"
./fxsolve examples/transport.lp | grep -E "objective \(dec\):" | tr '\n' ' '; echo "(expect 94.5 exact)"
echo -n "  exact demo (double vs fixed): "
echo -n "double="; ./lpsolve examples/exact.lp | grep -oE "objective:.*"
echo -n "  fixed="; ./fxsolve examples/exact.lp | grep -oE "objective \(exact\):.*"
echo -n "fx_exact_test (exact feasibility/objective in Fractions, 64-vs-128-bit): "
python3 tools/fx_exact_test.py 200 7 | head -1 | sed 's/.*: //'
echo -n "fx_verify (random feasible+arbitrary LPs vs double, incl. status): "
python3 tools/fx_verify.py 300 99 | sed 's/.*: //'
echo -n "fx_bench (examples): "
make fx_bench >/dev/null 2>&1
./fx_bench examples/prodplan.lp examples/diet.lp examples/transport.lp | tail -1

echo "[10/10] Out-of-memory injection (every allocation made to fail in turn)..."
python3 tools/oom_test.py | tail -3

echo "Done."
