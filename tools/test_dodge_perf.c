/* Exercise the policy and the six hardware counters with a fake aperture. */
#include "../kernel/files/bsd/dev/adreno8/dodge_perf.h"
#include "../kernel/files/bsd/dev/adreno8/dodge_bandwidth.h"
#include <stdio.h>

#define CHECK(x) do { if (!(x)) return __LINE__; } while (0)

static int
governors(void)
{
	for (unsigned arm = 0; arm < 32; arm++) {
		uint32_t low = 1500, high = 2000;
		CHECK(dodge_page_lead(arm, 16ull << 30, 5836ull << 20, 16384, &low, &high) == (arm == 16 || arm == 21));
		CHECK(low == (arm == 21 ? 8192 : arm == 16 ? 4096 : 1500));
		CHECK(high == (arm == 21 ? 10240 : arm == 16 ? 5120 : 2000));
		CHECK(!dodge_page_lead(arm, 16ull << 30, 5836ull << 20, 16384, &low, &high));
	}
	uint32_t low = 3500, high = 4000;
	CHECK(!dodge_page_lead(16, 14ull << 30, 5836ull << 20, 16384, &low, &high));
	CHECK(!dodge_page_lead(16, 16ull << 30, 4ull << 30, 16384, &low, &high));
	CHECK(!dodge_page_lead(16, 16ull << 30, 7ull << 30, 16384, &low, &high));
	CHECK(!dodge_page_lead(16, 16ull << 30, 5836ull << 20, 4096, &low, &high));
	CHECK(low == 3500 && high == 4000);
	CHECK(dodge_page_lead(16, 16ull << 30, 5836ull << 20, 16384, &low, &high));
	CHECK(!dodge_page_lead(16, 16ull << 30, 5836ull << 20, 16384, &low, &high));
	CHECK(low == 4096 && high == 5120);
	CHECK(!dodge_page_lead(21, 16ull << 30, 5836ull << 20, 16384, &low, &high));
	low = 1500;
	high = 2000;
	CHECK(!dodge_page_lead(21, 16ull << 30, (6ull << 30) + 1, 16384, &low, &high));
	CHECK(!dodge_page_lead(21, 16ull << 30, 5836ull << 20, 4096, &low, &high));
	CHECK(low == 1500 && high == 2000);
	/* All 16 KiB requests through the largest eligible class. Neither a
	 * low budget nor a client above the working-set guide gets padding. */
	for (uint64_t size = 16384; size <= (64ull << 20); size += 16384) {
		uint64_t wide = dodge_sweep_capacity(size, size, 0, 416ull << 20);
		CHECK(wide >= size && wide - size <= size / 4 && !(wide & 16383));
		if (size < (8ull << 20) || size > (36ull << 20)) CHECK(wide == size);
		else CHECK(wide == dodge_band_end(dodge_target_band(size)));
		CHECK(dodge_sweep_capacity(size, size, 0, (320ull << 20) - 1) == size);
		CHECK(dodge_sweep_capacity(size, size, 512ull << 20, 416ull << 20) == size);
		uint64_t native = dodge_native_capacity(size, size, 476ull << 20, 320ull << 20);
		CHECK(native >= size && native - size <= size / 8);
		CHECK(native == ((size >= (32ull << 20) && size < (36ull << 20)) ? (36ull << 20) : size));
		CHECK(dodge_native_capacity(size, size, (476ull << 20) + 1, 416ull << 20) == size);
		CHECK(dodge_native_capacity(size, size, 0, (320ull << 20) - 1) == size);
	}
	CHECK(dodge_sweep_capacity(25ull << 20, 25ull << 20, 483ull << 20, 320ull << 20) == 29ull << 20);
	CHECK(dodge_sweep_capacity(25ull << 20, 25ull << 20, (483ull << 20) + 1, 320ull << 20) == 25ull << 20);
	for (unsigned idle = 0; idle <= 480; ++idle) {
		uint64_t prev = 96ull << 20, retired = (uint64_t)idle << 20;
		for (unsigned avail = 752; avail <= 1024; ++avail) {
			uint64_t n = dodge_return_window((uint64_t)avail << 20, retired);
			CHECK(n >= prev && n <= (416ull << 20));
			CHECK(n == (96ull << 20) || (n <= retired && avail > 768));
			prev = n;
		}
	}
	CHECK(dodge_return_window(896ull << 20, 384ull << 20) == (224ull << 20));
	for (unsigned mask = 0; mask < 256; mask++) {
		bool pair = mask == 3 || mask == 5 || mask == 6 || mask == 9 || mask == 10 || mask == 12;
		CHECK(dodge_idle_big_mask(mask, 4, 2400000, 1689600, 1, 550, 550, true) == (pair ? 15u ^ mask : 0u));
		CHECK(!dodge_idle_big_mask(mask, 4, 2400000, 1958400, 1, 550, 550, true));
		CHECK(!dodge_idle_big_mask(mask, 4, 2400000, 1689600, 1, 551, 550, true));
		CHECK(!dodge_idle_big_mask(mask, 4, 2400000, 0, 1, 550, 550, true));
		CHECK(!dodge_idle_big_mask(mask, 4, 2400000, 1401600, 1, 550, 550, false));
		CHECK(!dodge_idle_big_mask(mask, 7, 2400000, 1401600, 1, 550, 550, true));
		CHECK(dodge_prime_available(mask, 4, 2400000, 2438400, 1, 550, 550, true) == pair);
		/* R117: a throttled prime should not be preferred over a faster big core. */
		CHECK(!dodge_prime_available(mask, 4, 2400000, 1401600, 1, 10, 550, true));
		CHECK(!dodge_prime_available(mask, 4, 2400000, 2438400, 1, 551, 550, true));
		CHECK(!dodge_prime_available(mask, 7, 2400000, 2438400, 1, 10, 550, true));
		CHECK(!dodge_prime_available(mask, 4, 2400000, 2438400, 1, 10, 550, false));
	}
	for (unsigned limit = 0; limit <= 13; limit++) {
		for (unsigned normal = 0; normal <= 13; normal++) {
			unsigned base = normal > 10 ? 10 : normal;
			if (base > limit) base = limit;
			CHECK(dodge_foreground_level(normal, 10, limit, 120, 100, 110, 550, 50, false) == base);
			CHECK(dodge_foreground_level(normal, 10, limit, 120, 100, 99, 550, 50, true) == base);
			CHECK(dodge_foreground_level(normal, 10, limit, 120, 100, 121, 550, 50, true) == base);
			CHECK(dodge_foreground_level(normal, 10, limit, 200, 100, 149, 550, 50, true) == base);
			CHECK(dodge_foreground_level(normal, 10, limit, 650, 100, 640, 550, 50, true) == base);
			CHECK(dodge_foreground_level(normal, 10, limit, 640, 100, 640, 550, 50, true) ==
			    (limit > 10 ? limit : base));
		}
	}
	for (unsigned depth = 0; depth <= 8; depth++) {
		CHECK(dodge_submit_depth(depth, true, true, 149, 100, 50) == (depth == 4 ? 3 : depth));
		CHECK(dodge_submit_depth(depth, false, true, 149, 100, 50) == depth);
		CHECK(dodge_submit_depth(depth, true, false, 149, 100, 50) == depth);
		CHECK(dodge_submit_depth(depth, true, true, 150, 100, 50) == depth);
		CHECK(dodge_submit_depth(depth, true, true, 99, 100, 50) == depth);
		CHECK(dodge_submit_depth(depth, true, true, 1, 0, 50) == depth);
	}
	return 0;
}

