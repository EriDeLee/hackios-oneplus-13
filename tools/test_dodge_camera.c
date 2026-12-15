/* Host-only test of the OnePlus 13 probe. Exit code is the first failed line. */
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include "../kernel/files/bsd/dev/dodge/dodge_camera_probe.inc"
#include "../kernel/files/bsd/dev/dodge/dodge_camera_burst.inc"
#include "../kernel/files/bsd/dev/dodge/dodge_camera_rail.h"
#include "../kernel/files/bsd/dev/dodge/dodge_camera_link.h"
#include "../kernel/files/bsd/dev/dodge/dodge_camera_frame.h"

#define CHECK(x) do { if (!(x)) return __LINE__; } while (0)
#define BIT(x) (1u << (x))

static unsigned elapsed, access_count, refused, stop_count, stream;
static bool dc_burst_get(uint16_t reg, uint8_t *out)
{
	if (reg != 5 && reg != 0x100) __builtin_trap();
	*out = reg == 0x100 ? (uint8_t)stream : stream ? (uint8_t)(elapsed / 41667) : 255;
	return ++access_count != refused;
}
static bool dc_burst_set(uint16_t reg, uint8_t value)
{
	static const uint16_t off[] = { 0x3160, 0x3161, 0x0100 };
	if (!value && reg != off[stop_count++ % 3]) __builtin_trap();
	if (value && (reg != 0x100 || value != 1 || stream)) __builtin_trap();
	if (reg == 0x100) stream = value;
	return ++access_count != refused;
}
static void dc_burst_wait(unsigned us) { elapsed += us; }

enum fault {
	GOOD, OTHER_ID, DEAD_CCI, OLD_IRQ, OLD_DATA, Q0_BUSY, Q1_BUSY, BAD_TIMING,
	SHORT_LOAD, EARLY_DONE, NO_ACK, NO_DONE, NO_UNLOCK, NO_DATA, DOUBLE_DATA,
	EXTRA_DATA, LATE_ERROR
};

struct fake {
	enum fault fault;
	enum dodge_cam_resource fail_at;
	enum dodge_cam_claim failure;
	uint32_t held, stuck, released, elapsed, polls, starts, reads, writes, words;
	uint32_t timing[5], queue[5], exec;
	unsigned drops, order[DCAM_COUNT], at[DCAM_COUNT], off[DCAM_COUNT];
	bool invalid;
};

static enum dodge_cam_claim
claim(void *context, enum dodge_cam_resource key, const struct dodge_cam_request *req)
{
	struct fake *f = context;
	if (f->held != BIT(key) - 1 || !req) f->invalid = true;
	f->at[key] = f->elapsed;
	enum dodge_cam_claim a = f->fail_at == key ? f->failure : DCAM_HELD;
	if (a != DCAM_DENIED) f->held |= BIT(key);
	return a;
}

static bool
release(void *context, enum dodge_cam_resource key)
{
	struct fake *f = context;
	if (!(f->held & BIT(key)) || (f->released & BIT(key)) || f->drops >= DCAM_COUNT) {
		f->invalid = true;
		return false;
	}
	if (key == DCAM_TITAN && (f->held & (BIT(DCAM_MCLK) | BIT(DCAM_CCI)))) f->invalid = true;
	f->order[f->drops++] = key;
	f->off[key] = f->elapsed;
	f->released |= BIT(key);
	if (f->stuck & BIT(key)) return false;
	f->held &= ~BIT(key);
	return true;
}

static void
wait_us(void *context, uint32_t us)
{
	struct fake *f = context;
	f->elapsed += us;
	if (us == 10) f->polls++;
}

static void
write_reg(void *context, uint32_t reg, uint32_t value)
{
	struct fake *f = context;
	if (f->held != BIT(DCAM_COUNT) - 1 || f->starts) f->invalid = true;
	f->writes++;
	if (reg >= 0x200 && reg <= 0x210 && !(reg & 3)) f->timing[(reg - 0x200) / 4] = value;
	else if (reg == 0x610 && f->words < 5) f->queue[f->words++] = value;
	else if (reg == 0x600 && f->words == 5) f->exec = value;
	else if (reg == 8 && value == 8 && f->exec == 5) f->starts++;
	else f->invalid = true;
}

