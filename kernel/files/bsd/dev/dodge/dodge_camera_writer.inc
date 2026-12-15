/* One shot, polling only. MIPI RAW10 is packed by CSID, not the VFE
 * writer. One RUP+AUP, no virtual frame, no PDAF, no next address. */
struct dc_writer {
	uint32_t step, buf, consumed, rx, path, overflow, waited;
	bool configured, submitted, completed, drained;
};

/* cam_vfe_lite98x.h: the last two clients are at 1b00/1c00, not
 * adjacent to the common block. Include both in the idle proof. */
static bool
dc_extra_idle(void)
{
	for (unsigned off = 0x1b00; off <= 0x1c00; off += 0x100)
		if ((reg_rd(csid_lite_base, off) & 1u) || reg_rd(csid_lite_base, off + 0x98)) return false;
	return true;
}

static bool
dc_writer_prepare(struct dc_writer *w, const struct dc_dma *m)
{
	w->step = 1;
	if (!m->translated || !m->published || !cam_native_idle() || !dc_extra_idle() ||
	    reg_rd(csid_lite_base, CAM980_RX_CFG0) != DC_CSI_RX0 ||
	    reg_rd(csid_lite_base, CAM980_RX_CFG1) != DC_CSI_RX1 ||
	    reg_rd(csid_lite_base, CAM980_WM_CONSUMED) == DC_RAW_WM ||
	    reg_rd(csid_lite_base, CAM980_WM_FIFO) || reg_rd(csid_lite_base, CAM980_BUF_MASK) ||
	    reg_rd(csid_lite_base, CAM980_PATH_MASK)) return false;
	w->configured = true;
	w->step = 2;
	csid_wr(CAM980_TOP_CLEAR, UINT32_MAX);
	csid_wr(CAM980_BUF_CLEAR, UINT32_MAX);
	csid_wr(CAM980_RX_CLEAR, UINT32_MAX);
	csid_wr(CAM980_PATH_CLEAR, UINT32_MAX);
	csid_wr(CAM980_IRQ_COMMAND, 1);
	csid_wr(0x1218, 0);
	csid_wr(0x1220, UINT32_MAX);
	csid_wr(0x1230, 1);
	csid_wr(CAM980_BUS_OVERFLOW_CLEAR, UINT32_MAX);
	if (!cam_poll(csid_lite_base, CAM980_BUF_STATUS, CAM980_RDI0_DONE, 0, 5000) ||
	    reg_rd(csid_lite_base, CAM980_BUS_OVERFLOW) ||
	    reg_rd(csid_lite_base, CAM980_PATH_STATUS) || reg_rd(csid_lite_base, CAM980_RX_STATUS)) return false;
	w->step = 3;
	csid_wr(CAM980_BUF_MASK, CAM980_RDI0_DONE);
	csid_wr(CAM980_PATH_MASK, CAM980_PATH_FATAL | 0x18);
	csid_wr(CAM980_RX_MASK, CAM980_RX_FATAL);
	csid_wr(CAM980_TOP_MASK, 1u | 0x2000u | 0x100u | 4u);
	csid_wr(CAM980_PATH_CFG0, DC_RAW_PATH);
	csid_wr(CAM980_PATH_CONTROL, 0);
	csid_wr(0x50c, 0);
	csid_wr(CAM980_PATH_CFG1, 1u << 15);
	csid_wr(CAM980_PATH_OVERFLOW, 9);
	csid_wr(0x548, 1);
	csid_wr(0x54c, 0);
	csid_wr(0x558, 0);
	csid_wr(0x55c, 0);
	csid_wr(0x560, 0);
	csid_wr(0x564, 0);
	csid_wr(CAM980_PATH_CFG0, DC_RAW_PATH | (1u << 31));
	csid_wr(CAM980_WM_CFG, 0);
	csid_wr(CAM980_WM_IMAGE_CFG0, DC_RAW_SHAPE);
	csid_wr(CAM980_WM_IMAGE_CFG1, 0);
	csid_wr(CAM980_WM_IMAGE_CFG2, DC_RAW_STRIDE);
	csid_wr(CAM980_WM_PACKER, 0);
	csid_wr(CAM980_WM_FRAME_INCR, DC_RAW_BYTES >> 8);
	csid_wr(CAM980_WM_HEADER, 0);
	csid_wr(CAM980_WM_LINE_DONE, 0);
	csid_wr(CAM980_WM_IRQ_PERIOD, 0);
	csid_wr(CAM980_WM_IRQ_PATTERN, 1);
	csid_wr(CAM980_WM_PREFETCH, 0);
	csid_wr(CAM980_WM_PREFETCH_MASK, 0);
	csid_wr(CAM980_WM_ADDR_CONFIG, 0);
	/* .402 cam_vfe_bus_ver3_start_wm: report WM constraints in STATUS_1. */
	csid_wr(0x177c, 11u << 8);
	/* Preserve system_cache_cfg. Read back every field bounding the
	 * write before placing an address in the hardware queue. */
	uint32_t path = reg_rd(csid_lite_base, CAM980_PATH_CFG0);
	uint32_t shape = reg_rd(csid_lite_base, CAM980_WM_IMAGE_CFG0);
	uint32_t stride = reg_rd(csid_lite_base, CAM980_WM_IMAGE_CFG2);
	uint32_t inc = reg_rd(csid_lite_base, CAM980_WM_FRAME_INCR);
	uint32_t disabled = reg_rd(csid_lite_base, CAM980_WM_CFG);
	printf("dodge: IFE layout v1 %#x %#x %u %u %#x %#x WM0 %#x header %#x status %#x\n",
	    path, shape, stride, inc, reg_rd(csid_lite_base, CAM980_WM_ADDR_CONFIG),
	    reg_rd(csid_lite_base, CAM980_WM_PACKER), disabled, reg_rd(csid_lite_base, CAM980_WM_HEADER),
	    reg_rd(csid_lite_base, CAM980_BUF_STATUS));
	if (path != (DC_RAW_PATH | (1u << 31)) || shape != DC_RAW_SHAPE || stride != DC_RAW_STRIDE ||
	    inc != DC_RAW_BYTES >> 8 || reg_rd(csid_lite_base, CAM980_WM_ADDR_CONFIG) ||
	    reg_rd(csid_lite_base, CAM980_WM_PACKER) || reg_rd(csid_lite_base, CAM980_WM_HEADER) ||
	    (disabled && disabled != 0x50) || reg_rd(csid_lite_base, CAM980_WM_FIFO) ||
	    reg_rd(csid_lite_base, CAM980_WM_CACHE) != 0x20 ||
	    reg_rd(csid_lite_base, CAM980_BUF_STATUS) ||
	    reg_rd(cam_smmu_base, CAM_SMMU_SMR(m->slot)) != (CAM_SMMU_SMR_VALID | CAM_SMMU_SID_IFE) ||
	    (reg_rd(cam_smmu_base, CAM_SMMU_S2CR(m->slot)) & 0x300ffu) != cam_smmu_bank ||
	    !(reg_rd(cam_smmu_base, cam_smmu_cb_offset + CAM_SMMU_SCTLR) & 1u) ||
	    (reg_rd(cam_smmu_base, cam_smmu_cb_offset + CAM_SMMU_FSR) & CAM_SMMU_FSR_FAULT)) return false;
	w->step = 4;
	w->submitted = true;
	csid_wr(CAM980_WM_ADDRESS, DC_RAW_WM);
	csid_wr(CAM980_WM_CFG, 1);
	csid_wr(CAM980_RUP_AUP, CAM980_RUP_AUP_RDI0);
	csid_wr(CAM980_PATH_CONTROL, 1);
	return (reg_rd(csid_lite_base, CAM980_WM_CFG) & 3u) == 1u;
}

