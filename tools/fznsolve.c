#include "fzn.h"
#include "err.h"
#include "tlimit.h"
#include <stdio.h>
#include <stdlib.h>
#include "cert.h"
#include <string.h>
#include <signal.h>
#include <unistd.h>
#include <time.h>

static volatile sig_atomic_t g_stop = 0;
static void on_sigint(int s){ (void)s; g_stop = 1; }
static int stop_requested(void){ return (int)g_stop; }

typedef struct { const char*path; long node_limit; int show_stats; int verbose; long time_ms; int all_solutions; int free_search; } Options;
static Options parse_args(int argc, char**argv){
    Options o = { NULL, 200000, 0, 0, 0, 0, 0 };
    for (int a = 1; a < argc; a++) {
        if (strcmp(argv[a], "-s") == 0) o.show_stats = 1;
        else if (strcmp(argv[a], "-v") == 0) o.verbose = 1;
        else if (strcmp(argv[a], "-a") == 0 || strcmp(argv[a], "--all-solutions") == 0) o.all_solutions = 1;
        /* MiniZinc's free-search flag means that solver-provided search
           annotations must not steer the run.  Record it and clear the
           parsed annotation after fz_read(), so the bridge's deterministic
           default heuristic is used and no misleading "ignored" warning is
           emitted. */
        else if (strcmp(argv[a], "-f") == 0 || strcmp(argv[a], "--free-search") == 0)
            o.free_search = 1;
        else if (strcmp(argv[a], "-p") == 0 && a+1 < argc) {
            fprintf(stderr, "fznsolve: -p %s: solving is single-threaded; flag ignored\n", argv[a+1]);
            a++;
        }
        else if (strcmp(argv[a], "-n") == 0 && a+1 < argc) o.node_limit = atol(argv[++a]);
        else if (strcmp(argv[a], "-t") == 0 && a+1 < argc) o.time_ms = atol(argv[++a]);
        else if (argv[a][0] != '-') o.path = argv[a];
    }
    return o;
}