static uint32_t
read_reg(void *context, uint32_t reg)
{
	struct fake *f = context;
	if (f->held != BIT(DCAM_COUNT) - 1) f->invalid = true;
	switch (reg) {
	case 0: return f->fault == DEAD_CCI ? 0xffffffffu : 0x20000000;
	case 0x504: return f->fault == Q0_BUSY;
	case 0x604:
		if (f->fault == Q1_BUSY) return 1;
		if (!f->starts) return f->words - (f->words && f->fault == SHORT_LOAD);
		return f->polls < 4 || f->fault == NO_UNLOCK;
	case 0xc0c:
		if (!f->starts) return f->fault == OLD_IRQ || (f->exec && f->fault == EARLY_DONE) ? 0x1000 : 0;
		if (f->fault == NO_ACK || (f->reads && f->fault == LATE_ERROR)) return 0x40001000;
		return f->polls < 2 || f->fault == NO_DONE ? 0 : 0x1000;
	case 0x21c:
		if (!f->starts) return f->fault == OLD_DATA;
		if (f->reads) return f->fault == EXTRA_DATA;
		return f->fault == DOUBLE_DATA ? 2 : f->fault != NO_DATA;
	case 0x218:
		if (!f->starts || f->polls < 4 || f->reads) f->invalid = true;
		f->reads++;
		return f->fault == OTHER_ID ? 0x0091861a : 0x0086911a;
	default:
		if (reg >= 0x200 && reg <= 0x210 && !(reg & 3))
			return f->fault == BAD_TIMING ? 0 : f->timing[(reg - 0x200) / 4];
		f->invalid = true;
		return 0;
	}
}

static bool
run(struct fake *f, struct dodge_cam_result *r)
{
	const struct dodge_cam_ops ops = { f, claim, release, wait_us, read_reg, write_reg, 0 };
	return dodge_camera_probe_main(&ops, r);
}

