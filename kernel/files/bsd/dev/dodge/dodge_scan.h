/* The station worker owns list scheduling. `started` is shared with
 * reception under the radio lock. Explicit requests still reach firmware. */
#ifndef DODGE_SCAN_H
#define DODGE_SCAN_H

struct dodge_scan_history {
	uint64_t seen[200];
	uint64_t last_list, started;
	bool remainder, filling;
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

/* Settings on 23G90 asks separately for the entire 2.4 and 5 GHz
 * bands. Count enabled *radio* channels, not the length of the caller's
 * list: duplicates, disabled entries and country changes are possible. */
struct dodge_scan_band {
	unsigned enabled, included, fast, enabled_24;
};

static inline void
dodge_scan_note(struct dodge_scan_band *band, unsigned mhz, bool wanted, bool slow)
{
	if (!dodge_scan_channel(mhz)) return;
	if (mhz < 5000) {
		band->enabled_24++;
		return;
	}
	band->enabled++;
	band->included += wanted;
	band->fast += !slow;
}

static inline bool
dodge_scan_whole_band(const struct dodge_scan_band *band)
{
	return band->fast && band->included == band->enabled;
}

/* The first ordinary 2.4 GHz list sometimes receives an aborted completion
 * after 142–160 ms while the firmware processes 11d. Never repeat an
 * explicit subset, a directed scan, a connected scan or a later sweep. */
static inline bool
dodge_scan_cold_24(const struct dodge_scan_band *band, unsigned selected,
    bool ordinary, bool joined, uint64_t previous_start)
{
	return ordinary && !joined && !previous_start && !band->included &&
	    selected && selected == band->enabled_24;
}

enum dodge_scan_action { DODGE_SKIP, DODGE_REUSE, DODGE_VISIT };

static inline enum dodge_scan_action
dodge_scan_action(const struct dodge_scan_history *history, unsigned mhz, bool slow,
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
	/* Only full-band lists may defer slow 5 GHz channels. Narrow requests
	 * and the empty-band fallback keep the original listening times. */
	if (broad && slow && mhz >= 5000) {
		if (have_results && dodge_scan_fresh(now, history->seen[index], 20)) return DODGE_REUSE;
		if (!history->last_list || (have_results && dodge_scan_fresh(now, history->last_list, 2)))
			return DODGE_SKIP;
		/* Refresh previously covered channels after publishing the fast
		 * list. If that work was interrupted, force a foreground visit on
		 * the next refresh instead of indefinitely postponing discovery. */
		if (!joined && have_results && history->seen[index] &&
		    dodge_scan_fresh(now, history->seen[index], 40)) return DODGE_SKIP;
	}
	return DODGE_VISIT;
}

#endif
