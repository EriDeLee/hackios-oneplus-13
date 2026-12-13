/*
 * Sun RC0: EP RID 0100 -> stream 1401. Only the loader's 128 MiB of
 * reserved RAM is visible to Peach. The root port does not need a mapping.
 * No programming on a warm, occupied route. No edits to any firmware table.
 * Called under annibale_apps_smmu_lock, before enabling bus mastering.
 */
static uint64_t dodge_radio_pages[66][512] __attribute__((aligned(4096)));
extern void FlushPoC_DcacheRegion(vm_offset_t, size_t);

static bool
dodge_radio_sync(vm_offset_t base, uint32_t offset)
{
	wr(base + offset, 0);
	for (unsigned n = 0; n < 1000; n++) {
		if (!(rd(base + offset + 4) & 1u)) return true;
		delay_for_interval(2, NSEC_PER_USEC);
	}
	return false;
}

static bool
dodge_radio_map(vm_offset_t parf)
{
	uint32_t id0 = rd(smmu + 0x20), id1 = rd(smmu + 0x24), id2 = rd(smmu + 0x28);
	uint32_t banks = id1 & 255u, first = (id1 >> 16) & 255u;
	uint32_t slot = UINT32_MAX, bank = UINT32_MAX;
	bool used[128] = {false};
	printf("dodge: Peach SMMU id %#x/%#x/%#x control %#x\n", id0, id1, id2, rd(smmu));
	if (dma.size < (127ull << 20) || dma.size > (128ull << 20) || dma.pa != 0x18000000ull ||
	    dodge_radio_physical < 0xb90c0000ull || dodge_radio_physical > 0xcc0b0000ull ||
	    dodge_radio_physical + dma.size > 0xd40af000ull || ((dodge_radio_physical | dma.size) & 16383u) ||
	    (id0 & 0x48000000u) != 0x48000000u || smmu_streams != (id0 & 255u) ||
	    !(id2 & (1u << 12)) || banks < 3 || banks > 128 || first >= banks - 1 ||
	    (rd(smmu) & 9u) || (rd(conf + 4) & 7u) != 2 || rd(conf) != 0x110e17cbu) return false;
	for (uint32_t i = 0; i < smmu_streams; i++) {
		uint32_t m = rd(smmu + SMMU_SMR(i)), r = rd(smmu + SMMU_S2CR(i));
		if (m == UINT32_MAX || r == UINT32_MAX) return false;
		if (!(r & 0x30000u) && (r & 255u) < banks) used[r & 255u] = true;
		if (m & SMR_VALID) {
			if (!((m ^ 0x1401u) & 0x7fffu & ~(m >> 16))) {
				printf("dodge: Peach SID already routed slot %u match %#x route %#x\n", i, m, r);
				return false;
			}
		} else if (slot == UINT32_MAX && !m) slot = i;
	}
	for (uint32_t i = first; i < banks - 1; i++) {
		if (!used[i] && !annibale_camera_smmu_bank_retained(i) &&
		    !rd(smmu + SMMU_CBAR(i)) && !rd(smmu + SMMU_CBA2R(i))) {
			bank = i;
			break;
		}
	}
	printf("dodge: Peach candidate stream %u context %u\n", slot, bank);
	if (slot == UINT32_MAX || bank == UINT32_MAX) return false;
	uint64_t root = kvtophys((vm_offset_t)dodge_radio_pages[0]);
	uint64_t leaf = kvtophys((vm_offset_t)dodge_radio_pages[1]);
	if (!root || !leaf || ((root | leaf) & 4095) || ((root | leaf) >> 36)) return false;
	/* Each page of the bounded EFI pool gets its own read/write, NX,
	 * outer-shareable Normal-NC leaf. The clipped tail remains invalid. */
	dodge_radio_pages[0][dma.pa >> 30] = leaf | 3;
	for (uint32_t i = 0; i < 64; i++) {
		uint64_t pa = kvtophys((vm_offset_t)dodge_radio_pages[2 + i]);
		if (!pa || (pa & 4095u) || pa >> 36) return false;
		dodge_radio_pages[1][(dma.pa >> 21) + i] = pa | 3;
		for (uint32_t j = 0; j < 512; j++) {
			uint64_t off = ((uint64_t)i * 512 + j) << 12;
			dodge_radio_pages[2 + i][j] = off >= dma.size ? 0 :
			    (dodge_radio_physical + off) | (3ull << 53) | 0xe43u;
		}
	}
	FlushPoC_DcacheRegion((vm_offset_t)dodge_radio_pages, sizeof(dodge_radio_pages));
	__builtin_arm_dsb(0xf);
	vm_offset_t cb = smmu + ((2u << ((id1 >> 28) & 7u)) + bank) * 4096;
	uint32_t ctl = rd(cb), fsr = rd(cb + 0x58);
	printf("dodge: Peach CB%u initial ctl %#x fsr %#x\n", bank, ctl, fsr);
	/* CB5 reads 0x26f5450c before initialization on the test board.
	 * An unreferenced bank with both GR1 words zero can still have
	 * indeterminate controls. Reject live translation or a real fault. */
	if ((ctl & 1u) || (fsr & 0xc00001feu) || rd(smmu + SMMU_SMR(slot))) return false;
	wr(cb, 0);
	if (rd(cb) & 1u) return false;
	wr(smmu + SMMU_CBA2R(bank), 1);
	uint32_t va64 = rd(smmu + SMMU_CBA2R(bank));
	if ((va64 & 0xffff) != 1) {
		printf("dodge: Peach CB%u A2R %#x\n", bank, va64);
		return false;
	}
	wr(smmu + SMMU_CBAR(bank), 0x1f300);
	uint32_t attr = rd(smmu + SMMU_CBAR(bank));
	printf("dodge: Peach CB%u attributes %#x/%#x ctl %#x\n", bank, attr, va64, rd(cb));
	/* BPSHCFG can read as zero on Sun. Only S1 translation, with the
	 * same memory attribute as the nonsecure display handoff, is valid. */
	if (((attr & ~255u) != 0x1f300 && (attr & ~255u) != 0x1f000) ||
	    (rd(cb) & 1u) || (rd(cb + 0x58) & 0xc00001feu)) return false;
	wr(cb + 0x10, 0x38011);
	wr(cb + 0x30, 0x803519);
	wr(cb + 0x38, 0xf404ff44);
	wr(cb + 0x3c, 0);
	*(volatile uint64_t *)(cb + 0x20) = root | ((uint64_t)bank << 48);
	*(volatile uint64_t *)(cb + 0x28) = (uint64_t)bank << 48;
	__builtin_arm_dsb(0xf);
	printf("dodge: Peach CB%u TCR %#x/%#x MAIR %#x root verified %u\n", bank,
	    rd(cb + 0x30), rd(cb + 0x10), rd(cb + 0x38),
	    (unsigned)(*(volatile uint64_t *)(cb + 0x20) == (root | ((uint64_t)bank << 48))));
	if (*(volatile uint64_t *)(cb + 0x20) != (root | ((uint64_t)bank << 48)) ||
	    (rd(cb + 0x10) & 0x17) != 0x11 || rd(cb + 0x30) != 0x803519 ||
	    rd(cb + 0x38) != 0xf404ff44) return false;
	wr(cb, 0x1127);
	wr(cb + 0x610, bank);
	if (!(rd(cb) & 1) || !dodge_radio_sync(cb, 0x7f0) || rd(smmu + SMMU_SMR(slot)) ||
	    (rd(cb + 0x58) & 0xc00001feu)) return false;
	wr(smmu + SMMU_S2CR(slot), bank);
	if ((rd(smmu + SMMU_S2CR(slot)) & 0x300ffu) != bank) return false;
	wr(smmu + SMMU_SMR(slot), SMR_VALID | 0x1401u);
	printf("dodge: Peach stream %u match %#x route %#x ctl %#x\n", slot,
	    rd(smmu + SMMU_SMR(slot)), rd(smmu + SMMU_S2CR(slot)), rd(cb));
	if (rd(smmu + SMMU_SMR(slot)) != (SMR_VALID | 0x1401u) || !dodge_radio_sync(smmu, 0x70)) return false;
	if (rd(parf + PARF_BDF_TO_SID_CFG) & 1) sid_table(parf);
	if ((rd(parf + PARF_BDF_TO_SID_CFG) & 1) ||
	    (rd(parf + PARF_BDF_TO_SID_TABLE + 4 * CARD_SID_SLOT) & 0xffffff00u) != 0x01000100u)
		return false;
	printf("dodge: Peach v2 RC0 SID 1401 CB%u, 128 MiB loader pool\n", bank);
	return true;
}
