/* PJZ110: mutually exclusive RAM-boot trials. No MMIO or scheduler calls here. */
#ifndef DODGE_PERF_H
#define DODGE_PERF_H
#ifndef KERNEL
#include <stdbool.h>
#include <stdint.h>
#endif

enum {
	DODGE_BASELINE = 0,
	DODGE_FOREGROUND = 1,
	DODGE_SEVEN = 2,
	DODGE_ADMISSION = 3,
	DODGE_AB_PROBE = 4,
	DODGE_AB_LOAD = 5,
	DODGE_CEILING = 6,
	DODGE_PLACEMENT = 7,
	DODGE_CPU_OBSERVE = 8,
	DODGE_DRAW_SLOTS = 9,
	DODGE_AB_FLOOR = 10,
	DODGE_TARGET_BANDS = 11,
	DODGE_RETURN_WINDOW = 12,
	DODGE_IDLE_BIG = 13,
	DODGE_NATIVE_FIT = 14,
	/* 15 belongs to the SpringBoard-only switcher cache. */
	DODGE_PAGE_LEAD = 16,
	/* 17-20 are userland-only. */
	DODGE_PAGE_BURST = 21,
};

#ifdef __cplusplus
extern "C" {
#endif
unsigned dodge_perf_trial(void);
#ifdef __cplusplus
}
#endif

static inline bool
dodge_page_trial_enabled(unsigned trial)
{
	return trial == DODGE_PAGE_LEAD || trial == DODGE_PAGE_BURST;
}

/* R203: the free list fell from 4413 to 138 pages in 30 ms while
 * opening the Library. Compare 64/80 MiB against 128/160 MiB (room for
 * four native attachments). Only change the refill thresholds, after
 * computing both the normal privileged reserve and throttle limit. */
static inline bool
dodge_page_lead(unsigned trial, uint64_t physical, uint64_t usable, uint32_t page_size,
    uint32_t *minimum, uint32_t *target)
{
	if (!dodge_page_trial_enabled(trial) || physical != (16ull << 30) || usable <= (4ull << 30) ||
	    usable > (6ull << 30) || page_size != 16384 || !*minimum || *minimum >= *target ||
	    *target > 4000) return false;
	*minimum = trial == DODGE_PAGE_BURST ? 8192 : 4096;
	*target = trial == DODGE_PAGE_BURST ? 10240 : 5120;
	return true;
}

/* Shared by the compositor return policy and its optional miss path.
 * The boundary of every class fits even its smallest request under
 * the existing +25% kept-buffer rule. Sizes are in half MiB. */
static inline uint64_t
dodge_band_end(unsigned band)
{
	const uint8_t ends[] = {20, 25, 31, 38, 47, 58, 72};
	return band < 7 ? (uint64_t)ends[band] << 19 : 0;
}

static inline unsigned
dodge_target_band(uint64_t size)
{
	if (size < (8ull << 20)) return 7;
	for (unsigned i = 0; i < 7; i++) if (size <= dodge_band_end(i)) return i;
	return 7;
}

/* R160: increasing pairs of private scratch requests reached 21, 25,
 * 27 and 36 MiB during one Library transition. Only change a miss,
 * never the request, retirement checks, ledger or eligibility of a hit. */
static inline uint64_t
dodge_sweep_capacity(uint64_t request, uint64_t ordinary, uint64_t live, uint64_t budget)
{
	uint64_t end = dodge_band_end(dodge_target_band(request));
	if (budget < (320ull << 20) || !end || end <= ordinary || ordinary < request ||
	    end - request > request / 4 || live > (512ull << 20) - end) return ordinary;
	return end;
}

/* A 32–34 MiB miss can back the next full-size attachment. R171–173
 * repeatedly wired 37,470,208 or 37,650,432 bytes. Only promote within
 * this one class, with at most 1/8 padding and no speculative allocation
 * above the working-set guide. This never changes an existing match. */
static inline uint64_t
dodge_native_capacity(uint64_t request, uint64_t ordinary, uint64_t live, uint64_t budget)
{
	const uint64_t full = 36ull << 20;
	if (request < (32ull << 20) || ordinary < request || ordinary >= full ||
	    budget < (320ull << 20) || live > (512ull << 20) - full) return ordinary;
	return full;
}

/* R164/165: a dip below 1 GiB made the compositor throw away whole
 * groups of blur buffers. Phase out credit for *already retired* bytes
 * over the last 256 MiB, rather than at one page boundary. The normal
 * pressure limits still govern below 768 MiB. No credit on a miss. */
static inline uint64_t
dodge_return_window(uint64_t available, uint64_t retired)
{
	const uint64_t floor = 96ull << 20, start = 768ull << 20;
	if (available <= start || retired <= floor) return floor;
	uint64_t steps = retired >> 25;
	if (steps > 16) steps = 16;
	uint64_t weight = (available - start) >> 20;
	if (weight > 256) weight = 256;
	uint64_t budget = floor + (((steps + 4) * weight / 256) << 24);
	return budget < retired ? budget : retired;
}

/* Resolve the two physical domains from the loader's actual logical order.
 * A partially populated topology is not a placement candidate. */
static inline bool
dodge_prime_available(uint64_t primes, unsigned cores, uint32_t big_khz, uint32_t prime_khz,
    uint64_t touched, uint64_t now, uint64_t window, bool cool)
{
	return cores == 4 && !(primes & ~15ull) && __builtin_popcount((unsigned)primes) == 2 &&
	    cool && touched && now >= touched && now - touched < window &&
	    big_khz && prime_khz >= big_khz && prime_khz >= 2400000;
}

/* R154/R168: during long pulls the prime cluster was often at 1.4 or
 * 1.69 GHz while the big cluster stayed at 2.4 GHz. Only hint the latter
 * across a sustained >= 4:3 frequency inversion. Still defer to XNU for
 * final idle, priority, affinity and migration checks. */
static inline uint64_t
dodge_idle_big_mask(uint64_t primes, unsigned cores, uint32_t big_khz, uint32_t prime_khz,
    uint64_t touched, uint64_t now, uint64_t window, bool eligible)
{
	if (!eligible || cores != 4 || (primes & ~15ull) || __builtin_popcount((unsigned)primes) != 2 ||
	    !touched || now < touched || now - touched >= window || !prime_khz ||
	    big_khz < 2200000 || 3ull * big_khz < 4ull * prime_khz) return 0;
	return 15u ^ primes;
}

/* The logical CPU which exhausted a UI timeslice supplies a demand hint
 * for its physical domain only. A continuous drag cannot renew the burst. */
static inline uint32_t
dodge_foreground_level(uint32_t normal, uint32_t base, uint32_t limit,
    uint64_t now, uint64_t began, uint64_t expiry, uint64_t window, uint64_t tick,
    bool cool)
{
	if (cool && began && began <= now && now - began < window &&
	    expiry >= began && expiry <= now && now - expiry <= tick && limit > base)
		return limit;
	if (normal > base) normal = base;
	return normal < limit ? normal : limit;
}

/* Only adjust host admission. Hardware depth, publication order, completion
 * tests and all the buffers of already published work remain authoritative. */
static inline uint32_t
dodge_submit_depth(uint32_t depth, bool poster, bool single, uint64_t now,
    uint64_t compositor, uint64_t window)
{
	if (poster && single && depth == 4 && compositor && compositor <= now &&
	    now - compositor < window) return 3;
	return depth;
}
#endif
