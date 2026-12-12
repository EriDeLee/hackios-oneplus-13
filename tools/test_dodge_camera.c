/* Host-only test of the OnePlus 13 probe. Exit code is the first failed line. */
#include <stdbool.h>
#include <stdint.h>
#include "../kernel/files/bsd/dev/dodge/dodge_camera_probe.inc"

#define CHECK(x) do { if (!(x)) return __LINE__; } while (0)
#define BIT(x) (1u << (x))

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
	static const unsigned down[] = { DCAM_RESET_HIGH, DCAM_MCLK, DCAM_VIO, DCAM_VDIG,
	    DCAM_VAF, DCAM_CUSTOM1, DCAM_VANA, DCAM_CUSTOM2, DCAM_PINS };
	static const enum dodge_cam_status expected[] = {
		DCAM_MATCH, DCAM_DIFFERENT, DCAM_IO, DCAM_BUSY, DCAM_BUSY, DCAM_BUSY, DCAM_BUSY,
		DCAM_TIMING, DCAM_QUEUE, DCAM_BUSY, DCAM_IO, DCAM_TIMEOUT, DCAM_TIMEOUT,
		DCAM_FIFO, DCAM_FIFO, DCAM_FIFO, DCAM_IO
	};
	struct dodge_cam_result r;
	CHECK(!dodge_camera_probe_main(0, &r) && r.status == DCAM_UNAVAILABLE);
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