static bool
dc_writer_wait(struct dc_writer *w, uint32_t expected)
{
	w->completed = false;
	w->step = 6;
	for (w->waited = 0; w->waited < 200000; w->waited += 500) {
		w->buf = reg_rd(csid_lite_base, CAM980_BUF_STATUS);
		w->path |= reg_rd(csid_lite_base, CAM980_PATH_STATUS);
		w->rx |= reg_rd(csid_lite_base, CAM980_RX_STATUS);
		w->overflow = reg_rd(csid_lite_base, CAM980_BUS_OVERFLOW);
		if (w->buf == UINT32_MAX || w->overflow || (w->rx & CAM980_RX_FATAL) ||
		    (w->path & CAM980_PATH_FATAL)) break;
		if (w->buf & CAM980_RDI0_DONE) {
			w->consumed = reg_rd(csid_lite_base, CAM980_WM_CONSUMED);
			w->completed = w->consumed == expected;
			break;
		}
		dc_burst_wait(500);
	}
	if (!w->completed) {
		/* Sample before MODE_SELECT and RESET destroy the distinction
		 * between a stalled bus, a malformed request and a translation fault. */
		uint32_t fsr = reg_rd(cam_smmu_base, cam_smmu_cb_offset + CAM_SMMU_FSR);
		printf("dodge: WM stall v1 %u %#x %#x %#x %#x %#x %#x %#x %#x %#x\n",
		    w->waited, w->buf, w->path, w->overflow, reg_rd(csid_lite_base, 0x1264),
		    reg_rd(csid_lite_base, 0x1270), reg_rd(csid_lite_base, 0x1780),
		    reg_rd(csid_lite_base, 0x1784), reg_rd(csid_lite_base, CAM980_WM_FIFO), fsr);
		if (fsr != UINT32_MAX && (fsr & CAM_SMMU_FSR_FAULT))
			printf("dodge: WM fault v1 %#x %#x %#x\n",
			    reg_rd(cam_smmu_base, cam_smmu_cb_offset + CAM_SMMU_FAR + 4),
			    reg_rd(cam_smmu_base, cam_smmu_cb_offset + CAM_SMMU_FAR),
			    reg_rd(cam_smmu_base, cam_smmu_cb_offset + 0x68));
	}
	return w->completed;
}