static int
firmware(void)
{
	for (uint32_t n = 0; n < 4096; n++) {
		uint32_t request = (n << 20) | 0x30cu;
		uint32_t reply[] = {0x1040c, request, 1, 0};
		struct dodge_ab_reply a = {0};
		CHECK(!dodge_ab_supported(&a));
		CHECK(!dodge_ab_ack(&a, request, reply, 3));
		CHECK(!dodge_ab_ack(&a, request ^ 0x100000u, reply, 4));
		CHECK(!dodge_ab_ack(&a, request ^ 1, reply, 4));
		reply[0] ^= 1;
		CHECK(!dodge_ab_ack(&a, request, reply, 4));
		reply[0] ^= 1;
		if (n & 1) reply[1] |= 1u << 19;
		CHECK(dodge_ab_ack(&a, request, reply, 4) && dodge_ab_supported(&a));
		CHECK(!dodge_ab_ack(&a, request, reply, 4));
		a.seen = false;
		if (n & 2) reply[2] = 0;
		else reply[3] = 1;
		CHECK(dodge_ab_ack(&a, request, reply, 4) && !dodge_ab_supported(&a));
	}
	struct dodge_activity a = {0};
	uint32_t msg[15] = {[1] = 1, [6] = 0xffffff00u, [7] = 1, [8] = 1919744, [9] = 2, [12] = 960000};
	dodge_activity_add(&a, msg);
	CHECK(a.samples == 1 && a.span == 1920000 && dodge_activity_permille(&a, 100000000) == 500);
	CHECK(dodge_activity_permille(&a, 20000000) == 1000);
	msg[12] = 1920001;
	dodge_activity_add(&a, msg);
	CHECK(a.samples == 1 && a.rejected == 1 && dodge_activity_permille(&a, 100000000) == 0);
	msg[12] = 0;
	dodge_activity_add(&a, msg);
	msg[1] = 2;
	msg[12] = 10;
	dodge_activity_add(&a, msg);
	CHECK(a.rejected == 3);
	CHECK(a.empty == 1 && a.one_tick == 1 && !a.longer);
	msg[1] = 1;
	msg[12] = 960000;
	for (unsigned i = 0; i < 11; i++) dodge_activity_add(&a, msg);
	CHECK(!dodge_activity_floor(&a, 1200000000)); /* reject the foreign context */
	a = (struct dodge_activity){0};
	for (unsigned i = 0; i < 4; i++) dodge_activity_add(&a, msg);
	CHECK(dodge_activity_floor(&a, 500000000) == 400);
	msg[12] = 1920001;
	dodge_activity_add(&a, msg);
	CHECK(!dodge_activity_permille(&a, 500000000) && dodge_activity_floor(&a, 500000000) == 400);
	msg[12] = 0;
	dodge_activity_add(&a, msg);
	CHECK(!dodge_activity_floor(&a, 500000000)); /* too many missing jobs */
	msg[12] = 960000;
	for (unsigned i = 0; i < 8; i++) dodge_activity_add(&a, msg);
	CHECK(dodge_activity_floor(&a, 1200000000) == 500);
	msg[12] = 1920002;
	dodge_activity_add(&a, msg);
	CHECK(a.longer == 1 && !dodge_activity_floor(&a, 1200000000));
	uint32_t table[] = {0, 781250, 2136718, 5285156, 6074218, 6671875, 8171875,
	                    10687500, 12449218, 14398437, 16500000, 18597656};
	for (unsigned i = 1; i < 12; i++) {
		unsigned prev = 0;
		for (unsigned load = 0; load <= 1000; load++) {
			uint32_t word = dodge_ab_word(table, 12, i, load);
			unsigned ab = word >> 16;
			CHECK((word & 0xffffu) == (0x100u | i));
			CHECK(ab && ab < 0xffffu && ab >= prev);
			CHECK((uint64_t)ab * table[11] <= (uint64_t)table[i] * 65536);
			prev = ab;
		}
	}
	CHECK(dodge_ab_word(table, 12, 11, 1000) == 0xfffe010bu);
	CHECK(dodge_ab_word(table, 12, 0, 10) == 0);
	CHECK(dodge_ab_word(table, 12, 12, 10) == 12);
	table[11]--;
	CHECK(dodge_ab_word(table, 12, 7, 500) == 7);
	return 0;
}

