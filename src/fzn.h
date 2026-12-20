#ifndef PSOLVE_FZN_H
#define PSOLVE_FZN_H

/* FlatZinc reader + solver bridge (Phase 3, in progress).
 *
 * Parses a FlatZinc (.fzn) file produced by the MiniZinc compiler and solves
 * the subset of constraints it can handle natively (linear int/bool/float
 * constraints, int_lin_*, bool_*, set_in, all_different, table, circuit,
 * cumulative, ...)
 * with the LP
 * solver.  Nonlinear/unhandled constraints are reported so the driver can
 * return =====UNKNOWN===== rather than silently giving a wrong answer.
 *
 * This file defines the parsed model structures and the read/solve API.  The
 * current implementation covers:
 *   - full lexer (identifiers, ints, floats, strings, keywords, symbols)
 *   - parser for predicate/par/var declarations, arrays, annotations, solve
 *   - name->index map, array index ranges, domain (l..u) annotations
 *   - linear + simple nonlinear constraint dispatch table
 *   - solve satisfy / minimize / maximize, FlatZinc output + stats
 */

/* ------------------------------------------------------------------ */
/* Parsed model                                                        */
/* ------------------------------------------------------------------ */

typedef enum {
    FZ_K_NONE = 0,
    FZ_K_INT, FZ_K_FLOAT, FZ_K_BOOL
} FZKind;

/* one declared name: either a parameter (fixed value / par array) or a
 * decision variable (var / var array) */
typedef struct {
    char *name;        /* declared name */
    FZKind kind;       /* int/float/bool */
    int   is_var;      /* 1 = decision variable, 0 = parameter */
    int   is_array;    /* 1 = array decl */
    int   n;           /* number of elements (array) or 1 (scalar) */
    int   n_set;       /* the extent was written out: n = 0 is then an empty array */
    int   index_lo;    /* FlatZinc lower array index (1 for scalars/default arrays) */
    int   index_lo2;   /* second dimension's lower index (2-D arrays), 1 if unused */
    int   n2;          /* second dimension's extent (2-D arrays), 0 if unused */
    int   base_idx;    /* first solver index for owned contiguous vars */
    int   is_output;   /* ::output_var / ::output_array */
    /* An initialized var declaration is an alias/view in FlatZinc.  Each
       element either references an existing solver variable (alias_idx[e]>=0)
       or is a fixed alias_const[e] (alias_idx[e]<0).  NULL means owned,
       contiguous variables beginning at base_idx. */
    int   *alias_idx;
    double *alias_const;
    /* parameter value(s) */
    double *par;       /* fixed values for parameters (NULL if var) */
    int   *par_int;
    /* domain bounds for vars (from :: l..u annotation); -inf/+inf if unset */
    double *lo, *hi;
    int   has_lo, has_hi;   /* any element has a bound */
    long  *setvals; int nset;  /* exact set domain (if gapped), for SOS1 */
    int is_alias;      /* var-array that aliases already-declared vars */
    /* Set-typed declaration: `set of <universe>`, `var set of <universe>`, or
       an array of either.  A set variable is one 0/1 membership column per
       (element, universe value): column base_idx + e*vw + (v - set_lo).  A
       parameter set keeps its bits in pset (n*vw bytes).  setmask marks the
       values the declared universe allows (NULL = every value in lo..hi).
       has_set_decl is set instead when a set declaration cannot be
       represented at all; fz_solve then answers UNKNOWN. */
    int  is_set;
    int  vw;                 /* universe values per element (hi-lo+1) */
    long set_lo, set_hi;     /* universe bounds */
    unsigned char *pset;     /* parameter sets: n*vw membership bits */
    unsigned char *setmask;  /* var sets: allowed-value mask (NULL = all) */
} FZDecl;

typedef struct {
    int  npred;
    /* not stored in detail; predicate decls are skipped (builtins known) */
} FZPred;

