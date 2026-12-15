/* A compositor scratch allocation can be busy when returned and already
 * retired by the time of the next request. It need not pass through the
 * idle cache first. Select one exact-size candidate under gGPULock; a
 * larger match would grow the live footprint when memory is scarce.
 * The caller must check the original global fence before taking it.
 *
 * The descriptor is still owned by fLeft until the new handle exists.
 * No imported surfaces, user pages, other tasks or speculative unmaps.
 */
static inline uint32_t
dodgeRetiredCandidate(const gpu_left *pending, uint32_t count, uint64_t size, uint32_t flags)
{
	if (size < (8ull << 20) || size > GPU_KEPT_BYTES / 4) return count;
	for (uint32_t i = 0; i < count; i++) {
		const gpu_left &p = pending[i];
		if (p.size == size && p.flags == flags && p.pooled && !p.surface &&
		    p.memory && p.address && p.fence) return i;
	}
	return count;
}
