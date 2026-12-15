/* Active backing storage, not lifetime allocations or per-view estimates.
 * Like the dada Metal bridge's Memory::held(), exclude unused spares and
 * external imports. Account at the Freedreno allocation boundary: a heap
 * block has one real BO, irrespective of the number of slices using it.
 * Only the allocator and final unref touch a BO's charged flag. */
#ifndef DODGE_MEMORY_H
#define DODGE_MEMORY_H

#include <stdbool.h>
#include <stdint.h>

struct dodge_memory {
   uint64_t active;
};

static inline uint64_t
dodge_memory_read(const struct dodge_memory *memory)
{
   return __atomic_load_n(&memory->active, __ATOMIC_RELAXED);
}

static inline void
dodge_memory_acquire(struct dodge_memory *memory, bool *charged, uint64_t bytes)
{
   if (*charged || !bytes) return;
   *charged = true;
   __atomic_fetch_add(&memory->active, bytes, __ATOMIC_RELAXED);
}

static inline void
dodge_memory_release(struct dodge_memory *memory, bool *charged, uint64_t bytes)
{
   if (!*charged) return;
   *charged = false;
   __atomic_fetch_sub(&memory->active, bytes, __ATOMIC_RELAXED);
}
#endif