/* A parsed search annotation (`solve :: int_search([x, y], first_fail,
   indomain_min, complete) ...`).  Search hints are advisory in MiniZinc; this
   engine applies the ones it has an exact counterpart for -- the CP search's
   variable choice (first_fail is its default, input_order the alternative) and
   its value order (indomain_min is the default, indomain_max the alternative) --
   and reports the rest instead of pretending.  `prio` lists the variables the
   annotation names, in its order: they are branched on first. */
typedef struct {
    int  valid;       /* 1 = understood and applied by the CP search */
    int  var_choice;  /* 0 = first_fail (smallest domain), 1 = input_order */
    int  val_choice;  /* 0 = indomain_min, 1 = indomain_max */
    int  nprio;
    int *prio;
} FZSearch;

/* a linear term list used both for constraint rows and the objective */
typedef struct {
    int   n;
    int   *idx;        /* variable indices */
    double *coef;      /* coefficients */
    double constant;   /* constant term */
} FZLin;

/* one constraint: predicate name + raw argument tokens are re-parsed by the
   handler; we store a serialized arg list for dispatch. */
typedef struct FZConstr {
    char *pred;               /* predicate name, e.g. "int_lin_le" */
    char **args;              /* raw argument strings (for simple cases) */
    int   nargs;
    int   handled;            /* set by handler */
    /* The item as written, when the reader had to rewrite it (`x = 4` becomes
       int_eq(x, 4)).  Diagnostics quote this, not the synthesised predicate. */
    char *orig;
    struct FZConstr *next;
} FZConstr;

typedef struct {
    FZDecl *decls;
    int  ndecl, cap_decl;
    FZConstr *constr;
    int  nconstr;
    int  nvars;        /* total decision variables (scalar + array elements) */
    /* A set-typed declaration (`var set of ...`, `set of ...`, or an array of
       either) was seen.  This bridge has no set representation, so the model
       is reported UNKNOWN instead of being solved as if the set were an
       integer: the constraint semantics that mention it are simply not
       expressible here. */
    int  has_set_decl;
    /* An integer literal beyond 2^53 (or beyond int64) was read: the reader
       stores every number in a double, so that literal was already rounded and
       no lane can answer for the model as written.  fz_solve reports UNKNOWN
       rather than a verdict about a nearby model. */
    int  inexact_int;
    /* Text of the solve item's search annotation (`:: int_search(...)`), or
       NULL.  The engine has no decision strategies: the annotation is reported
       as ignored on stderr instead of being silently dropped, and the objective
       of an annotated minimize/maximize is still read (it used to be lost). */
    /* A `constraint` item the reader cannot represent as a predicate or a
       relation (`constraint not b;`, `constraint b1 \/ b2;`): the text of the
       first such item.  It used to fall off the end of the reader's constraint
       branch and be dropped silently, so the model answered was the model minus
       that item.  fz_solve declines with the item quoted instead. */
    char *bad_constr;
    /* An optional variable was declared (`var opt 0..3: x`, `array [1..n] of var
       opt int`).  MiniZinc represents one as a value plus an "absent" flag; no lane
       here can, so fz_solve declines with a reason instead of solving the model as
       the non-optional one or aborting the read. */
    int  has_opt_decl;
    /* A declaration with an empty domain (`var 5..1: x`, `array [1..2] of 5..1:
       p`).  No assignment can satisfy the declaration, so the model is
       unsatisfiable: fz_solve answers UNSATISFIABLE (status 1) instead of the
       reader aborting with no verdict line. */
    int  empty_domain;
    /* A constraint whose argument count does not match its FlatZinc declaration
       (`int_abs(x, y, z)`): every handler reads a minimum number of arguments,
       so it would answer the constraint minus the extra one.  The message names
       the predicate and both counts; fz_solve declines with it. */
    char *bad_arity;
    /* A name declared twice (`var 1..3: x; var 1..9: x;`).  find_decl() binds
       constraints to the first declaration and the printer prints both, so the
       run used to print two different values for one name.  FlatZinc forbids
       it; fz_solve declines rather than pick one. */
    char *dup_decl;
    int  nsolve;       /* solve items seen: more than one has no single answer */
    /* Nothing at all was read: no declaration, no constraint, no solve item.
       Such a file is not a model, and answering it with a satisfied `----------`
       claims a solution to something that was never written. */
    int  empty_file;
    char *search_ann;
    FZSearch search;               /* parsed form of search_ann (see above) */
    /* An objective the reader could not turn into a linear form (`x*x`, a name
       that is not a variable, `div`/`mod`...).  The solve item used to fall
       back to `satisfy` in silence, so a MINIMIZE model was answered with an
       arbitrary witness that looked like an ordinary solution.  The text is
       kept for the notice; fz_solve declines the model (status 2). */
    char *objective_bad;
    /* `-a` under an objective, phase 2: phase 1 proves the optimum z* (an
       ordinary single-solution solve), phase 2 re-solves with the objective
       pinned to z* and enumerates.  MiniZinc's -a means "all solutions", which
       for an optimization model is every optimal solution; the enumeration lane
       only ran for `satisfy`, so -a under an objective printed the last
       improving node and nothing else. */
    int    has_opt_eq;
    double opt_eq;
    /* solve item */
    int  solve_kind;   /* 0 satisfy, 1 minimize, 2 maximize */
    FZLin objective;   /* for minimize/maximize */
    int  solve_expr_is_var; /* if objective is just a var */
    char *file;
} FZModel;

