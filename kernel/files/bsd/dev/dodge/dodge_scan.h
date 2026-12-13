/* Peach scan policy. Only the station worker owns this history. An
 * explicit passive, timed or directed request must still reach firmware. */
#ifndef DODGE_SCAN_H
#define DODGE_SCAN_H

struct dodge_scan_history {
	uint64_t seen[200];
	uint64_t last_list;
};

static inline unsigned
dodge_scan_channel(unsigned mhz)
{
	if (mhz == 2484) return 14;
	if (mhz >= 2412 && mhz <= 2472 && (mhz - 2407) % 5 == 0) return (mhz - 2407) / 5;
	if (mhz >= 5180 && mhz <= 5900 && mhz % 5 == 0) return (mhz - 5000) / 5;
	/* The Apple80211 channel ABI has no 6 GHz mapping and the current
	 * station cannot join networks requiring protected management frames. */
	return 0;
}

static inline bool
dodge_scan_fresh(uint64_t now, uint64_t then, unsigned seconds)
{
	return then != 0 && now >= then && now - then < seconds * 1000000000ull;
}

enum dodge_scan_action { DODGE_SKIP, DODGE_REUSE, DODGE_VISIT };

static inline enum dodge_scan_action
dodge_scan_action(const struct dodge_scan_history *history, unsigned mhz, bool radar,
    bool ordinary, bool broad, bool joined, uint64_t joined_at, bool have_results, uint64_t now)
{
	unsigned index = dodge_scan_channel(mhz);
	if (!index) return DODGE_SKIP;
	if (!ordinary) return DODGE_VISIT;
	/* Do not take the radio away from a fresh association while configd
	 * is trying to acquire an address. Cached results retain their age. */
	if (have_results && joined && dodge_scan_fresh(now, joined_at, 6)) return DODGE_REUSE;
	if (have_results && dodge_scan_fresh(now, history->seen[index], joined ? 6 : 2))
		return DODGE_REUSE;
	/* First list: common non-radar channels. The next general refresh
	 * includes the remaining channels at their original passive dwell. */
	if (broad && radar) {
		if (!history->last_list || (have_results && dodge_scan_fresh(now, history->last_list, 2)))
			return DODGE_SKIP;
		if (have_results && dodge_scan_fresh(now, history->seen[index], 20)) return DODGE_REUSE;
	}
	return DODGE_VISIT;
}

#endif
