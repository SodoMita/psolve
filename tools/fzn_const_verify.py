#!/usr/bin/env python3
"""Partially-constant verifier for the predicate batch in src/fzn.c.

The cp-sat gate (tools/fzn_cpsat_verify.py) always passes *variables* to a
predicate, so it never reaches the branches that fold a constant argument --
the paths that decide a constraint on the spot and either drop the row or make
the model infeasible.  Those branches are where an encoder quietly answers SAT
to a model whose own semantics is false, and nothing in the suite looked there.

This gate takes the same generated instances and, for each sample, *pins a
random subset of the variables* into constant declarations.  It then requires

    fznsolve -a on the pinned model  ==  brute force over the free domains
                                        using the generator's own check()

both as a verdict and as a solution set.  The degenerate samples (everything
pinned, nothing pinned) are the constant-only and the all-variable cases, so one
gate covers the whole range between the two existing ones.

Found this way (all three answered SAT to a model whose semantics is false):

  * `float_dom(5.0, [0.0, 1.0])` -- the "infeasible" row it wrote shifted to a
    satisfiable one;
  * `ortools_network_flow*` with a balance on a node no arc touches -- its row
    was never emitted;
  * `ortools_network_flow*` with constant flows -- the balance row was dropped
    because the row had no variables left (`R.n == 0`), even though its constant
    net flow was non-zero.

Usage: fzn_const_verify.py [N] [seed] [samples-per-instance]
Env: FZNSOLVE overridable.
"""
import itertools
import os
import random
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fzn_cpsat_verify as gate  # noqa: E402

FZ = os.environ.get("FZNSOLVE", gate.FZ)

ARRAY_DECL = re.compile(
    r"^array\[1\.\.(\d+)\] of var (-?\d+)\.\.(-?\d+): (\w+)"
    r"( :: output_array\(\[1\.\.\d+\]\))?;$", re.M)
SCALAR_DECL = re.compile(
    r"^var (-?\d+)\.\.(-?\d+): (\w+) :: output_var;$", re.M)


def run(text, *options):
    fd, path = tempfile.mkstemp(suffix=".fzn")
    try:
        os.write(fd, text.encode())
        os.close(fd)
        p = subprocess.run([FZ, *options, path], capture_output=True, text=True,
                           timeout=60)
        return p.stdout
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
        os.unlink(path)


def pin(text, name, value):
    """Rewrite the declaration of `name` as a constant holding `value`."""
    if isinstance(value, list):
        vals = ",".join(str(v) for v in value)
        hit = []

        def repl(m):
            if m.group(4) != name:
                return m.group(0)
            hit.append(1)
            return f"array[1..{len(value)}] of int: {name} = [{vals}];"
        new = ARRAY_DECL.sub(repl, text)
        return new if hit else None

    hit = []

    def repl_s(m):
        if m.group(3) != name:
            return m.group(0)
        hit.append(1)
        return f"int: {name} = {value};"
    new = SCALAR_DECL.sub(repl_s, text)
    return new if hit else None


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 20261125
    samples = int(sys.argv[3]) if len(sys.argv) > 3 else 4
    rng = random.Random(seed)
    ok = wrong = unknown = skipped = 0
    for fam, gen in gate.GENERATORS.items():
        for k in range(n):
            inst = gen(rng)
            for s in range(samples):
                # pin each name with probability 1/2; s==0 pins everything,
                # s==1 pins nothing, so both endpoints are always exercised.
                if s == 0:
                    fixed = set(inst.names)
                elif s == 1:
                    fixed = set()
                else:
                    fixed = {nm for nm in inst.names if rng.random() < 0.5}
                text = inst.text
                pinned = {}
                for nm in sorted(fixed):
                    val = rng.choice(inst.domains[nm])
                    new = pin(text, nm, val)
                    if new is None:
                        text = None
                        break
                    text, pinned[nm] = new, val
                if text is None:
                    skipped += 1
                    continue
                free = [nm for nm in inst.names if nm not in pinned]
                expected = set()
                for combo in itertools.product(*[inst.domains[nm] for nm in free]):
                    asg = dict(pinned)
                    asg.update(dict(zip(free, combo)))
                    if inst.check(asg):
                        expected.add(inst.key(asg))
                out = run(text, "-a")
                st = gate.status_of(out)
                if st == "UNKNOWN":
                    print(f"[{fam}.{k}/{s}] pinned model stayed UNKNOWN "
                          f"({len(expected)} solutions expected)")
                    unknown += 1
                    continue
                got = set()
                for blk in gate.parse_blocks(out):
                    asg = dict(pinned)
                    asg.update(blk)
                    got.add(inst.key(asg))
                exp_sat = len(expected) > 0
                if (st == "SAT") != exp_sat:
                    print(f"[{fam}.{k}/{s}] WRONG verdict: fznsolve says {st}, "
                          f"brute force says {'SAT' if exp_sat else 'UNSAT'}"
                          f" (pinned {sorted(pinned)})")
                    wrong += 1
                    continue
                if st == "SAT" and free and got != expected:
                    print(f"[{fam}.{k}/{s}] WRONG set: got {len(got)} "
                          f"expected {len(expected)} (pinned {sorted(pinned)})")
                    wrong += 1
                    continue
                ok += 1
    print(f"fzn_const_verify: OK={ok} WRONG={wrong} UNKNOWN={unknown} "
          f"SKIPPED={skipped} (seed {seed}, N={n}, samples={samples})")
    return 0 if wrong == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