static bool
dc_writer_capture(struct dc_writer *w, struct dc_burst_result *s)
{
	w->step = 5;
	if (dc_burst_start(s)) (void)dc_writer_wait(w, DC_RAW_WM);
	bool off = dc_burst_stop(s);
	struct dc_packet before = {0}, p = dc_packet_state();
	uint32_t footer = reg_rd(csid_lite_base, 0x228);
	bool packets = dc_packets_match(&before, &p) && ((footer >> 16) == (footer & 0xffffu)) &&
	    reg_rd(csid_lite_base, 0x22c) == p.header;
	printf("dodge: IFE done v1 %u %u %#x %#x %#x %#x %#x %u %#x %#x %#x %#x %u\n",
	    (unsigned)w->completed, w->waited, w->buf, w->consumed, w->path, w->rx, w->overflow,
	    p.count, p.header, p.ecc, p.crc, footer, (unsigned)packets);
	return w->completed && packets && off && s->after == 255;
}

/* The stop ACK or a confirmed reset pin precedes this call. Leave
 * translations and memory owned if any hardware can still write. */
static bool
dc_writer_drain(struct dc_writer *w)
{
	if (!w->configured) return true;
	if (!cam_native_reset(true)) {
		printf("dodge: WM reset failed v1 %#x %#x %u\n", cam_capture.reset_status,
		    reg_rd(csid_lite_base, CAM980_TOP_STATUS), (unsigned)cam_native_reset_failed);
		return false;
	}
	csid_wr(CAM980_PATH_CONTROL, 0);
	csid_wr(CAM980_PATH_CFG0, 0);
	csid_wr(CAM980_WM_CFG, 0);
	csid_wr(CAM980_PATH_MASK, 0);
	csid_wr(CAM980_RX_MASK, 0);
	csid_wr(CAM980_BUF_MASK, 0);
	csid_wr(CAM980_TOP_MASK, 1);
	csid_wr(CAM980_BUF_CLEAR, CAM980_RDI0_DONE);
	csid_wr(CAM980_IRQ_COMMAND, 1);
	uint32_t cfg = reg_rd(csid_lite_base, CAM980_WM_CFG);
	w->drained = cam_poll(csid_lite_base, CAM980_WM_FIFO, UINT32_MAX, 0, 100000) &&
	    (!cfg || cfg == 0x50) && !reg_rd(csid_lite_base, CAM980_PATH_CFG0) &&
	    !reg_rd(csid_lite_base, CAM980_BUF_MASK) && !reg_rd(csid_lite_base, CAM980_PATH_MASK) &&
	    !reg_rd(csid_lite_base, CAM980_RX_MASK) && cam_native_idle() && dc_extra_idle();
	printf("dodge: WM drain v1 %#x %#x %#x %#x %#x %#x %#x %u\n", cam_capture.reset_status,
	    cfg, reg_rd(csid_lite_base, CAM980_WM_FIFO), reg_rd(csid_lite_base, CAM980_PATH_CFG0),
	    reg_rd(csid_lite_base, CAM980_BUF_MASK), reg_rd(csid_lite_base, CAM980_PATH_MASK),
	    reg_rd(csid_lite_base, CAM980_RX_MASK), (unsigned)w->drained);
	return w->drained;
}

static bool
dc_writer_pixels(struct dc_writer *w, const struct dc_dma *m)
{
	if (!w->submitted || !w->completed || !w->drained || m->translated || m->context ||
	    m->published || m->route || (m->fsr & CAM_SMMU_FSR_FAULT)) return false;
	FlushPoC_DcacheRegion(cam_region_vbase, DC_RAW_EXTENT);
	struct dc_raw_stats stats;
	bool ok = dc_raw_check((const uint8_t *)cam_region_vbase, &stats);
	printf("dodge: RAW10 pixels v1 %u %u %u %u %u %u %u\n", stats.rows, stats.unchanged,
	    stats.tail_errors, stats.minimum, stats.maximum, stats.mean, (unsigned)ok);
	return ok;
}