/* Read a .fzn file into a model.  Returns 0 on success, -1 on parse error.
 * The model owns all memory (free with fz_model_free). */
int  fz_read(const char *path, FZModel *m);

/* Disable the solve-item search annotation after reading a model.  This is
 * the FlatZinc driver's `-f`/free-search policy: the bridge's deterministic
 * default heuristic is used instead of silently pretending to honor a
 * MiniZinc decision strategy.  The owned annotation text and parsed variable
 * list are released, so callers can still use the same model normally and
 * fz_model_free() remains safe. */
void fz_disable_search(FZModel *m);

/* Solve the model with the LP solver; fills an FZSolution. */
typedef struct {
    int  status;         /* 0 solved, 1 unsat, 2 unknown (unhandled/unbounded),
                            3 parse error, 4 node/time limit */
    int  nvars;
    double *x;           /* value per solver variable index */
    double obj;
    long  iters;
    long  nodes;
    double best_bound;
    long  farkas_certs;  /* MIP path: node relaxations pruned by the
                            directed-rounding Farkas certificate (skipped the
                            exact-rational re-solve such verdicts used to cost) */
    long  fx_solves;     /* MIP path: relaxations handed to the exact fx solver */
    long  node_limit;
    int   all_solutions; /* 1 = output all solutions / intermediate incumbents */
    int   search_honored; /* the CP search applied the model's annotation */
    int   num_solutions; /* number of solutions output */
} FZSolution;

/* Build + solve the LP from the model.  Unhandled constraints -> UNKNOWN. */
void fz_solve(const FZModel *m, FZSolution *sol);
/* 1 if the bridge already said why it declined; the CLI adds a generic reason
   otherwise, so UNKNOWN never arrives unexplained. */
int fz_diagnosed(void);
/* 1 if every declared variable satisfies its own domain (see fz_solution_
   domains_ok): the driver refuses to print a verdict otherwise. */
int fz_solution_domains_ok(const FZModel*m,const FZSolution*sol);
int fz_domains_ok_assign(const FZModel*m,const double*x,int nvars);
/* 1 if an enumerated (-a) solution was rejected because it violated a declared
   domain: the driver turns the run into UNKNOWN instead of a complete set. */
int fz_saw_bad_solution(void);
void fz_solution_free(FZSolution *sol);

void fz_model_free(FZModel *m);

/* output a solution in FlatZinc format (declarations + values) */
void fz_print_solution(const FZModel *m, const FZSolution *sol);

#endif
