/* SPMI completion and readback can fail independently. Check the common
 * production transaction, including a write that landed but lost its ACK. */
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include "../kernel/files/bsd/dev/dodge/dodge_haptic.h"

static uint8_t regmap[768], initial[768];
static unsigned operations, fail_at, writes, bad, waited, ready, plays;
static unsigned discharge, power_off_at;

static bool
dh_read(uint16_t reg, uint8_t *v, unsigned len)
{
	if (reg < 0xf000 || reg + len > 0xf300 || !len || len > 2) __builtin_trap();
	if (++operations == fail_at) return false;
	memcpy(v, regmap + (reg - 0xf000), len);
	return true;
}

static bool
dh_write(uint16_t reg, const uint8_t *v, unsigned len)
{
	if (reg < 0xf000 || reg + len > 0xf200 || !len || len > 2) __builtin_trap();
	writes++;
	if (reg == 0xf04c) {
		if (*v & 128) {
			plays++;
			if (*v != 0x81 || waited < 500 || regmap[0x48] != 48 || regmap[0x46] != 128 ||
			    regmap[0x5c] != 6 || regmap[0x5d] != 2 || (regmap[0x63] & 128) ||
			    !regmap[0x126] || regmap[0x126] > DH_LIMIT || regmap[0xc]) bad++;
			regmap[11] = ready ? 3 : 0;
		} else if ((regmap[0x4c] & 128) && discharge) {
			power_off_at = waited + discharge;
		} else if (!power_off_at) regmap[11] = 0;
	}
	if ((regmap[0x4c] & 128) && reg != 0xf126 && reg != 0xf04c) bad++;
	memcpy(regmap + (reg - 0xf000), v, len);
	return ++operations != fail_at;
}

static void dh_delay(unsigned us)
{
	waited += us;
	if (power_off_at && waited >= power_off_at) {
		regmap[11] = 0;
		power_off_at = 0;
	}
}

static void
reset_bus(void)
{
	operations = writes = waited = bad = plays = fail_at = 0;
	discharge = power_off_at = 0;
	ready = 1;
	memset(regmap, 0, sizeof(regmap));
	regmap[1] = regmap[0x101] = 5;
	regmap[0x0d] = 2;
	regmap[0x48] = 79;
	regmap[0x49] = 0xb2;
	regmap[0x63] = 0x91;
	regmap[0x67] = 0x9e;
	regmap[0x14a] = 0x80;
	memcpy(initial, regmap, sizeof(initial));
}

#define CHECK(x) do { if (!(x)) return __LINE__; } while (0)
int main(void)
{
	struct dh_device dev = {0};
	for (unsigned i = 0; i < 8; ++i) {
		reset_bus();
		if (i == 0) regmap[1] = 4;
		if (i == 1) regmap[0x101] = 4;
		if (i == 2) regmap[0x0d] = 0;
		if (i == 3) regmap[11] = 3;
		if (i == 4) regmap[0x4c] = 128;
		if (i == 5) regmap[0xc] = 4;
		if (i == 6) regmap[0x246] = 128;
		CHECK(!dh_begin(&dev, i == 7 ? 129 : 1) && !writes && !dev.count);
	}
	reset_bus();
	CHECK(dh_begin(&dev, 64) && !bad && plays == 1);
	CHECK(!dh_begin(&dev, 64) && !dh_amplitude(&dev, 0));
	CHECK(dh_amplitude(&dev, DH_LIMIT) && regmap[0x126] == DH_LIMIT);
	unsigned before_stop = operations;
	CHECK(dh_release(&dev) && !dev.count && !dev.playing && !bad);
	CHECK(!memcmp(regmap, initial, sizeof(initial)));
	unsigned total = operations;
	for (unsigned i = 1; i <= total; ++i) {
		reset_bus();
		fail_at = i;
		bool started = dh_begin(&dev, 64);
		bool drove = started && dh_amplitude(&dev, DH_LIMIT);
		bool released = dh_release(&dev);
		CHECK(i <= before_stop ? !drove : !released);
		CHECK(!(regmap[0x4c] & 128) && !bad);
		if (!released) CHECK(dh_release(&dev));
		CHECK(!dev.playing && !dev.count && !memcmp(regmap, initial, sizeof(initial)));
	}
	reset_bus();
	ready = 0;
	CHECK(!dh_begin(&dev, 64) && dh_release(&dev) && !memcmp(regmap, initial, sizeof(initial)));
	/* Real R140 entry: already enabled, direct source selected. Check
	 * delayed power-down and the fallback that changes unchanged values. */
	for (unsigned us = 1; us <= 18000; us += 31) {
		reset_bus();
		regmap[0x46] = 128;
		regmap[0x4c] = 1;
		regmap[0x126] = 64;
		memcpy(initial, regmap, sizeof(initial));
		discharge = us;
		CHECK(dh_begin(&dev, 64));
		bool ok = dh_release(&dev);
		CHECK(ok == (us <= 3 * (DH_PERIOD_US / 2)));
		CHECK(dev.stop_ack && dev.emergency == !ok);
		if (!ok) {
			CHECK(!regmap[0x46] && !regmap[0x126] && !((regmap[0x4c]) & 128));
			dh_delay(DH_DRIVE_US);
			CHECK(dh_release(&dev));
		}
		CHECK(!dev.count && !dev.playing && !bad && !memcmp(regmap, initial, sizeof(initial)));
	}
	struct dh_pcm pcm = {0};
	int16_t block[256];
	memset(block, 0, sizeof(block));
	dh_pcm_push(&pcm, block, 256);
	CHECK(!pcm.used && !pcm.fraction);
	for (unsigned i = 0; i < 256; i++) block[i] = i & 1 ? -32768 : 32767;
	for (unsigned i = 0; i < 1000; i++) {
		dh_pcm_push(&pcm, block, 256);
		while (pcm.used) CHECK(dh_take(&pcm) == DH_LIMIT);
	}
	CHECK(pcm.periods == 256000000000ull / (DH_RATE * DH_DRIVE_US) && !pcm.dropped);
	for (unsigned i = 0; i < 60; ++i) dh_pcm_push(&pcm, block, 256);
	CHECK(pcm.used == DH_RING && pcm.dropped && dh_take(&pcm) == DH_LIMIT);
	struct dh_voice voices[2] = {0};
	unsigned used = 0;
	dh_note_voice(voices, &used, 2, 100000, false, true);
	dh_note_voice(voices, &used, 2, 105333, true, true);
	dh_note_voice(voices, &used, 2, 137333, true, false);
	CHECK(used == 1 && voices[0].active == 3 && voices[0].accepted == 1 &&
	    voices[0].unpowered == 1 && voices[0].resting == 1);
	dh_note_voice(voices, &used, 2, 169334, true, false);
	dh_note_voice(voices, &used, 2, 201335, true, false);
	CHECK(used == 2 && voices[1].first == 169334 && voices[1].last == 169334 && voices[1].active == 1);
	return 0;
}
