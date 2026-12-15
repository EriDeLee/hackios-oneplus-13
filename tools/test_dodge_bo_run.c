/* Host PTE model: deliberately separate adjacent leaves, require that
 * the first unavailable page stops a run and the guard is never touched. */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

#define SMMU_GRANULE 4096u
#define SMMU_GRANULE_MASK 4095u
#define SMMU_PHYS_LIMIT (1ull << 36)
#define ADRENO8_PTE_EXTERNAL (1ull << 55)
#define ADRENO8_MEM_READ 1u
#define ADRENO8_MEM_WRITE 2u
#define ADRENO8_MEM_EXEC 4u
#define BASE (1ull << 32)
#define GUARD 0x80000120000083ull

enum { BO_FAILED, BO_ENABLED };
static unsigned bo_state, adreno8_gpu_space, missing;
static uint64_t tables[4][513], bo_mapped_low, bo_mapped_high;

static bool
bo_range(uint64_t address, uint64_t size)
{
	return size && !((address | size) & 4095) && address >= BASE &&
	    address < (1ull << 34) && size <= (1ull << 34) - address;
}

static bool
bo_fail(const char *reason)
{
	(void)reason;
	bo_state = BO_FAILED;
	return false;
}

static uint64_t
adreno8_bo_attributes(uint32_t prot)
{
	return 3 | ((uint64_t)prot << 3);
}

static uint64_t *
slot(unsigned page)
{
	return &tables[3 - page / 512][page % 512];
}

static uint64_t *
adreno8_space_entry(unsigned *space, uint64_t address)
{
	unsigned page = (unsigned)((address - BASE) / SMMU_GRANULE);
	if (space != &adreno8_gpu_space || page >= 2048 || page / 512 == missing) return NULL;
	return slot(page);
}

#include "../kernel/files/bsd/dev/adreno8/dodge_bo_run.inc"

int main(void)
{
	for (unsigned test = 0; test < 65536; test++) {
		unsigned start = 1 + test % 511, n = 1 + ((test * 7919u) % 1535);
		uint64_t va = BASE + start * 4096, size = n * 4096;
		uint64_t pa = BASE * 2, before = va - 4096, after = va + size;
		bool ro = test & 1;
		unsigned written = n;
		missing = 4;
		bo_state = BO_ENABLED;
		bo_mapped_low = UINT64_MAX;
		bo_mapped_high = 0;
		for (unsigned i = 0; i < 4; i++) tables[i][512] = GUARD;
		for (unsigned i = 0; i < n; i++) *slot(start + i) = ADRENO8_PTE_EXTERNAL;
		*slot(start - 1) = *slot(start + n) = GUARD;
		switch ((test >> 1) % 8) {
		case 1:
			written = test % n;
			*slot(start + written) = GUARD;
			break;
		case 2:
			written = test % n;
			pa = SMMU_PHYS_LIMIT - written * 4096;
			break;
		case 3:
			missing = 1;
			if (n > 512 - start) written = 512 - start;
			break;
		case 4:
			bo_state = BO_FAILED;
			written = 0;
			break;
		case 5:
			bo_mapped_low = before;
			bo_mapped_high = after + 4096;
			break;
		}
		bool ok = adreno8_bo_map_run(va, pa, size, ro);
		if (ok != (written == n) || ok != (bo_state == BO_ENABLED)) return 1;
		if ((test >> 1) % 8 == 5) {
			if (bo_mapped_low != before || bo_mapped_high != after + 4096) return 2;
		} else if (bo_mapped_low != (written ? va : UINT64_MAX) ||
		    bo_mapped_high != (written ? va + written * 4096 : 0)) return 3;
		if (*slot(start - 1) != GUARD || *slot(start + n) != GUARD) return 4;
		for (unsigned i = 0; i < 4; i++) if (tables[i][512] != GUARD) return 5;
		for (unsigned i = 0; i < n; i++) {
			uint64_t want = ADRENO8_PTE_EXTERNAL;
			if (i < written) want |= (pa + i * 4096) | (ro ? 43 : 59);
			else if (i == written && (test >> 1) % 8 == 1) want = GUARD;
			if (*slot(start + i) != want) return 6;
		}
	}
	const uint64_t invalid[][3] = {
		{BASE, 0, 4096}, {BASE, 4097, 4096}, {BASE, 4096, 0}, {BASE + 1, 4096, 4096},
		{BASE, 4096, 4095}, {BASE - 4096, 4096, 4096}, {(1ull << 34) - 4096, 4096, 8192},
	};
	for (unsigned i = 0; i < sizeof(invalid) / sizeof(invalid[0]); i++) {
		bo_state = BO_ENABLED;
		if (adreno8_bo_map_run(invalid[i][0], invalid[i][1], invalid[i][2], false) ||
		    bo_state != BO_FAILED) return 7;
	}
	puts("A830 BO segments: 65536 crossing, ownership, guard and publication ranges passed");
	return 0;
}
