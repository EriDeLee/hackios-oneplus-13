/* PJZ110, CPH2653 .402 /soc/spf_core_platform/qcom,msm-audio-ion.
 * LPASS reads eight playback slots. Keep the storage and its translations
 * for this one kernel's lifetime. No overlap with EFI, SMEM or Peach DMA. */
extern uint64_t kvtophys(vm_offset_t);
extern void FlushPoC_DcacheRegion(vm_offset_t, size_t);
static uint8_t dodge_pcm[BUFFER_BYTES] __attribute__((aligned(16384)));
static uint64_t dodge_pcm_pt[3][512] __attribute__((aligned(4096)));
static uint32_t dodge_pcm_cb;

static bool
dodge_pcm_map(void)
{
	const uint32_t iova = 0xc0000000u;
	const uint32_t streams[] = {0x80801001, 0x80201041};
	unsigned slots[2] = {132, 132}, found = 0, bank = 83;
	bool used[83] = {false};
	if (smmu_rd(SMMU_IDR0) != 0x4c017e84 || smmu_rd(SMMU_IDR1) != 0x60000053 ||
	    smmu_rd(0x28) != 0x5111 || (smmu_rd(0) & 9)) return false;
	for (unsigned i = 0; i < 132; i++) {
		uint32_t m = smmu_rd(SMMU_SMR(i)), r = smmu_rd(SMMU_S2CR(i));
		if (m == UINT32_MAX || r == UINT32_MAX) return false;
		if (!(r & 0x30000u) && (r & 255) < 83) used[r & 255] = true;
		if (!m && found < 2) slots[found++] = i;
		if (!(m >> 31)) continue;
		for (unsigned k = 0; k < 2; k++) {
			if (!((m ^ streams[k]) & 0x7fffu & ~((m | streams[k]) >> 16))) {
				say("LPASS stream occupied slot %u match %#x route %#x\n", i, m, r);
				return false;
			}
		}
	}
	for (unsigned i = 6; i < 82; i++) {
		if (!used[i] && !annibale_camera_smmu_bank_retained(i) &&
		    !smmu_rd(SMMU_CBAR(i)) && !smmu_rd(SMMU_CBA2R(i))) {
			bank = i;
			break;
		}
	}
	if (found != 2 || bank >= 82) return false;
	uint32_t cb = (128 + bank) * 4096;
	if ((smmu_rd(cb) & 1) || (smmu_rd(cb + 0x58) & 0xc00001feu)) return false;
	uint64_t pa[3];
	for (unsigned i = 0; i < 3; i++) {
		pa[i] = kvtophys((vm_offset_t)dodge_pcm_pt[i]);
		if (!pa[i] || pa[i] >> 36 || (pa[i] & 4095)) return false;
	}
	/* The APM map uses bit 32 for the stream; either fetch address
	 * can read only these private pages. TTBR1 and all other PTEs stay off. */
	dodge_pcm_pt[0][iova >> 30] = dodge_pcm_pt[0][(iova >> 30) + 4] = pa[1] | 3;
	dodge_pcm_pt[1][0] = pa[2] | 3;
	for (unsigned i = 0; i < BUFFER_BYTES / 4096; i++) {
		uint64_t page = kvtophys((vm_offset_t)&dodge_pcm[i * 4096]);
		if (!page || (page & 4095) || page >> 36) return false;
		dodge_pcm_pt[2][i] = page | (3ull << 53) | 0xfc7u;
	}
	FlushPoC_DcacheRegion((vm_offset_t)dodge_pcm, sizeof(dodge_pcm));
	FlushPoC_DcacheRegion((vm_offset_t)dodge_pcm_pt, sizeof(dodge_pcm_pt));
	smmu_wr(cb, 0);
	smmu_wr(SMMU_CBA2R(bank), 1);
	smmu_wr(SMMU_CBAR(bank), 0x1f300);
	uint32_t attr = smmu_rd(SMMU_CBAR(bank)) & ~255u;
	if ((smmu_rd(SMMU_CBA2R(bank)) & 65535) != 1 || (attr != 0x1f300 && attr != 0x1f000) ||
	    (smmu_rd(cb) & 1)) return false;
	smmu_wr(cb + 0x10, 0x38011);
	smmu_wr(cb + 0x30, 0x803519);
	smmu_wr(cb + 0x38, 0xf404ff44);
	smmu_wr(cb + 0x3c, 0);
	uint64_t root = pa[0] | ((uint64_t)bank << 48);
	*(volatile uint64_t *)(smmu_vbase + cb + 0x20) = root;
	*(volatile uint64_t *)(smmu_vbase + cb + 0x28) = 0;
	__builtin_arm_dsb(0xf);
	if (*(volatile uint64_t *)(smmu_vbase + cb + 0x20) != root ||
	    (smmu_rd(cb + 0x10) & 0x17) != 0x11 || smmu_rd(cb + 0x30) != 0x803519 ||
	    smmu_rd(cb + 0x38) != 0xf404ff44) return false;
	smmu_wr(cb + 0x610, bank);
	smmu_wr(cb + 0x7f0, 0);
	for (unsigned i = 0; smmu_rd(cb + 0x7f4) & 1; i++) {
		if (i == 1000) return false;
		delay_for_interval(2, NSEC_PER_USEC);
	}
	smmu_wr(cb, 0x1127);
	if (!(smmu_rd(cb) & 1) || (smmu_rd(cb + 0x58) & 0xc00001feu)) return false;
	for (unsigned i = 0; i < 2; i++) {
		if (smmu_rd(SMMU_SMR(slots[i]))) return false;
		smmu_wr(SMMU_S2CR(slots[i]), bank);
		if ((smmu_rd(SMMU_S2CR(slots[i])) & 0x300ffu) != bank) return false;
	}
	for (unsigned i = 0; i < 2; i++) {
		smmu_wr(SMMU_SMR(slots[i]), streams[i]);
		if (smmu_rd(SMMU_SMR(slots[i])) != streams[i]) return false;
	}
	smmu_wr(0x70, 0);
	for (unsigned i = 0; smmu_rd(0x74) & 1; i++) {
		if (i == 1000) return false;
		delay_for_interval(2, NSEC_PER_USEC);
	}
	dodge_pcm_cb = cb;
	dsp_address = (1ull << 32) | iova;
	reach_buffer = dodge_pcm;
	say("OnePlus LPASS read-only PCM CB%u streams %u,%u\n", bank, slots[0], slots[1]);
	return true;
}
