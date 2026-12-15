/* PJZ110 IFE: translated S1, one private RAW10 buffer. Never install
 * an identity domain. The disabled bank stays reserved to camera for
 * the rest of this RAM boot, including any other subsystem's teardown. */
#include "dodge_camera_frame.h"
static uint64_t dc_pt[4][512] __attribute__((aligned(4096)));
struct dc_dma {
	uint32_t step, slot, saved_route, fsr;
	bool context, route, published, translated;
};

/* R166: the shared driver's first invalid SMR need not be an empty
 * slot. Match the PJZ110 Wi-Fi and LPASS criteria: skip residual IDs,
 * but account for references from all 132 routes, even invalid ones.
 * A slot with an active masked match is a conflict, never a candidate. */
static bool
dc_ife_scan(uint32_t *slot, bool used[83])
{
	unsigned residual = 0, invalid = 0;
	*slot = 132;
	for (unsigned i = 0; i < 132; ++i) {
		uint32_t id = reg_rd(cam_smmu_base, CAM_SMMU_SMR(i));
		uint32_t route = reg_rd(cam_smmu_base, CAM_SMMU_S2CR(i));
		if (id == UINT32_MAX || route == UINT32_MAX) {
			printf("dodge: IFE slot %u inaccessible\n", i);
			return false;
		}
		if (!(route & CAM_SMMU_S2CR_TYPE)) {
			unsigned bank = route & 255;
			if (bank < 83) used[bank] = true;
			else if (id & CAM_SMMU_SMR_VALID) {
				printf("dodge: IFE slot %u invalid active bank %u\n", i, bank);
				return false;
			}
			else ++invalid;
		}
		if (id & CAM_SMMU_SMR_VALID) {
			if (!((id ^ CAM_SMMU_SID_IFE) & 0x7fffu & ~(id >> 16))) {
				printf("dodge: IFE slot %u already matches\n", i);
				return false;
			}
		} else if (id) {
			++residual;
		} else if (*slot == 132) {
			*slot = i;
		}
	}
	printf("dodge: IFE slots v2 empty %u residual %u unused indices %u\n", *slot, residual, invalid);
	return true;
}

static bool
dc_dma_storage(uint64_t *root)
{
	if (DC_RAW_EXTENT > CAMERA_SLOT_SIZE || !cam_region_alloc() || !cam_region_vbase) return false;
	uint64_t pa = kvtophys(cam_region_vbase), tables[4];
	for (unsigned i = 0; i < 4; ++i) tables[i] = kvtophys((vm_offset_t)dc_pt[i]);
	for (unsigned i = 0; i < DC_RAW_EXTENT; i += 4096)
		if (kvtophys(cam_region_vbase + i) != pa + i) return false;
	if (!dc_raw_pages(dc_pt, tables, pa)) return false;
	memset((void *)cam_region_vbase, 0xa5, DC_RAW_EXTENT);
	FlushPoC_DcacheRegion(cam_region_vbase, DC_RAW_EXTENT);
	FlushPoC_DcacheRegion((vm_offset_t)dc_pt, sizeof(dc_pt));
	*root = tables[0];
	return true;
}

