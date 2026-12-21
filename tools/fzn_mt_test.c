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
    pthread_mutex_t mu;
    pthread_cond_t cv;
    int ready;
    int done;
    int total;
    int go;
    int abort;
} Sync;

typedef struct {
    const char *path;
    int expect_status;
    int expect_diag;
    Sync *sync;
    int failed;
} Worker;

static int sync_ready(Sync *s)
{
    pthread_mutex_lock(&s->mu);
    s->ready++;
    pthread_cond_broadcast(&s->cv);
    while (!s->go && !s->abort)
        pthread_cond_wait(&s->cv, &s->mu);
    int aborted = s->abort;
    pthread_mutex_unlock(&s->mu);
    return aborted;
}

static void sync_done(Sync *s)
{
    pthread_mutex_lock(&s->mu);
    s->done++;
    pthread_cond_broadcast(&s->cv);
    while (!s->abort && s->done < s->total)
        pthread_cond_wait(&s->cv, &s->mu);
    pthread_mutex_unlock(&s->mu);
}

static void *worker(void *arg)
{
    Worker *w = (Worker *)arg;
    FZModel model;
    FZSolution sol;
    memset(&model, 0, sizeof(model));
    memset(&sol, 0, sizeof(sol));
    int read_ok = fz_read(w->path, &model) == 0;

    /* Use condition variables rather than a fixed-size barrier: if a thread
       cannot be created, or a model cannot be read, the remaining workers must
       still be released and joined instead of deadlocking forever at a barrier. */
    int aborted = sync_ready(w->sync);
    if (aborted || !read_ok) {
        w->failed = 1;
        sync_done(w->sync);
        fz_model_free(&model);
        return NULL;
    }

    fz_solve(&model, &sol);
    /* Force all threads to finish their solve before reading the diagnostic.
       With process-global state this makes the SAT and UNKNOWN expectations
       necessarily disagree with at least one final counter value. */
    sync_done(w->sync);
    pthread_mutex_lock(&w->sync->mu);
    int aborted_after = w->sync->abort;
    pthread_mutex_unlock(&w->sync->mu);
    if (aborted_after || sol.status != w->expect_status || fz_diagnosed() != w->expect_diag)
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

    Sync sync;
    memset(&sync, 0, sizeof sync);
    if (pthread_mutex_init(&sync.mu, NULL) != 0) {
        if (saved_err >= 0) { dup2(saved_err, STDERR_FILENO); close(saved_err); }
        unlink(sat_path); unlink(unknown_path);
        return 1;
    }
    if (pthread_cond_init(&sync.cv, NULL) != 0) {
        pthread_mutex_destroy(&sync.mu);
        if (saved_err >= 0) { dup2(saved_err, STDERR_FILENO); close(saved_err); }
        unlink(sat_path); unlink(unknown_path);
        return 1;
    }

    pthread_t threads[THREADS];
    unsigned char started[THREADS];
    memset(started, 0, sizeof started);
    Worker workers[THREADS];
    int create_failed = 0;
    int created = 0;
    for (int i = 0; i < THREADS; i++) {
        int unknown = (i & 1) != 0;
        workers[i] = (Worker){
            unknown ? unknown_path : sat_path,
            unknown ? 2 : 0,
            unknown ? 1 : 0,
            &sync, 0
        };
        if (pthread_create(&threads[i], NULL, worker, &workers[i]) != 0) {
            workers[i].failed = 1;
            create_failed = 1;
        } else {
            started[i] = 1;
            created++;
        }
    }

    pthread_mutex_lock(&sync.mu);
    sync.total = created;
    if (create_failed) {
        /* Workers already running, and workers that start just after this
           point, must have a release path when the requested participant
           count could not be reached. */
        sync.abort = 1;
        sync.go = 1;
        pthread_cond_broadcast(&sync.cv);
    } else {
        while (sync.ready < created)
            pthread_cond_wait(&sync.cv, &sync.mu);
        sync.go = 1;
        pthread_cond_broadcast(&sync.cv);
        while (sync.done < created)
            pthread_cond_wait(&sync.cv, &sync.mu);
    }
    pthread_mutex_unlock(&sync.mu);

    for (int i = 0; i < THREADS; i++)
        if (started[i]) pthread_join(threads[i], NULL);
    pthread_cond_destroy(&sync.cv);
    pthread_mutex_destroy(&sync.mu);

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
