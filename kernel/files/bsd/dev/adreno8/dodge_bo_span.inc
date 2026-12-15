/* External BOs only, under the GPU lock. The K90 placement cursor wraps
 * after 512 MiB, even if the live set is several times larger. Probe each
 * candidate from the far end, including the required guard. A nonzero PTE
 * at p rules out every start from candidate through p, inclusive.
 *
 * At each iteration [candidate, checked) is already known to be empty.
 * Only scan the new suffix. No allocation metadata outlives this call. */
static bool
dodge_bo_span(struct adreno8_gpu_space *space, uint64_t start, uint64_t end,
    uint64_t span, uint64_t *address)
{
	uint64_t candidate = start, checked = start;
	while (span <= end - candidate) {
		uint64_t stop = candidate + span;
		uint64_t cursor = stop, next = 0;
		while (cursor > checked && !next) {
			uint64_t top = cursor - SMMU_GRANULE;
			uint64_t base = top & ~((1ull << 21) - 1);
			uint64_t limit = base > checked ? base : checked;
			const struct adreno8_space_table *leaf =
			    adreno8_space_table(space, 2, (uint32_t)(top >> 21));
			if (leaf) {
				const uint64_t *pte = (const uint64_t *)leaf->table;
				unsigned first = (unsigned)((limit - base) >> 12);
				unsigned i = (unsigned)((cursor - base) >> 12);
				while (i > first) {
					if (pte[--i]) {
						next = base + (i + 1ull) * SMMU_GRANULE;
						break;
					}
				}
			}
			cursor = limit;
		}
		if (!next) {
			*address = candidate;
			return true;
		}
		candidate = next;
		checked = stop;
	}
	return false;
}