static bool
dc_dma_up_locked(struct dc_dma *m, uint64_t root)
{
	vm_offset_t base = cam_smmu_base;
	m->step = 2;
	uint32_t id0 = reg_rd(base, CAM_SMMU_IDR0), id1 = reg_rd(base, CAM_SMMU_IDR1);
	uint32_t id2 = reg_rd(base, CAM_SMMU_IDR2), ctl = reg_rd(base, CAM_SMMU_CR0);
	printf("dodge: IFE ID v2 %#x %#x %#x %#x prior %u %u %u\n", id0, id1, id2, ctl,
	    (unsigned)cam_smmu_bank, (unsigned)cam_smmu_slot, (unsigned)cam_smmu_sync_failed);
	if (cam_smmu_bank != 0xffu || cam_smmu_slot != 0xffu || cam_smmu_sync_failed ||
	    id0 != 0x4c017e84 || id1 != 0x60000053 || id2 != 0x5111 || (ctl & 9u)) return false;
	cam_smmu_page_size = 4096;
	cam_smmu_stream_count = 132;
	bool referenced[83] = {false};
	m->step = 21;
	if (!dc_ife_scan(&m->slot, referenced) || m->slot >= 132 ||
	    reg_rd(base, CAM_SMMU_SMR(m->slot))) return false;
	m->step = 22;
	m->saved_route = reg_rd(base, CAM_SMMU_S2CR(m->slot));
	if (m->saved_route == UINT32_MAX) return false;
	unsigned bank = 6;
	while (bank < 82 && (referenced[bank] || !cam_smmu_bank_free(bank))) ++bank;
	printf("dodge: IFE candidate slot %u route %#x bank %u\n", m->slot, m->saved_route, bank);
	if (bank == 82) return false;
	m->step = 3;
	cam_smmu_bank = (uint8_t)bank;
	uint32_t cb = cam_smmu_cb_offset = (128 + bank) * 4096;
	reg_wr(base, 4096 + CAM_SMMU_GR1_CBA2R(bank), 1);
	if ((reg_rd(base, 4096 + CAM_SMMU_GR1_CBA2R(bank)) & 0xffffu) != 1) return false;
	reg_wr(base, 4096 + CAM_SMMU_GR1_CBAR(bank), CAM_SMMU_CBAR_S1);
	uint32_t attr = reg_rd(base, 4096 + CAM_SMMU_GR1_CBAR(bank)) & ~0xffu;
	printf("dodge: IFE domain v1 bank %u slot %u attr %#x\n", bank, m->slot, attr);
	if ((attr != CAM_SMMU_CBAR_S1 && attr != 0x1f000u) ||
	    (reg_rd(base, 4096 + CAM_SMMU_GR1_CBA2R(bank)) & 0xffffu) != 1) return false;
	/* Do not touch the context page until the bank has a valid VMID. */
	m->step = 4;
	printf("dodge: IFE initial ctl %#x fsr %#x\n", reg_rd(base, cb + CAM_SMMU_SCTLR),
	    reg_rd(base, cb + CAM_SMMU_FSR));
	if ((reg_rd(base, cb + CAM_SMMU_SCTLR) & 1u) ||
	    (reg_rd(base, cb + CAM_SMMU_FSR) & CAM_SMMU_FSR_FAULT)) return false;
	m->context = true;
	reg_wr(base, cb + CAM_SMMU_SCTLR, 0);
	if (reg_rd(base, cb + CAM_SMMU_SCTLR) & 1u) return false;
	reg_wr(base, cb + CAM_SMMU_TCR2, 0x38011);
	reg_wr(base, cb + CAM_SMMU_TCR, 0x803519);
	reg_wr(base, cb + CAM_SMMU_MAIR0, 0xf404ff44);
	reg_wr(base, cb + CAM_SMMU_MAIR1, 0);
	uint64_t ttbr = root | ((uint64_t)bank << 48);
	reg_wr64(base, cb + CAM_SMMU_TTBR0, ttbr);
	reg_wr64(base, cb + CAM_SMMU_TTBR1, 0);
	reg_wr(base, cb + CAM_SMMU_ACTLR, 1);
	m->step = 5;
	printf("dodge: IFE paging tcr %#x/%#x mair %#x actlr %#x\n", reg_rd(base, cb + CAM_SMMU_TCR),
	    reg_rd(base, cb + CAM_SMMU_TCR2), reg_rd(base, cb + CAM_SMMU_MAIR0), reg_rd(base, cb + CAM_SMMU_ACTLR));
	if (reg_rd(base, cb + CAM_SMMU_TTBR0) != (uint32_t)ttbr ||
	    reg_rd(base, cb + CAM_SMMU_TTBR0 + 4) != (uint32_t)(ttbr >> 32) ||
	    reg_rd(base, cb + CAM_SMMU_TTBR1) || reg_rd(base, cb + CAM_SMMU_TTBR1 + 4) ||
	    (reg_rd(base, cb + CAM_SMMU_TCR2) & 0x17u) != 0x11 || reg_rd(base, cb + CAM_SMMU_TCR) != 0x803519 ||
	    reg_rd(base, cb + CAM_SMMU_MAIR0) != 0xf404ff44 || reg_rd(base, cb + CAM_SMMU_MAIR1) ||
	    reg_rd(base, cb + CAM_SMMU_ACTLR) != 1 || !cam_smmu_invalidate()) return false;
	reg_wr(base, cb + CAM_SMMU_SCTLR, 0x1127);
	m->step = 6;
	if (!(reg_rd(base, cb + CAM_SMMU_SCTLR) & 1u) || !cam_smmu_invalidate() ||
	    (reg_rd(base, cb + CAM_SMMU_FSR) & CAM_SMMU_FSR_FAULT) ||
	    reg_rd(base, CAM_SMMU_SMR(m->slot)) || reg_rd(base, CAM_SMMU_S2CR(m->slot)) != m->saved_route)
		return false;
	m->route = true;
	reg_wr(base, CAM_SMMU_S2CR(m->slot), CAM_SMMU_FAULT | CAM_SMMU_NSH);
	printf("dodge: IFE parked %#x\n", reg_rd(base, CAM_SMMU_S2CR(m->slot)));
	if ((reg_rd(base, CAM_SMMU_S2CR(m->slot)) & CAM_SMMU_S2CR_TYPE) != CAM_SMMU_FAULT) return false;
	m->step = 7;
	reg_wr(base, CAM_SMMU_SMR(m->slot), CAM_SMMU_SMR_VALID | CAM_SMMU_SID_IFE);
	if (reg_rd(base, CAM_SMMU_SMR(m->slot)) != (CAM_SMMU_SMR_VALID | CAM_SMMU_SID_IFE)) return false;
	m->published = true;
	cam_smmu_slot = (uint8_t)m->slot;
	if (!cam_smmu_sync(0)) return false;
	m->step = 8;
	reg_wr(base, CAM_SMMU_S2CR(m->slot), bank);
	if ((reg_rd(base, CAM_SMMU_S2CR(m->slot)) & 0x300ffu) != bank || !cam_smmu_sync(0)) return false;
	m->translated = true;
	m->step = 9;
	return !(reg_rd(base, cb + CAM_SMMU_FSR) & CAM_SMMU_FSR_FAULT);
}