int
main(void)
{
	CHECK(dc_rt_confirm(true, 2, 1, 0, 0x100205, 0xe00000c8));
	CHECK(dc_rt_confirm(false, 0x10, 0x80000000, 0x80000000, 0x100001, 0xe0000000));
	for (unsigned i = 1; i < 8; ++i)
		CHECK(!dc_rt_confirm(false, 0x10 | i, 0x80000000, 0x80000000, 0x100001, 0xe0000000));
	CHECK(!dc_rt_confirm(false, 0x10, 1, 0x80000000, 0x100001, 0xe0000000));
	CHECK(!dc_rt_confirm(false, 0x10, 0x80000000, 0, 0x100001, 0xe0000000));
	CHECK(!dc_rt_confirm(false, 0x10, 0x80000000, 0x80000000, 0x100001, 0xe00000c8));
	static uint64_t pt[6][512];
	static uint8_t pixels[DC_RAW_EXTENT];
	uint64_t page[] = {0x110000000ull, 0x110001000ull, 0x110002000ull, 0x110003000ull,
	    0x110004000ull, 0x110005000ull};
	uint64_t base = 0x240000000ull;
	CHECK(dc_raw_pages(pt, page, base, 1));
	CHECK(pt[0][1] == (page[1] | 3) && pt[1][0] == (page[2] | 3) && pt[1][1] == (page[3] | 3));
	for (unsigned i = 0; i < 512; i++) {
		if (i != 1) CHECK(!pt[0][i]);
		if (i >= 2) CHECK(!pt[1][i]);
	}
	for (unsigned i = 0; i < 1024; i++) {
		uint64_t p = pt[2 + i / 512][i % 512];
		if (i >= DC_RAW_PAGES) CHECK(!p);
		else CHECK((p & 0xffffff000ull) == base + 4096u * i && (p & 0xfffu) == 0xe43u);
	}
	CHECK(!dc_raw_pages(pt, page, base + 1, 1));
	CHECK(!dc_raw_pages(pt, page, page[3], 1));
	CHECK(!dc_raw_pages(pt, page, (1ull << 36) - DC_RAW_EXTENT + 4096, 1));
	CHECK(!dc_raw_pages(pt, page, base, 0) && !dc_raw_pages(pt, page, base, 3));
	CHECK(!dc_raw_pages(pt, page, (1ull << 36) - DC_RAW_EXTENT, 2));
	CHECK(dc_raw_pages(pt, page, base, 2));
	CHECK(!pt[1][2] && !pt[1][3] && pt[1][4] == (page[4] | 3) && pt[1][5] == (page[5] | 3));
	for (unsigned i = 0; i < 1024; i++) {
		uint64_t p = pt[4 + i / 512][i % 512];
		if (i >= DC_RAW_PAGES) CHECK(!p);
		else CHECK(p == pt[2 + i / 512][i % 512] + DC_RAW_SLOT);
	}
	page[1] = page[0];
	CHECK(!dc_raw_pages(pt, page, base, 1));
	struct dc_raw_stats stats;
	memset(pixels, 0xa5, sizeof(pixels));
	CHECK(!dc_raw_check(pixels, &stats) && !stats.rows);
	memset(pixels, 0, DC_RAW_BYTES);
	CHECK(!dc_raw_check(pixels, &stats));
	pixels[0] = 255;
	pixels[4] = 3;
	CHECK(dc_raw_check(pixels, &stats) && stats.maximum == 1023 && stats.rows == 1488);
	pixels[DC_RAW_BYTES] = 0;
	CHECK(!dc_raw_check(pixels, &stats) && stats.tail_errors == 1);
	pixels[DC_RAW_BYTES] = 0xa5;
	memset(pixels + DC_RAW_BYTES - 16, 0xa5, 16);
	CHECK(!dc_raw_check(pixels, &stats) && stats.rows == 1487 && stats.unchanged == 1);
	struct dc_packet empty = {0}, packet = { .count = 1488, .header = 0x2b09b0 };
	CHECK(dc_csi_unrouted(0, 0, 0, 0, 0, &empty));
	CHECK(dc_csi_unrouted(0x32103, 1, 0, 1, 0, &empty));
	CHECK(!dc_csi_unrouted(0x32103, 1, 0, 1, 1, &empty));
	CHECK(!dc_csi_unrouted(0x32103, 1, 0, 3, 0, &empty));
	CHECK(!dc_csi_unrouted(DC_CSI_RX0, DC_CSI_RX1, 0, 0, 0, &empty));
	CHECK(!dc_csi_unrouted(1u << 27, 0, 0, 0, 0, &empty));
	CHECK(!dc_csi_unrouted(0, 0, DC_CSI_CAPTURE, 0, 0, &empty));
	CHECK(!dc_csi_unrouted(0, 0, 0, 0, 1, &empty));
	CHECK(!dc_csi_unrouted(0, 0, 0, 0, 0, &packet));
	CHECK(dc_packets_match(&empty, &packet));
	for (unsigned fail = 0; fail < 8; ++fail) {
		struct dc_packet old = empty, v = packet;
		if (!fail) old.count++;
		else if (fail == 1) old.header = v.header;
		else if (fail == 2) v.count--;
		else if (fail == 3) v.ecc++;
		else if (fail == 4) v.crc++;
		else if (fail == 5) v.header ^= 1u << 22;
		else if (fail == 6) v.header--;
		else v.rx = 0x800;
		CHECK(!dc_packets_match(&old, &v));
	}
	uint8_t table[DC_PHY5_BYTES] = {0};
	CHECK(!dc_phy_valid(table, sizeof(table)));
	for (unsigned i = 0; i < 108; ++i) {
		uint8_t *r = table + 16 * i;
		r[0] = 4;
		r[1] = 2;
		r[12] = 1;
		if (i < 24 && i % 8 == 4) {
			r[0] = 0x78;
			r[1] += (uint8_t)(4 * (i / 8));
			r[12] = 0;
			r[13] = 8;
		} else if (i >= 24 && i < 36 && i % 4 < 2) {
			r[0] = (i & 1) ? 8 : 12;
			r[1] += (uint8_t)(4 * ((i - 24) / 4));
			r[12] = (i & 1) ? 8 : 4;
		}
		r[4] = 0x8a;
	}
	CHECK(dc_phy_valid(table, sizeof(table)) && !dc_phy_valid(table, sizeof(table) - 1));
	CHECK(dc_phy_value(table + 24 * 16) == 63 && !dc_phy_value(table + 25 * 16));
	CHECK(dc_phy_value(table + 4 * 16) == 0x8a);
	for (unsigned i = 0; i < 108; ++i) {
		table[i * 16 + 1] |= 0x10;
		CHECK(!dc_phy_valid(table, sizeof(table)));
		table[i * 16 + 1] &= 0xf;
	}
	for (unsigned i = 0; i < 2; ++i) {
		const struct dc_phy_rail *rail = &dc_phy_rails[i];
		struct dc_phy_state s = { .type = 4 };
		CHECK(dc_phy_check(rail, &s) == DC_PHY_IDLE);
		s.status = 0x80;
		CHECK(dc_phy_check(rail, &s) == DC_PHY_UNKNOWN);
		s.enable = 0x80;
		s.mode = 7;
		for (unsigned mv = 0; mv < 4096; ++mv) {
			s.low = (uint8_t)mv;
			s.high = (uint8_t)(mv >> 8);
			unsigned min = i ? 880 : 1200, max = i ? 920 : 1256;
			CHECK(dc_phy_check(rail, &s) == (mv >= min && mv <= max ? DC_PHY_POWERED : DC_PHY_UNKNOWN));
		}
		s.low = (uint8_t)rail->min_mv;
		s.high = (uint8_t)(rail->min_mv >> 8);
		s.mode = 4;
		CHECK(dc_phy_check(rail, &s) == DC_PHY_UNKNOWN);
		s.mode = 7;
		s.status = 0xff;
		CHECK(dc_phy_check(rail, &s) == DC_PHY_UNKNOWN);
	}
	for (refused = 0; refused <= 21; ++refused) {
		elapsed = access_count = stop_count = stream = 0;
		struct dc_burst_result s = {0};
		bool ok = dc_burst_run(&s);
		CHECK(!stream && elapsed <= 244000);
		if (refused == 1 || refused == 2) CHECK(!s.attempted && !stop_count);
		else CHECK(s.attempted && s.stopped && stop_count == (refused >= 17 && refused <= 20 ? 6u : 3u));
		CHECK(ok == (!refused || (refused >= 17 && refused <= 20)));
		if (ok) CHECK(s.active && s.samples == 12 && s.changes == 3 && s.before == 255 && s.after == 255);
	}
	static const unsigned down[] = { DCAM_RESET_HIGH, DCAM_MCLK, DCAM_VIO, DCAM_VDIG,
	    DCAM_VAF, DCAM_CUSTOM1, DCAM_VANA, DCAM_CUSTOM2, DCAM_PINS };
	static const enum dodge_cam_status expected[] = {
		DCAM_MATCH, DCAM_DIFFERENT, DCAM_IO, DCAM_BUSY, DCAM_BUSY, DCAM_BUSY, DCAM_BUSY,
		DCAM_TIMING, DCAM_QUEUE, DCAM_BUSY, DCAM_IO, DCAM_TIMEOUT, DCAM_TIMEOUT,
		DCAM_FIFO, DCAM_FIFO, DCAM_FIFO, DCAM_IO
	};
	struct dodge_cam_result r;
	CHECK(!dodge_camera_probe_main(0, &r) && r.status == DCAM_UNAVAILABLE);
	{
		struct fake f = { .fault = GOOD, .fail_at = DCAM_COUNT };
		const struct dodge_cam_ops ops = { &f, claim, release, wait_us, read_reg, write_reg, 0 };
		CHECK(dodge_camera_acquire_main(&ops, &r, true));
		CHECK(!f.drops && r.pending == BIT(DCAM_COUNT) - 1 && f.held == r.pending);
		CHECK(dodge_camera_power_down(&ops, &r) && !r.pending && !f.held && !f.invalid);
		CHECK(f.drops == DCAM_COUNT && f.order[DCAM_COUNT - 1] == DCAM_TITAN);
	}
	for (unsigned fault = GOOD; fault <= LATE_ERROR; fault++) {
		struct fake f = { .fault = fault, .fail_at = DCAM_COUNT };
		CHECK(run(&f, &r) == (fault == GOOD));
		CHECK(!f.invalid && !r.pending && !f.held && f.drops == DCAM_COUNT && r.status == expected[fault]);
		CHECK(f.at[DCAM_CUSTOM2] == 135 && f.at[DCAM_VAF] == 3135 && f.at[DCAM_MCLK] == 4135);
		CHECK(f.at[DCAM_RESET_HIGH] == 5135 && f.at[DCAM_CCI] == 7135);
		CHECK(f.off[DCAM_MCLK] == f.off[DCAM_RESET_HIGH] + 1000 && f.off[DCAM_VIO] == f.off[DCAM_MCLK] + 1000);
		CHECK(f.order[DCAM_COUNT - 1] == DCAM_TITAN);
		bool finished = fault == GOOD || fault == OTHER_ID;
		CHECK(f.order[finished ? DCAM_COUNT - 2 : 0] == DCAM_CCI);
		for (unsigned i = 0; i < sizeof(down) / sizeof(down[0]); i++) CHECK(f.order[i + !finished] == down[i]);
		if (fault >= DEAD_CCI && fault <= Q1_BUSY) CHECK(!f.writes);
		if (fault >= DEAD_CCI && fault <= EARLY_DONE) CHECK(!f.starts);
		if (fault == NO_DONE || fault == NO_UNLOCK) CHECK(f.polls == 1000 && !f.reads);
		if (fault == GOOD) {
			CHECK(f.starts == 1 && f.reads == 1 && r.chip == 0x9186 && f.elapsed == 9175);
			CHECK(f.queue[0] == 6 && f.queue[1] == 0x301a1 && f.queue[2] == 0x16002b &&
			    f.queue[3] == 0x2a && f.queue[4] == 7);
		} else if (fault == OTHER_ID) CHECK(r.chip == 0x8691);
		else CHECK(!r.chip);
	}
	for (unsigned i = 0; i < DCAM_COUNT; i++) {
		for (unsigned partial = 0; partial <= 1; partial++) {
			struct fake f = { .fail_at = i, .failure = partial ? DCAM_PARTIAL : DCAM_DENIED };
			CHECK(!run(&f, &r) && r.failed_at == f.fail_at && r.status == DCAM_POWER && !f.invalid);
			CHECK(!f.writes && !f.starts && !r.pending && !f.held && f.drops == i + partial);
			if (i == DCAM_CCI) {
				for (unsigned j = 0; j < sizeof(down) / sizeof(down[0]); j++) CHECK(f.order[j + partial] == down[j]);
			} else {
				for (unsigned j = 0; j < f.drops; j++) CHECK(f.order[j] == f.drops - j - 1);
			}
		}
		struct fake f = { .fail_at = DCAM_COUNT, .stuck = BIT(i) };
		uint32_t remaining = BIT(i);
		if (i == DCAM_CCI || i == DCAM_MCLK) remaining |= BIT(DCAM_TITAN);
		CHECK(!run(&f, &r) && !f.invalid && r.status == DCAM_MATCH && r.pending == remaining && f.held == remaining);
	}
	struct fake partial = { .fail_at = DCAM_MCLK, .failure = DCAM_PARTIAL, .stuck = BIT(DCAM_MCLK) };
	CHECK(!run(&partial, &r) && !partial.invalid && r.pending == (BIT(DCAM_TITAN) | BIT(DCAM_MCLK)));
	return 0;
}
