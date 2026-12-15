/* Gen8.0.1, speed bin 232. The table is in KB/s per channel. The .402
 * KGSL runtime AB field represents aggregate MB/s across four channels. */
#ifndef DODGE_BANDWIDTH_H
#define DODGE_BANDWIDTH_H
#ifndef KERNEL
#include <stdbool.h>
#include <stdint.h>
#endif

struct dodge_ab_reply {
	uint32_t value, error;
	bool seen;
};

/* Only for GET_VALUE(122,0), after the normal queue and echoed-header checks.
 * A well-formed negative reply is distinct from corrupt or missing transport. */
static inline bool
dodge_ab_ack(struct dodge_ab_reply *reply, uint32_t request, const uint32_t *msg, int words)
{
	if (!reply || reply->seen || words != 4 || (request & 0xfffffu) != 0x030cu ||
	    (msg[0] & 0xfffffu) != 0x1040cu || (msg[1] & ~(1u << 19)) != request)
		return false;
	reply->value = msg[2];
	reply->error = msg[3];
	reply->seen = true;
	return true;
}

static inline bool
dodge_ab_supported(const struct dodge_ab_reply *reply)
{
	return reply->seen && reply->value == 1 && !reply->error;
}

struct dodge_activity {
	uint64_t span, active;
	uint32_t samples, rejected;
	uint32_t empty, one_tick, longer;
};

/* HFI 2.7.1 TS_RETIRE, 15 words. Reject bogus activity independently of
 * the existing SOP/EOP accounting. Neither value is a DDR byte counter. */
static inline void
dodge_activity_add(struct dodge_activity *a, const uint32_t *msg)
{
	uint64_t sop = msg[6] | ((uint64_t)msg[7] << 32);
	uint64_t eop = msg[8] | ((uint64_t)msg[9] << 32);
	uint64_t active = msg[12] | ((uint64_t)msg[13] << 32);
	if (msg[1] != 1 || eop <= sop ||
	    eop - sop > 0xffffffffull || a->span > 0xffffffffull - (eop - sop)) {
		a->rejected++;
		return;
	}
	if (!active || active > eop - sop) {
		a->rejected++;
		if (!active) a->empty++;
		else if (active == eop - sop + 1) a->one_tick++;
		else a->longer++;
		return;
	}
	a->span += eop - sop;
	a->active += active;
	a->samples++;
}

static inline uint32_t
dodge_activity_permille(const struct dodge_activity *a, uint64_t elapsed_ns)
{
	if (!elapsed_ns || !a->samples || a->rejected || a->active > a->span ||
	    a->span > 0xffffffffull) return 0;
	/* 19.2 MHz. A retirement can straddle the observation edge. */
	uint64_t load = a->active * 10000000ull / 192 / elapsed_ns;
	return load > 1000 ? 1000 : (uint32_t)load;
}

/* Count only verified work, without extrapolating, in the separate
 * partial-window trial. R135 had 364 windows with at least one rejection.
 * A wrong context, broken timestamp, overflow, or a larger discrepancy
 * still rejects the whole window. A rejected job contributes zero ticks. */
static inline uint32_t
dodge_activity_floor(const struct dodge_activity *a, uint64_t elapsed_ns)
{
	if (!a->rejected) return dodge_activity_permille(a, elapsed_ns);
	if (a->rejected > a->samples / 4 || a->longer ||
	    (uint64_t)a->empty + a->one_tick != a->rejected) return 0;
	struct dodge_activity valid = *a;
	valid.rejected = 0;
	return dodge_activity_permille(&valid, elapsed_ns);
}

static inline uint32_t
dodge_ab_word(const uint32_t *table, unsigned count, unsigned bus, unsigned load)
{
	if (count != 12 || !bus || bus >= count || load > 1000 ||
	    table[11] != 18597656u || !table[bus] || table[bus] > table[11]) return bus;
	/* Quantize the load proxy in eighths to avoid resending a slightly
	 * different vote on every sample. Never exceed this OPP's peak.
	 * Without usable activity use KGSL's default (25% of per-channel IB). */
	uint32_t peak = table[bus], maximum = table[11] * 4u;
	uint32_t steps = (load + 124u) / 125u;
	uint32_t mbps = steps ? peak * steps / 2000u : peak / 4000u;
	uint32_t ab = mbps >= maximum / 1000u ? 0xfffeu :
	    (uint32_t)((uint64_t)mbps * 65536000ull / maximum);
	if (mbps && !ab) ab = 1;
	return (ab << 16) | 0x100u | bus;
}
#endif
