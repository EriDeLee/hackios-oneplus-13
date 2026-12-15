/* The reference counts consecutive free pages from left to right.
 * Include guard pages, absent leaves and partial end leaves. */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

#define SMMU_GRANULE 4096u
#define LEAVES 48
struct adreno8_space_table { uint64_t *table; };
struct adreno8_gpu_space {
	uint32_t first;
	struct adreno8_space_table leaves[LEAVES];
};
static uint64_t pages[LEAVES * 512];
static struct adreno8_gpu_space space;
static unsigned invalid;

static struct adreno8_space_table *
adreno8_space_table(struct adreno8_gpu_space *s, unsigned level, uint32_t index)
{
	if (s != &space || level != 2 || index - s->first >= LEAVES) {
		invalid++;
		return NULL;
	}
	struct adreno8_space_table *leaf = &s->leaves[index - s->first];
	return leaf->table ? leaf : NULL;
}

#include "../kernel/files/bsd/dev/adreno8/dodge_bo_span.inc"

static bool
check(unsigned start, unsigned end, unsigned span)
{
	uint64_t base = (uint64_t)space.first << 21;
	unsigned free = 0;
	uint64_t want = UINT64_MAX, found = UINT64_MAX;
	for (unsigned p = start; p < end; p++) {
		if (space.leaves[p / 512].table && pages[p]) free = 0;
		else if (++free == span) {
			want = base + (p + 1 - span) * SMMU_GRANULE;
			break;
		}
	}
	bool ok = dodge_bo_span(&space, base + start * SMMU_GRANULE, base + end * SMMU_GRANULE,
	    (uint64_t)span * SMMU_GRANULE, &found);
	return !invalid && ok == (want != UINT64_MAX) && want == found;
}

static uint32_t
next(void)
{
	static uint32_t x = 830;
	x ^= x << 13;
	x ^= x >> 17;
	x ^= x << 5;
	return x;
}

int main(void)
{
	space.first = 2048;
	for (unsigned i = 0; i < LEAVES; i++)
		space.leaves[i].table = pages + i * 512;
	for (unsigned mask = 0; mask < 65536; mask++) {
		for (unsigned i = 0; i < 16; i++)
			pages[504 + i] = mask & (1u << i) ? 1ull << 55 : 0;
		for (unsigned width = 1; width <= 16; width++)
			if (!check(504, 520, width)) return 1;
	}
	/* A 36 MiB request would fit exactly but its guard would overlap. */
	pages[18 * 512 + 520] = 3;
	if (!check(520, 18 * 512 + 521, 18 * 512 + 1) ||
	    !check(520, 36 * 512 + 522, 18 * 512 + 1)) return 2;
	space.first = 8192 - LEAVES;
	for (unsigned n = 0; n < 32768; n++) {
		unsigned i = next() % LEAVES;
		space.leaves[i].table = next() % 4 ? pages + i * 512 : NULL;
		unsigned j = next() % (LEAVES * 512);
		pages[j] = next() & 1 ? 0 : (uint64_t)next() << 12 | 3;
		unsigned begin = next() % (LEAVES * 512 - 512);
		unsigned end = n % 2 ? LEAVES * 512 : begin + 512 + next() % (LEAVES * 512 - 511 - begin);
		unsigned span = 512 + next() % (end - begin - 511);
		if (!check(begin, end, span)) return 3;
	}
	puts("A830 BO search: all 16-page patterns and 32768 sparse multi-leaf ranges passed");
	return 0;
}