static bool
dc_dma_down_locked(struct dc_dma *m)
{
	vm_offset_t base = cam_smmu_base;
	uint32_t cb = cam_smmu_cb_offset;
	if (cam_smmu_sync_failed) return false;
	if (m->route) {
		uint32_t smr = reg_rd(base, CAM_SMMU_SMR(m->slot));
		if (smr != (m->published ? CAM_SMMU_SMR_VALID | CAM_SMMU_SID_IFE : 0)) return false;
		if (m->published) {
			reg_wr(base, CAM_SMMU_S2CR(m->slot), CAM_SMMU_FAULT | CAM_SMMU_NSH);
			if ((reg_rd(base, CAM_SMMU_S2CR(m->slot)) & CAM_SMMU_S2CR_TYPE) != CAM_SMMU_FAULT ||
			    !cam_smmu_sync(0)) return false;
			m->translated = false;
			reg_wr(base, CAM_SMMU_SMR(m->slot), 0);
			if (reg_rd(base, CAM_SMMU_SMR(m->slot)) || !cam_smmu_sync(0)) return false;
			m->published = false;
			cam_smmu_slot = 0xffu;
		}
		reg_wr(base, CAM_SMMU_S2CR(m->slot), m->saved_route);
		if (reg_rd(base, CAM_SMMU_S2CR(m->slot)) != m->saved_route) return false;
		m->route = false;
	}
	if (m->context) {
		uint32_t unused;
		bool referenced[83] = {false};
		if (cam_smmu_bank >= 82 || !dc_ife_scan(&unused, referenced) || referenced[cam_smmu_bank]) return false;
		m->fsr = reg_rd(base, cb + CAM_SMMU_FSR);
		reg_wr(base, cb + CAM_SMMU_SCTLR, 0);
		if ((reg_rd(base, cb + CAM_SMMU_SCTLR) & 1u) || !cam_smmu_invalidate()) return false;
		m->context = false;
	}
	return true;
}

static bool
dc_dma_up(struct dc_dma *m)
{
	uint64_t root;
	m->step = 1;
	if (!cam_native_idle() || !dc_dma_storage(&root)) return false;
	if (!cam_smmu_base) cam_smmu_base = ml_io_map(APPS_SMMU_PHYS, APPS_SMMU_SIZE);
	if (!cam_smmu_base) return false;
	annibale_apps_smmu_lock();
	bool ok = dc_dma_up_locked(m, root);
	annibale_apps_smmu_unlock();
	printf("dodge: IFE translation v1 %u %u %u %u\n", m->step, (unsigned)ok,
	    (unsigned)DC_RAW_PAGES, (unsigned)m->translated);
	return ok;
}

static bool
dc_dma_down(struct dc_dma *m)
{
	if (!m->step) return true;
	annibale_apps_smmu_lock();
	bool ok = dc_dma_down_locked(m);
	annibale_apps_smmu_unlock();
	printf("dodge: IFE detach v1 %u %u %u %u %#x %u\n", (unsigned)m->translated,
	    (unsigned)m->published, (unsigned)m->route, (unsigned)m->context, m->fsr, (unsigned)ok);
	return ok;
}
