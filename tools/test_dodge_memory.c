/* Exercise the C counter under overlapping creation, cache release and
 * reactivation on a shared device, with two independent screens. */
#include <pthread.h>
#include <stdio.h>
#include "../userland/dodge_memory.h"

enum { WORKERS = 8, SLOTS = 32, ROUNDS = 4096 };
static struct dodge_memory totals[2];
static unsigned arrived, release_workers;

static void *
worker(void *arg)
{
   uintptr_t id = (uintptr_t)arg;
   struct dodge_memory *counter = &totals[id % 2];
   bool charged[SLOTS] = {0};
   uint64_t sizes[SLOTS];
   for (unsigned i = 0; i < SLOTS; i++) {
      sizes[i] = ((uint64_t)32 + i + id) << 20;
      dodge_memory_acquire(counter, &charged[i], sizes[i]);
   }
   __atomic_fetch_add(&arrived, 1, __ATOMIC_RELEASE);
   while (!__atomic_load_n(&release_workers, __ATOMIC_ACQUIRE)) { }
   for (unsigned n = 0; n < ROUNDS; n++) {
      unsigned slot = (n * 13 + id) % SLOTS;
      dodge_memory_release(counter, &charged[slot], sizes[slot]);
      dodge_memory_acquire(counter, &charged[slot], sizes[slot]);
   }
   for (unsigned i = 0; i < SLOTS; i++)
      dodge_memory_release(counter, &charged[i], sizes[i]);
   return NULL;
}

int
main(void)
{
   bool root = false, imported = false;
   dodge_memory_acquire(&totals[0], &root, 0);
   if (root) return 1;
   dodge_memory_acquire(&totals[0], &root, 37650432);
   dodge_memory_acquire(&totals[0], &root, 37650432);
   dodge_memory_release(&totals[0], &imported, 16777216);
   if (dodge_memory_read(&totals[0]) != 37650432) return 2;
   dodge_memory_release(&totals[0], &root, 37650432);
   dodge_memory_release(&totals[0], &root, 37650432);
   pthread_t t[WORKERS];
   for (uintptr_t i = 0; i < WORKERS; i++)
      if (pthread_create(&t[i], NULL, worker, (void *)i)) return 3;
   while (__atomic_load_n(&arrived, __ATOMIC_ACQUIRE) < WORKERS) { }
   /* Four workers per device. Average slot sizes are 50.5 and 51.5 MiB. */
   if (dodge_memory_read(&totals[0]) != (6464ULL << 20) ||
       dodge_memory_read(&totals[1]) != (6592ULL << 20)) return 4;
   __atomic_store_n(&release_workers, 1, __ATOMIC_RELEASE);
   for (unsigned i = 0; i < WORKERS; i++)
      if (pthread_join(t[i], NULL)) return 5;
   if (dodge_memory_read(&totals[0]) || dodge_memory_read(&totals[1])) return 6;
   puts("A830 active storage: 64-bit, concurrent, per-device, cache and owner checks passed");
   return 0;
}
