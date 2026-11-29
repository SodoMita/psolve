#!/usr/bin/env python3
"""Mechanical audit of the FlatZinc builtin inventory against `fznsolve`.

The inventory (`tools/fzn_builtin_inventory.tsv`, 244 predicates) is extracted
from the two sources that decide what can appear in a `.fzn` file:

  * `ortools/flatzinc/mznlib/` in google/or-tools -- the library
    `minizinc --solver cp-sat` compiles against, and
  * `share/minizinc/std/flatzinc_builtins.mzn` in MiniZinc/libminizinc -- the
    generic builtins every solver has to accept.

For every predicate the audit synthesizes a well-formed call from its declared
signature, runs `fznsolve` on it and checks two invariants:

  (1) a *verdict* is always printed and the process exits 0.  Half a verdict
      (an empty stdout with exit 1) is indistinguishable from a crash for a
      MiniZinc driver, and `var set of 1..4: S` used to do exactly that;
  (2) any predicate the bridge does **not** implement (no name literal in
      `src/fzn.c` / `src/fz_cp.inc`) answers `=====UNKNOWN=====` with no
      solution block.  This is the invariant that broke: a substring test in
      the CP heuristic answered SAT for `fzn_all_different_set`, and a prefix
      catch-all encoded `ortools_array_var_set_element` as an integer element.

Predicates the bridge does implement are only checked for (1): the synthesized
arguments are semantically arbitrary, so an UNSAT or an UNKNOWN there is a
legitimate answer and only the presence of a verdict is gated.

Usage: fzn_builtin_audit.py [-v] [--only NAME] [--list-missing]
       FZNSOLVE=/path/to/fznsolve to override the binary
"""
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FZ = os.environ.get("FZNSOLVE", os.path.join(ROOT, "fznsolve"))
INVENTORY = os.path.join(HERE, "fzn_builtin_inventory.tsv")

UNKNOWN = "=====UNKNOWN====="
COMPLETE = "=========="
UNSAT = "=====UNSATISFIABLE====="
BLOCK = "----------"

# variables the synthesizer introduces (all output so the model prints them)
N_ARR = 2          # elements per 1-D array argument
DOM = (1, 3)       # integer domain for synthesized variables


# ---------------------------------------------------------------------------
# Which names does the bridge actually implement?  Exactly the string literals
# it compares a predicate name against, plus the alias rule `cp_pred_is`
# applies (it strips an `fzn_` / `gecode_` prefix before comparing).
# ---------------------------------------------------------------------------
def handled_names():
    lit = set()
    for rel in ("src/fzn.c", "src/fz_cp.inc", "src/fz_set.inc"):
        text = open(os.path.join(ROOT, rel), errors="ignore").read()
        for m in re.finditer(r'(?:strcmp|strncmp|cp_pred_is)\s*\(\s*[^,]+,\s*"([^"]+)"', text):
            lit.add(m.group(1))
        for m in re.finditer(r'strcmp\s*\(\s*"([^"]+)"\s*,', text):
            lit.add(m.group(1))

    # Deliberately *not* a prefix table: a `strncmp(p,"float_",6)` or a
    # `strstr(p,"_element")` elsewhere in a handler does not mean the bridge
    # implements every name with that prefix -- treating prefixes as
    # implementations is exactly how ortools_array_var_set_element came to be
    # encoded as an integer element.  Only whole-name literals count, modulo
    # the fzn_/gecode_ alias rule that `cp_pred_is` applies.
    def handled(name):
        if name in lit:
            return True
        for pre in ("fzn_", "gecode_", "ortools_"):
            if name.startswith(pre) and name[len(pre):] in lit:
                return True
        return False

    return handled


# ---------------------------------------------------------------------------
# Signature -> FlatZinc model
# ---------------------------------------------------------------------------
def split_params(sig):
    """`predicate f(a b, c d)` -> ["a b", "c d"] (top-level commas only)."""
    inside = sig[sig.index("(") + 1:]
    inside = inside[:inside.rfind(")")]
    inside = re.sub(r"::\s*[A-Za-z0-9_.]+(\s+[0-9.]+)?", "", inside)
    out, depth, cur = [], 0, ""
    for ch in inside:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return [p for p in out if p.strip()]


