/* Two independent, guarded IOVAs. WM0 owns one until both DONE and
 * CONSUMED agree; reading or queueing that slot earlier is forbidden.
 * No address is queued twice in a row, including after a timeout. */
struct dc_video {
	struct dodge_cam_board board;
	struct dodge_cam_result resources;
	struct dc_link link;
	struct dc_fabric fabric;
	struct dc_dma dma;
	struct dc_writer writer;
	uint64_t stamp, first;
	uint32_t frames, queued, ready;
	bool powered, running, readable, failed;
};

static struct dodge_cam_ops
dc_video_ops(struct dc_video *v)
{
	return (struct dodge_cam_ops){&v->board, dc_claim, dc_release, dc_delay, NULL, NULL, dc_id};
}

static bool
dc_video_begin(struct dc_video *v, const uint8_t *sensor, const uint8_t *phy)
{
	if (!sensor || !phy || dc_board_held || v->powered || v->failed || v->frames) return false;
	struct dodge_cam_board *b = &v->board;
	const struct dodge_cam_ops ops = dc_video_ops(v);
	dc_board_held = true;
	b->program = sensor;
	/* The standard identification callback leaves RX to this session. */
	if (!dodge_camera_acquire_main(&ops, &v->resources, true)) {
		dc_board_held = v->resources.pending != 0;
		return false;
	}
	v->powered = true;
	if (!b->mode_ok || !b->titan_owned) return false;
	dc_rx_identify(&b->rx);
	if (!b->rx.identified || !dc_extra_idle()) return false;
	for (unsigned i = 0; i < 2; ++i) {
		const struct dc_phy_rail *r = &dc_phy_rails[i];
		struct dc_phy_state state;
		if (annibale_cmd_db_lookup(r->name, NULL, NULL) != r->vrm ||
		    !dc_channel(b, DCAM_COUNT + i, r->ppid, -1) ||
		    dc_phy_observe(b, i, &state) != DC_PHY_POWERED) return false;
	}
	v->dma.pair = true;
	if (!dc_link_up(&v->link) || !dc_csi_cold(&v->link, true) || !dc_rt_up(&v->fabric) ||
	    !dc_csi_cold(&v->link, false) || !dc_dma_up(&v->dma) || !dc_link_program(&v->link, phy))
		return false;
	struct dc_phy_state rail;
	if (dc_phy_observe(b, 0, &rail) != DC_PHY_POWERED || dc_phy_observe(b, 1, &rail) != DC_PHY_POWERED ||
	    !dc_writer_prepare(&v->writer, &v->dma) || !dc_burst_start(&b->observed)) return false;
	v->running = true;
	return true;
}

static bool
dc_video_take(struct dc_video *v, bool more)
{
	if (!v->running || v->readable || v->failed || v->queued > 1 || !v->dma.translated) return false;
	struct dc_writer *w = &v->writer;
	unsigned slot = v->queued;
	uint32_t wanted = DC_RAW_WM + slot * (DC_RAW_SLOT >> 8);
	if (!dc_writer_wait(w, wanted)) return false;
	uint64_t stamp = mach_absolute_time();
	if (stamp <= v->stamp) return false;
	struct dc_packet p = dc_packet_state();
	if (p.crc || p.ecc || (p.rx & 0x019fb800u) ||
	    (p.header & 0x7ffffffu) != (DC_CSI_RAW10 << 16 | DC_CSI_ROW_BYTES) ||
	    reg_rd(csid_lite_base, CAM980_WM_FIFO) ||
	    (reg_rd(cam_smmu_base, cam_smmu_cb_offset + CAM_SMMU_FSR) & CAM_SMMU_FSR_FAULT))
		return false;
	v->queued = 2;
	if (more) {
		unsigned next = slot ^ 1u;
		csid_wr(CAM980_BUF_CLEAR, CAM980_RDI0_DONE);
		csid_wr(CAM980_IRQ_COMMAND, 1);
		if (!cam_poll(csid_lite_base, CAM980_BUF_STATUS, CAM980_RDI0_DONE, 0, 5000) ||
		    reg_rd(csid_lite_base, CAM980_WM_CONSUMED) != wanted || reg_rd(csid_lite_base, CAM980_WM_FIFO))
			return false;
		csid_wr(CAM980_WM_ADDRESS, DC_RAW_WM + next * (DC_RAW_SLOT >> 8));
		csid_wr(CAM980_RUP_AUP, CAM980_RUP_AUP_RDI0);
		v->queued = next;
	}
	vm_offset_t va = cam_region_vbase + slot * DC_RAW_SLOT;
	FlushPoC_DcacheRegion(va, DC_RAW_EXTENT);
	struct dc_raw_stats stats;
	bool checked = dc_raw_check((const uint8_t *)va, &stats);
	if (v->frames < 8 || !(v->frames % 24) || !checked)
		printf("dodge: IFE video v1 %u %u %#x %llu %u %u %u %u %u %u %u\n", v->frames + 1, slot,
		    w->consumed, (unsigned long long)stamp, stats.rows, stats.unchanged, stats.tail_errors,
		    stats.minimum, stats.maximum, stats.mean, (unsigned)checked);
	if (!checked) return false;
	v->ready = slot;
	v->readable = true;
	v->stamp = stamp;
	if (v->frames == 0) v->first = stamp;
	v->frames++;
	return true;
}

/* Clear only the finished slot after its last CPU read. The sentinels
 * are private: they are never submitted to CoreMedia as a picture. */
static bool
dc_video_return(struct dc_video *v)
{
	if (!v->readable || v->ready > 1 || v->ready == v->queued) return false;
	vm_offset_t va = cam_region_vbase + v->ready * DC_RAW_SLOT;
	memset((void *)va, 0xa5, DC_RAW_EXTENT);
	FlushPoC_DcacheRegion(va, DC_RAW_EXTENT);
	v->readable = false;
	return true;
}

static bool
dc_video_end(struct dc_video *v)
{
	if (!v->powered) return !dc_board_held;
	struct dodge_cam_board *b = &v->board;
	v->running = v->readable = false;
	bool stopped = !b->observed.attempted || dc_burst_stop(&b->observed);
	if (b->observed.attempted && !b->observed.stopped) {
		if (!dc_gpio(b, 0, 0x44, 0)) b->rx.blocked = true;
		dc_burst_wait(1000);
	}
	if (!b->rx.blocked && (!dc_writer_drain(&v->writer) || !dc_dma_down(&v->dma) ||
	    !dc_rt_down(&v->fabric) || !dc_link_down(&v->link))) b->rx.blocked = true;
	const struct dodge_cam_ops ops = dc_video_ops(v);
	bool released = dodge_camera_power_down(&ops, &v->resources);
	v->powered = false;
	dc_board_held = !released || b->rx.blocked || cam_smmu_sync_failed ||
	    cam_smmu_slot != 0xffu || cam_native_reset_failed;
	bool ok = stopped && !dc_board_held && !(v->dma.fsr & CAM_SMMU_FSR_FAULT);
	printf("dodge: IFE video end v1 %u %u %u %u %u %u %#x %#x %#x %#x %u\n", v->frames,
	    v->link.step, v->dma.step, v->writer.step, (unsigned)stopped, (unsigned)v->writer.drained,
	    v->writer.buf, v->writer.path, v->writer.overflow, v->resources.pending, (unsigned)ok);
	return ok;
}
