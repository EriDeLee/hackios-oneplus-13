/* Deterministic close interleavings. The synthetic wait below lets the
 * other client close a handle only while the actual table lock is free. */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

struct fd_device { unsigned id; };
static struct fd_device a = {1}, b = {2};
static bool table_lock;
static unsigned mode, depth, destroyed;
struct util_queue_fence { unsigned signals; };
static void simple_mtx_assert_locked(bool *lock) { assert(*lock); }
static void simple_mtx_lock(bool *lock) { assert(!*lock); *lock = true; }
static void simple_mtx_unlock(bool *lock) { assert(*lock); *lock = false; }
static void util_queue_fence_init(struct util_queue_fence *w) { w->signals = 1; }
static void util_queue_fence_reset(struct util_queue_fence *w) { assert(w->signals); w->signals = 0; }
static void util_queue_fence_signal(struct util_queue_fence *w) { assert(!w->signals); w->signals++; }
static void util_queue_fence_destroy(struct util_queue_fence *w) { assert(w->signals == 1); destroyed++; }
static uint64_t os_time_get_nano(void) { return 2000000; }
static bool util_queue_fence_wait_timeout(struct util_queue_fence *, uint64_t);

#include "../userland/dodge_import_wait.inc"

static bool
util_queue_fence_wait_timeout(struct util_queue_fence *f, uint64_t deadline)
{
   assert(!table_lock && !f->signals && deadline == 3000000);
   simple_mtx_lock(&table_lock);
   dodge_import_closed(&b, 7);
   dodge_import_closed(&a, 8);
   assert(!f->signals);
   if (mode == 3 && !depth) {
      depth++;
      dodge_wait_for_close(&a, 7);
      depth--;
      assert(f->signals == 1);
   }
   if (mode) {
      dodge_import_closed(&a, 7);
      dodge_import_closed(&a, 7);
      assert(f->signals == 1);
   }
   simple_mtx_unlock(&table_lock);
   /* Mode 2: the closing signal landed just as the wait timed out. */
   return mode != 0 && mode != 2;
}

int main(void)
{
   simple_mtx_lock(&table_lock);
   for (mode = 0; mode < 4; mode++) {
      dodge_wait_for_close(&a, 7);
      assert(table_lock && !dodge_waiters);
      dodge_import_closed(&a, 7);
   }
   assert(destroyed == 5);
   simple_mtx_unlock(&table_lock);
   puts("A830 imports: close, timeout, handle reuse and concurrent waiters passed");
   return 0;
}
