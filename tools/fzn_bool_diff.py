#!/usr/bin/env python3
"""Exhaustive and seeded Boolean FlatZinc differential against a truth-table oracle.

No external solver is required: all assignments are exhaustively evaluated in
Python, then compared to fznsolve's complete -a output, including UNSAT.
"""
import itertools
import os
from pathlib import Path
import random
import re
import subprocess
import tempfile

SOLVER = Path(os.environ.get('FZNSOLVE', Path(__file__).resolve().parent.parent / 'fznsolve'))
OPS = {'bool_and': lambda a, b: a and b,
       'bool_or': lambda a, b: a or b,
       'bool_xor': lambda a, b: a != b}


def check(constraints, declarations, names):
    source = declarations + '\n' + '\n'.join(
        f'constraint {op}({a}, {b}, {r});' for op, a, b, r in constraints
    ) + '\nsolve satisfy;\n'
    expected = set()
    for values in itertools.product((False, True), repeat=len(names)):
        env = dict(zip(names, values), false=False, true=True, yes=True, no=False)
        if all(OPS[op](env[a], env[b]) == env[r] for op, a, b, r in constraints):
            expected.add(values)
    with tempfile.NamedTemporaryFile('w', suffix='.fzn') as f:
        f.write(source); f.flush()
        result = subprocess.run([str(SOLVER), '-a', f.name], text=True,
                                capture_output=True, timeout=10)
    out = result.stdout
    if result.returncode or '=====UNKNOWN=====' in out:
        raise AssertionError(f'{source}\nreturn={result.returncode}\n{out}\n{result.stderr}')
    actual = []
    for block in out.split('----------')[:-1]:
        matches = dict(re.findall(r'\b(\w+)\s*=\s*(true|false);', block))
        if set(matches) != set(names):
            raise AssertionError(f'missing output variables: {source}\n{out}')
        actual.append(tuple(matches[name] == 'true' for name in names))
    if (set(actual) != expected or len(actual) != len(expected) or
            ('=====UNSATISFIABLE=====' in out) != (not expected) or
            (bool(expected) and '==========' not in out)):
        raise AssertionError(f'{source}\nexpected={expected} actual={actual}\n{out}\n{result.stderr}')


ARRAY_FOLDS = {'bool_and': all, 'bool_or': any,
                'array_bool_and': all, 'array_bool_or': any}
PARITY = ('bool_xor', 'array_bool_xor')


def check_array(name, elems, result, decl, names):
    """One model in the canonical array form: `name([elems], result)`.

    `bool_and`/`bool_or`/`bool_xor` take an array *and* a result in the FlatZinc
    library (the `array_bool_*` names are the deprecated aliases, and
    `array_bool_xor` is the asserted one-argument parity).  Only the 3-argument
    binary form of the same names used to reach an encoder, so these shapes are
    checked against the truth table here.
    """
    asserted = name == 'array_bool_xor'
    call = (f'{name}([{", ".join(elems)}])' if asserted
            else f'{name}([{", ".join(elems)}], {result})')
    source = decl + '\n' + f'constraint {call};\nsolve satisfy;\n'
    fold = ARRAY_FOLDS.get(name)
    expected = set()
    for values in itertools.product((False, True), repeat=len(names)):
        env = dict(zip(names, values), false=False, true=True, yes=True, no=False)
        vals = [env[e] for e in elems]
        truth = (sum(1 for v in vals if v) % 2 == 1) if name in PARITY else fold(vals)
        if asserted:
            if truth:
                expected.add(values)
        elif truth == env[result]:
            expected.add(values)
    with tempfile.NamedTemporaryFile('w', suffix='.fzn') as f:
        f.write(source); f.flush()
        result_proc = subprocess.run([str(SOLVER), '-a', f.name], text=True,
                                     capture_output=True, timeout=30)
    out = result_proc.stdout
    if result_proc.returncode or '=====UNKNOWN=====' in out:
        raise AssertionError(f'{source}\nreturn={result_proc.returncode}\n{out}\n'
                             f'{result_proc.stderr}')
    actual = []
    for block in out.split('----------')[:-1]:
        matches = dict(re.findall(r'\b(\w+)\s*=\s*(true|false);', block))
        if set(matches) != set(names):
            raise AssertionError(f'missing output variables: {source}\n{out}')
        actual.append(tuple(matches[nm] == 'true' for nm in names))
    if (set(actual) != expected or len(actual) != len(expected) or
            ('=====UNSATISFIABLE=====' in out) != (not expected) or
            (bool(expected) and '==========' not in out)):
        raise AssertionError(f'{source}\nexpected={expected} actual={actual}\n'
                             f'{out}\n{result_proc.stderr}')


def main():
    # Every operator and every possible mix of constants, two distinct vars,
    # repeated operands/results, including named Boolean parameter aliases.
    decl = 'var bool: x :: output_var; var bool: y :: output_var;\nbool: yes = true; bool: no = false;'
    terms = ('false', 'true', 'x', 'y')
    count = 0
    for op in OPS:
        for args in itertools.product(terms, repeat=3):
            check([(op, *args)], decl, ('x', 'y')); count += 1
    # All constant models have no decision variable/dummy-output dependence.
    for op in OPS:
        for args in itertools.product(('no', 'yes'), repeat=3):
            check([(op, *args)], 'bool: yes = true; bool: no = false;', ()); count += 1
    rng = random.Random(20261101)
    terms = ('false', 'true', 'yes', 'no', 'x', 'y')
    for _ in range(100):
        cs = [(rng.choice(tuple(OPS)), *(rng.choice(terms) for _ in range(3)))
              for _ in range(rng.randrange(1, 6))]
        check(cs, decl, ('x', 'y')); count += 1
    # The canonical array forms: every mix of constants and variables over short
    # arrays, for the folds, the deprecated aliases and the asserted parity.
    adecl = decl + ' var bool: r :: output_var;'
    anames = ('x', 'y', 'r')
    for op in ('bool_and', 'bool_or', 'bool_xor'):
        for n in range(0, 4):
            for elems in itertools.product(terms, repeat=n):
                check_array(op, elems, 'r', adecl, anames); count += 1
    for op in ('array_bool_and', 'array_bool_or', 'array_bool_xor'):
        for n in range(0, 3):
            for elems in itertools.product(terms, repeat=n):
                check_array(op, elems, 'r', adecl, anames); count += 1
    # Longer parities cross the SAT lane's 8-operand cap and hand the model to the
    # CP fold, so both encodings of the same relation are compared to one oracle.
    for n in (6, 7, 8, 9, 10, 12):
        for _ in range(3):
            elems = tuple(rng.choice(terms) for _ in range(n))
            check_array('bool_xor', elems, 'r', adecl, anames); count += 1
            check_array('array_bool_xor', elems, 'r', adecl, anames); count += 1
    # A constant result pins the fold, which is the shape a flattened model takes
    # when the result of a fold is decided elsewhere.
    for op in ('bool_and', 'bool_or', 'bool_xor'):
        for res in ('true', 'false'):
            for n in range(0, 4):
                for elems in itertools.product(('false', 'true', 'x'), repeat=n):
                    check_array(op, elems, res, decl, ('x', 'y')); count += 1
    print(f'fzn_bool_diff: {count} models match exhaustive Boolean truth-table oracle')


if __name__ == '__main__':
    main()