int main(int argc,char**argv)
{
    Options opt = parse_args(argc, argv);
    if (!opt.path) { fprintf(stderr,"usage: %s [options] <problem.fzn>\n",argv[0]);
        fprintf(stderr,"  -a/--all-solutions  enumerate all solutions / improving incumbents\n");
        fprintf(stderr,"  -f/--free-search   ignore solve-item search annotations\n");
        fprintf(stderr,"  -n N   node limit   -t MS   time limit in milliseconds   -s stats   -v verbose\n"); return 1; }

    /* Resolve the path into a volatile-qualified copy before setjmp so the
       compiler cannot hold the pointer in a callee-saved register that
       longjmp clobbers.  Also avoids -Wclobbered. */
    volatile char pathbuf[4096];
    /* safe bounded copy — opt.path lives for the process lifetime in argv */
    size_t plen = strlen(opt.path);
    if (plen >= sizeof(pathbuf)) { fprintf(stderr,"fznsolve: path too long\n"); return 1; }
    memcpy((void*)pathbuf, opt.path, plen+1);

    int rc = 0;
    FZSolution sol; memset(&sol, 0, sizeof(sol));
    FZModel m; memset(&m, 0, sizeof(m));
    double secs = 0.0;

    PSolveErrFrame ef;
    psolve_frame_push(&ef);
    if (setjmp(ef.env) != 0) {
        fprintf(stderr,"fznsolve: %s\n",
                psolve_err_code()==PSOLVE_ERR_OOM?"out of memory":"internal error");
        rc = 2; goto done;    /* the frame is already popped by psolve_fail() */
    }
    signal(SIGINT, on_sigint);
    signal(SIGALRM, on_sigint);            /* ITIMER_REAL fires this for -t limit */
    psolve_stop_set(stop_requested);       /* cooperative abort polled by solver */
    /* Millisecond precision (alarm() rounded up to whole seconds). */
    if (tlimit_arm(opt.time_ms) != 0) { psolve_frame_pop(&ef); rc = 1; goto done; }
    sol.node_limit = opt.node_limit;       /* wire -n into the MIP node limit */
    sol.all_solutions = opt.all_solutions; /* -a / --all-solutions */

    {
        struct timespec t0,t1; clock_gettime(CLOCK_MONOTONIC,&t0);
        if (fz_read((const char*)pathbuf, &m) != 0) {
            /* Never exit 1 without saying so: an empty stdout plus a nonzero
               status is indistinguishable from a crash (and, with -a, from an
               empty model set).  The reader may already have named the exact
               offence (e.g. "unexpected character"); this line says which file
               and that no verdict was produced. */
            fprintf(stderr, "fznsolve: cannot read %s: malformed model or a declaration the reader does not support (no verdict)\n", pathbuf);
            psolve_frame_pop(&ef); rc = 1; goto done;
        }
        if (opt.free_search) fz_disable_search(&m);
        fz_solve(&m, &sol);
        /* roadmap 6.4: verdict-printing exits pass the unified evidence
           entry point.  Two FlatZinc lanes are checked here:
             - optimize claims (status 0, solve_kind != 0): the reported
               objective may never cross the reported bound (directional
               coherence; CP path proves exact equality) AND the incumbent
               was verified engine-side (leaf/point re-checks in
               fzn.c/mip.c);
             - UNSATISFIABLE (status 1): exhaustion stamp - no node or
               time limit may have truncated the search status 1 implies.
           A failed lane downgrades the print to UNKNOWN (status 2): the
           certificate layer never prints a verdict it cannot confirm. */
        if (sol.status == 0 && m.solve_kind != 0) {
            /* Bound coherence, DIRECTIONAL (see psv_cert_check's MIP_POINT
               lane): best_bound is the widest valid relaxation bound (the
               root bound dominates it forever), so a proven optimum does
               NOT close to it - the leftover distance is the model's root
               integrality gap/CP slack.  The sound check is that the bound
               never sits on the wrong side of the claimed objective: an
               upper bound (max) below obj, or a lower bound (min) above
               obj, is the catastrophic direction (objective claimed
               strictly better than proven).  The constant folds only into
               sol.obj, so add it back to the bound for a same-units
               comparison; the CP path stamps exact equality and passes. */
            double cb = sol.best_bound + m.objective.constant;
            double scale = 1.0 + (sol.obj < 0 ? -sol.obj : sol.obj)
                         + (cb < 0 ? -cb : cb);
            double allow = (1e-4 + 1e-6) * scale;
            int bad = (m.solve_kind == 2) ? (cb < sol.obj - allow)
                                          : (cb > sol.obj + allow);
            if (bad) {
                fprintf(stderr, "psv: fzn optimize bound-coherence certificate not confirmed (obj %.15g bound %.15g, sense %s)\n",
                        sol.obj, sol.best_bound, m.solve_kind == 2 ? "max" : "min");
                sol.status = 2;
            }
        }
        if (sol.status == 1) {
            PsvCert cl; memset(&cl, 0, sizeof(cl));
            cl.kind = PSVK_EXHAUSTION;
            cl.nodes = sol.nodes;
            cl.node_limit = sol.node_limit;
            cl.stopped = 0;
            if (psv_cert_check(&cl) != PSV_OK) {
                fprintf(stderr, "psv: fzn UNSAT exhaustion stamp not confirmed\n");
                sol.status = 2;
            }
        }
        clock_gettime(CLOCK_MONOTONIC,&t1);
        secs = (t1.tv_sec-t0.tv_sec)+(t1.tv_nsec-t0.tv_nsec)/1e9;
    }
    psolve_frame_pop(&ef);

    /* Never print a model that violates the model on disk: every declared
       variable must satisfy its own domain, whatever lane answered. */
    int said_domain = 0;
    if (opt.all_solutions && fz_saw_bad_solution()) {
        fprintf(stderr, "fznsolve: an enumerated solution violates a declared domain "
                        "(a variable left unassigned or out of range): no complete enumeration\n");
        sol.status = 2;
        said_domain = 1;
    }
    if (!opt.all_solutions && sol.status == 0 && sol.x && m.nvars > 0 &&
        !fz_solution_domains_ok(&m, &sol)) {
        fprintf(stderr, "fznsolve: the assignment violates a declared domain "
                        "(a variable left unassigned or out of range): no verdict\n");
        sol.status = 2;
        said_domain = 1;
    }
    fz_print_solution(&m, &sol);
    if (m.solve_kind != 0 && (sol.status == 0 || sol.status == 5) && !opt.all_solutions)
        printf("%%%%mzn-stat: objective=%.15g\n", sol.obj);
    if (opt.show_stats) {
        printf("%%%%mzn-stat: intVariables=%d\n", sol.nvars);
        printf("%%%%mzn-stat: nodes=%ld\n", sol.nodes);
        printf("%%%%mzn-stat: farkasCerts=%ld\n", sol.farkas_certs);
        printf("%%%%mzn-stat: exactResolves=%ld\n", sol.fx_solves);
        if (m.solve_kind != 0 && (sol.status == 0 || sol.status == 5))
            printf("%%%%mzn-stat: objectiveBound=%.15g\n", sol.best_bound);
        printf("%%%%mzn-stat: solveTime=%.6f\n", secs);   /* microsecond resolution */
        printf("%%%%mzn-stat-end\n");
    }
    /* Search annotations are advisory, and the CP search applies the two
       choices it has an exact counterpart for (first_fail/input_order,
       indomain_min/indomain_max) for the variables the annotation names.  Report
       the ones that were NOT applied -- a strategy this engine cannot express, a
       seq_search, or an annotation on a model a non-CP lane answered -- instead
       of leaving the reader to assume the hint took effect. */
    if (m.search_ann && !sol.search_honored) {
        char buf[200];
        size_t n = strlen(m.search_ann);
        snprintf(buf, sizeof buf, "%.160s", m.search_ann);
        fprintf(stderr, "fznsolve: search annotation not applied (unsupported strategy, or the answering lane has no decision strategies): %s%s\n",
                buf, n >= 160 ? "..." : "");
    }
    /* status 4 is "a search limit truncated the search", and it prints as
       =====UNKNOWN===== like every other honest decline.  Say WHICH limit: the
       MIP lane's default node cap (200000) is otherwise invisible, so a large
       model would just answer UNKNOWN with no hint that -n (or a bound) lifts
       it.  The time limit goes through the same path. */
    if (sol.status == 4)
        fprintf(stderr, "fznsolve: search truncated after %ld nodes (node limit %ld, time limit %ld ms): no proven verdict\n",
                sol.nodes, opt.node_limit, opt.time_ms);
    /* UNKNOWN is a legitimate answer but never an unexplained one: if no lane,
       no reader and no limit said why, say that much. */
    if ((sol.status == 2 || sol.status == 4) && !fz_diagnosed() && !said_domain && sol.status != 4)
        fprintf(stderr, "fznsolve: no lane could certify a verdict for this model "
                        "(an unsupported form, or values outside the exact range): no verdict\n");
    if (opt.verbose && sol.status != 0)
        fprintf(stderr, "fznsolve: status=%d nodes=%ld\n", sol.status, sol.nodes);
done:
    tlimit_disarm();
    psolve_stop_set(NULL);
    fz_solution_free(&sol);
    fz_model_free(&m);
    return rc;
}
