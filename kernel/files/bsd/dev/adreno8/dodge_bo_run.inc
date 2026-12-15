/* Under the same GPU lock as adreno8_bo_map. The caller supplies only
 * whole 4 KiB pages from ONE physical segment of a private allocation.
 * A segment may cross a 2 MiB leaf; adjacent leaf tables need not be
 * contiguous. Do not publish here: the caller commits the entire BO once. */
bool
adreno8_bo_map_run(uint64_t address, uint64_t phys, uint64_t size, bool read_only)
{
	if (bo_state != BO_ENABLED) return false;
	if (!bo_range(address, size) || !phys || (phys & SMMU_GRANULE_MASK))
		return bo_fail("physical page run");
	uint32_t prot = ADRENO8_MEM_READ | ADRENO8_MEM_EXEC | (read_only ? 0 : ADRENO8_MEM_WRITE);
	uint64_t attributes = adreno8_bo_attributes(prot) | ADRENO8_PTE_EXTERNAL;
	while (size) {
		uint64_t *entry = adreno8_space_entry(&adreno8_gpu_space, address);
		if (!entry) return bo_fail("physical page");
		unsigned left = 512u - (unsigned)((address >> 12) & 511u);
		unsigned count = size / SMMU_GRANULE < left ? (unsigned)(size / SMMU_GRANULE) : left;
		unsigned n = 0;
		while (n < count && phys < SMMU_PHYS_LIMIT && entry[n] == ADRENO8_PTE_EXTERNAL) {
			entry[n++] = phys | attributes;
			phys += SMMU_GRANULE;
		}
		/* Same partial progress on an invalid entry as the scalar path.
		 * The mapped prefix remains owned on failure. */
		if (n) {
			if (address < bo_mapped_low) bo_mapped_low = address;
			address += n * SMMU_GRANULE;
			size -= n * SMMU_GRANULE;
			if (address > bo_mapped_high) bo_mapped_high = address;
		}
		if (n != count) return bo_fail("physical page");
	}
	return true;
}
