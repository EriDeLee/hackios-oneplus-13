/* Check the producer side of the key -> command link on a native Mach thread. */
#include <assert.h>
#include <mach/mach_time.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

static bool dodge_commit_clock = true;
static uint64_t dodge_front_epoch = 1234;
static uint64_t rw_ticks_us(uint64_t ticks) { return ticks / 24; }
#define rw_print printf
struct rwa_texture;
struct rwa_texture_shape { unsigned width, height, pixel_format, usage; };
static struct { uint64_t (*dodge_allocated)(void *, struct rwa_texture *); } mesa;
#include "../userland/dodge_record.inc"

int main(void)
{
	struct dodge_record result;
	uint64_t stale = dodge_record_begin();
	uint64_t key = dodge_front_charge(24000, true, false);
	assert(key == stale && key);
	uint64_t active = dodge_record_begin();
	assert(active && active != stale);
	assert(!dodge_record_end(stale, &result));
	key = dodge_front_charge(48000, true, false);
	struct dodge_scope scope = dodge_call_begin(DG_PRIVATE);
	assert(!dodge_front_charge(1000, false, false));
	dodge_record_texture(&scope, 0, NULL, false, NULL);
	dodge_call_end(&scope);
	assert(dodge_record_end(active, &result));
	assert(result.serial == key && key == active && result.keyed_count == 1 &&
	    result.native_ticks == 48000 && result.keyed_ticks == result.native_ticks);
	assert(!dodge_record_end(active, &result) && !dodge_front_charge(1, true, false));
	dodge_record_log(&result, 7, 24000, 72000 + result.ticks[DG_PRIVATE]);
	active = dodge_record_begin();
	scope = dodge_call_begin(DG_DRAW);
	assert(!dodge_record_end(active, &result));
	dodge_call_end(&scope);
	assert(!dodge_record_end(active, &result));
	return 0;
}