class Synth:
    """Builds declarations and argument text for a predicate signature."""

    def __init__(self):
        self.decls = []
        self.n = 0

    def _var(self, kind, lo, hi):
        self.n += 1
        nm = f"a{self.n}"
        if kind == "bool":
            self.decls.append(f"var bool: {nm} :: output_var;")
        elif kind == "float":
            self.decls.append(f"var 0.5..0.9: {nm} :: output_var;")
        elif kind == "set":
            self.decls.append(f"var set of {lo}..{hi}: {nm} :: output_var;")
        else:
            self.decls.append(f"var {lo}..{hi}: {nm} :: output_var;")
        return nm

    def scalar(self, typ):
        t = typ.strip()
        if t == "var set of int":
            return self._var("set", 1, 2)
        if t == "set of int":
            return "1..2"
        if t == "set of float":
            return "0.5..1.0"
        if t == "var int":
            return self._var("int", DOM[0], DOM[1])
        if t == "int":
            return "2"
        if t == "var bool":
            return self._var("bool", 0, 1)
        if t == "bool":
            return "true"
        if t == "var float":
            return self._var("float", 0, 1)
        if t == "float":
            return "0.5"
        return None

    def arg(self, typ):
        t = re.sub(r"\s+", " ", typ.strip())
        m = re.match(r"array\s*\[([^\]]*)\]\s*of\s+(.*)$", t)
        if not m:
            return self.scalar(t)
        dims = self._dims(m.group(1))
        base = re.sub(r"\s+", " ", m.group(2)).strip()
        if dims is None or dimensions_unsupported(dims):
            return None
        if len(dims) == 1:
            elts = []
            for _ in range(N_ARR):
                if base in ("int", "bool", "float", "set of int"):
                    elts.append(self.scalar(base))
                else:
                    v = self.scalar(base)
                    if v is None:
                        return None
                    elts.append(v)
            if dims[0][1] - dims[0][0] + 1 != N_ARR:
                return None
            return "[" + ", ".join(elts) + "]"
        if len(dims) == 2:
            (l1, u1), (l2, u2) = dims
            if (l1, u1) != (1, 2) or (l2, u2) != (1, 2):
                return None
            elts = []
            for _ in range(4):
                v = self.scalar(base)
                if v is None:
                    return None
                elts.append(v)
            return "array2d(1,2,1,2,[" + ", ".join(elts) + "])"
        return None

    @staticmethod
    def _dims(text):
        """`int` -> [(1,2)]; `int, int` / `int,int` -> [(1,2),(1,2)]."""
        parts = [p.strip() for p in text.split(",")]
        if not parts or any(p != "int" for p in parts):
            return None
        if text.strip() == "int":
            return [(1, N_ARR)]
        return [(1, 2)] * len(parts)


def dimensions_unsupported(dims):
    return len(dims) > 2


def build_model(sig):
    """Returns FlatZinc text for `predicate` invocation, or None if the
    signature uses a shape the synthesizer does not model."""
    params = split_params(sig)
    if not params:
        return None
    name = sig[len("predicate "):sig.index("(")].strip()
    syn = Synth()
    args = []
    for p in params:
        if ":" not in p:
            return None
        typ, _ = p.rsplit(":", 1)
        a = syn.arg(typ)
        if a is None:
            return None
        args.append(a)
    body = "\n".join(syn.decls) + "\n"
    body += f"constraint {name}({', '.join(args)});\n"
    body += "solve satisfy;\n"
    return body


def run_fzn(text, *options, timeout=60):
    fd, path = tempfile.mkstemp(suffix=".fzn")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        try:
            return subprocess.run([FZ, *options, path], capture_output=True,
                                  text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def verdict_of(out):
    if UNSAT in out:
        return "UNSAT"
    if UNKNOWN in out:
        return "UNKNOWN"
    if BLOCK in out or COMPLETE in out:
        return "SAT"
    return "NONE"


def load_inventory():
    rows = []
    with open(INVENTORY) as fh:
        for line in fh:
            line = line.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            name, origin, sig = line.split("\t", 2)
            rows.append((name, origin, sig))
    return rows


def main():
    argv = sys.argv[1:]
    verbose = "-v" in argv
    only = None
    if "--only" in argv:
        only = argv[argv.index("--only") + 1]
    list_missing = "--list-missing" in argv

    handled = handled_names()
    rows = load_inventory()
    ok = wrong = skipped = 0
    unhandled = []
    per_origin = {}
    for name, origin, sig in rows:
        if only and only != name:
            continue
        is_handled = handled(name)
        if not is_handled:
            unhandled.append(name)
        text = build_model(sig)
        if text is None:
            skipped += 1
            if verbose:
                print(f"[{name}] skipped: signature not modelled ({sig})")
            continue
        for o in origin.split("+"):
            per_origin.setdefault(o, [0, 0])[0 if is_handled else 1] += 1
        proc = run_fzn(text)
        if proc is None:
            print(f"[{name}] timeout -> WRONG")
            wrong += 1
            continue
        if proc.returncode != 0:
            tail = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "(no stderr)"
            print(f"[{name}] exit {proc.returncode} without a verdict ({tail}) -> WRONG")
            wrong += 1
            continue
        v = verdict_of(proc.stdout)
        if v == "NONE":
            print(f"[{name}] no verdict line printed -> WRONG")
            wrong += 1
            continue
        if not is_handled and v != "UNKNOWN":
            print(f"[{name}] not implemented but answered {v} -> WRONG")
            wrong += 1
            continue
        if verbose:
            print(f"[{name}] {'handled' if is_handled else 'declined'} -> {v}")
        ok += 1

    print(f"fzn_builtin_audit: OK={ok} WRONG={wrong} skipped={skipped} "
          f"declined={len(unhandled)}/{len(rows)} (inventory {os.path.basename(INVENTORY)})")
    for origin in sorted(per_origin):
        h, d = per_origin[origin]
        print(f"  {origin:24s} implemented {h}/{h + d}")
    if list_missing:
        print("declined (no implementation, answers UNKNOWN):")
        for n in unhandled:
            print("   ", n)
    return 0 if wrong == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
