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
};

#ifdef __cplusplus
extern "C" {
#endif
unsigned dodge_perf_trial(void);
#ifdef __cplusplus
}
#endif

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
