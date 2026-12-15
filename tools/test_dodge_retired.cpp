#include <cstdint>
#include <cstdio>

struct gpu_left {
	const void *memory, *surface;
	uint64_t address, size;
	uint32_t fence, flags;
	bool pooled;
};

#define GPU_KEPT_BYTES (256ull << 20)
#include "../kernel/files/iokit/Kernel/DodgeRetiredTarget.inc"

static uint32_t seed = 0xa830;
static uint32_t next()
{
	seed = seed * 1664525u + 1013904223u;
	return seed >> 8;
}

int main()
{
	const uint64_t mb = 1ull << 20;
	static gpu_left queue[256];
	queue[0] = {queue, nullptr, 1ull << 32, 10 * mb, 1, 4, true};
	if (dodgeRetiredCandidate(queue, 1, 10 * mb, 4) != 0) return 1;
	if (dodgeRetiredCandidate(queue, 1, 8 * mb - 1, 4) != 1) return 2;
	if (dodgeRetiredCandidate(queue, 1, 10 * mb + 1, 4) != 1) return 3;
	if (dodgeRetiredCandidate(queue, 1, 10 * mb, 0) != 1) return 4;
	for (uint32_t round = 0; round < 32768; round++) {
		uint32_t n = next() % 257;
		uint64_t need = (512 + next() % 1793) * 16384ull;
		uint32_t flags = next() % 4;
		for (uint32_t i = 0; i < n; i++) {
			uint32_t tag = next();
			queue[i] = {tag & 1 ? queue : nullptr, tag & 2 ? nullptr : queue,
			    tag & 4 ? (1ull << 32) + (i * mb) : 0, tag & 32 ? need : (1 + next() % 4608) * 16384ull,
			    tag & 8 ? next() : 0, next() % 4, !!(tag & 16)};
		}
		/* Exhaustively check the admissible set independently of selection.
		 * Only the caller can determine if the winning fence has retired. */
		uint32_t hit = dodgeRetiredCandidate(queue, n, need, flags);
		bool found = false;
		for (uint32_t i = 0; i < n; i++) {
			const auto &e = queue[i];
			bool valid = e.memory && e.fence && e.address && e.pooled && !e.surface &&
			    e.flags == flags && e.size == need;
			if (i == hit && !valid) return 5;
			if (!valid) continue;
			found = true;
			if (hit >= n || e.size < queue[hit].size) return 6;
		}
		if (!found && hit != n) return 7;
	}
	std::puts("A830 retired targets: 32768 mixed lists passed");
	return 0;
}
