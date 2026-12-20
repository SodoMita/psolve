/* FlatZinc re-entrancy regression.
 *
 * fz_solve() exposes diagnostics through fz_diagnosed() and
 * fz_saw_bad_solution().  They are per-call state, not model state, so two
 * independent models may be solved concurrently.  A file-scope counter makes
 * this contract racy: after all workers finish, the final diagnostic value is
 * shared by every worker and at least one SAT/UNKNOWN pair observes the wrong
 * answer.  The implementation keeps the small scratch state thread-local.
 */
#include "fzn.h"
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>

#define THREADS 8

typedef struct {
    const char *path;
    int expect_status;
    int expect_diag;
    pthread_barrier_t *start;
    pthread_barrier_t *done;
    int failed;
} Worker;

static void *worker(void *arg)
{
    Worker *w = (Worker *)arg;
    FZModel model;
    FZSolution sol;
    memset(&model, 0, sizeof(model));
    memset(&sol, 0, sizeof(sol));
    if (fz_read(w->path, &model) != 0) {
        w->failed = 1;
        return NULL;
    }

    pthread_barrier_wait(w->start);
    fz_solve(&model, &sol);
    /* Force all threads to finish their solve before reading the diagnostic.
       With process-global state this makes the SAT and UNKNOWN expectations
       necessarily disagree with at least one final counter value. */
    pthread_barrier_wait(w->done);
    if (sol.status != w->expect_status || fz_diagnosed() != w->expect_diag)
        w->failed = 1;

    fz_solution_free(&sol);
    fz_model_free(&model);
    return NULL;
}

int main(void)
{
    char sat_path[128], unknown_path[128];
    snprintf(sat_path, sizeof sat_path, "/tmp/psolve_fzn_mt_%ld_sat.fzn", (long)getpid());
    snprintf(unknown_path, sizeof unknown_path, "/tmp/psolve_fzn_mt_%ld_unknown.fzn", (long)getpid());
    FILE *f = fopen(sat_path, "w");
    if (!f) return 1;
    fputs("var 0..1: x :: output_var;\nsolve satisfy;\n", f);
    fclose(f);
    f = fopen(unknown_path, "w");
    if (!f) { unlink(sat_path); return 1; }
    fputs("var -1.0..1.0: x :: output_var;\n"
          "var -1.0..1.0: y;\n"
          "constraint float_sin(x, y);\n"
          "solve satisfy;\n", f);
    fclose(f);

    /* The UNKNOWN lane normally explains itself on stderr.  Keep this focused
       test quiet while preserving the diagnostic counter being exercised. */
    int saved_err = dup(STDERR_FILENO);
    int nullfd = open("/dev/null", O_WRONLY);
    if (saved_err >= 0 && nullfd >= 0) dup2(nullfd, STDERR_FILENO);
    if (nullfd >= 0) close(nullfd);

    pthread_barrier_t start, done;
    pthread_barrier_init(&start, NULL, THREADS);
    pthread_barrier_init(&done, NULL, THREADS);
    pthread_t threads[THREADS];
    Worker workers[THREADS];
    for (int i = 0; i < THREADS; i++) {
        int unknown = (i & 1) != 0;
        workers[i] = (Worker){
            unknown ? unknown_path : sat_path,
            unknown ? 2 : 0,
            unknown ? 1 : 0,
            &start, &done, 0
        };
        if (pthread_create(&threads[i], NULL, worker, &workers[i]) != 0)
            workers[i].failed = 1;
    }
    for (int i = 0; i < THREADS; i++) pthread_join(threads[i], NULL);
    pthread_barrier_destroy(&start);
    pthread_barrier_destroy(&done);

    if (saved_err >= 0) {
        dup2(saved_err, STDERR_FILENO);
        close(saved_err);
    }
    unlink(sat_path);
    unlink(unknown_path);

    int failures = 0;
    for (int i = 0; i < THREADS; i++) failures += workers[i].failed;
    if (failures) {
        fprintf(stderr, "fzn_mt_test: %d/%d workers observed cross-thread state\n",
                failures, THREADS);
        return 1;
    }
    printf("fzn_mt_test: %d concurrent SAT/UNKNOWN solves kept status and diagnostics isolated\n",
           THREADS);
    return 0;
}