enum { GPU_TESTED = 1 };
static unsigned gpu_state = GPU_TESTED, accesses, writes;
static bool adreno8_gpu8_ifpc, adreno8_gpu8_preempt, adreno8_direct_ring, powered;
static uint32_t regs[0x4000];
static bool gpu_accessible(void) { return powered; }
static uint32_t gpu_read(uint32_t reg) { accesses++; return regs[reg]; }
static void gpu_write(uint32_t reg, uint32_t val) { writes++; regs[reg] = val; }
#include "../kernel/files/bsd/dev/adreno8/dodge_gbif.inc"

static int
counters(void)
{
	uint64_t elapsed, data[6];
	CHECK(!dodge_gbif_sample(1, &elapsed, data) && !accesses);
	powered = true;
	adreno8_gpu8_ifpc = true;
	CHECK(!dodge_gbif_sample(2, &elapsed, data) && !accesses);
	adreno8_gpu8_ifpc = false;
	regs[0x3cc0] = 1;
	CHECK(!dodge_gbif_sample(3, &elapsed, data) && !writes);
	dodge_gbif.attempted = false;
	regs[0x3cc0] = 0x40010;
	regs[0x3cc2] = 0x123;
	regs[0x3cc4] = 0xef1234;
	regs[0x3cc6] = 0xfffffffeu;
	CHECK(!dodge_gbif_sample(10000, &elapsed, data));
	CHECK(regs[0x3cc0] == 0x7001f && regs[0x3cc2] == 0x2f2e2322 && regs[0x3cc4] == 0xef0100);
	regs[0x3cc7] = 1;
	regs[0x3cc6] = 10;
	regs[0x3cc8] = 20;
	regs[0x3cca] = 30;
	regs[0x3ccc] = 40;
	regs[0x3ce0] = 50;
	regs[0x3ce1] = 60;
	CHECK(dodge_gbif_sample(110000, &elapsed, data) && elapsed == 100000 && data[0] == 12);
	for (unsigned i = 1; i < 6; i++) CHECK(data[i] == 10 * (1 + i));
	regs[0x3ce1] = 0;
	CHECK(!dodge_gbif_sample(210000, &elapsed, data));
	powered = false;
	CHECK(!dodge_gbif_sample(310000, &elapsed, data));
	powered = true;
	CHECK(!dodge_gbif_sample(410000, &elapsed, data));
	dodge_gbif_stop();
	CHECK(regs[0x3cc0] == 0x40010 && regs[0x3cc2] == 0x123 && regs[0x3cc4] == 0xef1234);
	CHECK(!regs[0x3cc1] && !dodge_gbif.owned);
	return 0;
}

int
main(void)
{
	int rc = governors();
	if (!rc) rc = firmware();
	if (!rc) rc = counters();
	if (rc) printf("performance policy failure at line %d\n", rc);
	return rc;
}
