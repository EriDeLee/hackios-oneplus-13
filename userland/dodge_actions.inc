/* One fixed action per command. The host checks the current page before
 * sending the next one. An ID names the request, not its visual result.
 * Normalized coordinates match timed_swipe; a tap uses layout points. */
static bool
action(const char *name, unsigned long long sequence, uint64_t deadline)
{
	static const struct {
		const char *name;
		unsigned id, x, y, to_x, to_y, ms, hold;
	} paths[] = {
		{"action-settings", 1, 136, 582, 0, 0, 70, 0},
		{"action-home", 2, 32768, 65100, 32768, 27000, 240, 0},
		{"action-switcher", 3, 32768, 65100, 32768, 34500, 280, 280},
		{"action-card-left", 4, 52000, 33200, 14000, 33200, 360, 0},
		{"action-card-right", 5, 14000, 33200, 52000, 33200, 360, 0},
		{"action-resume", 6, 180, 396, 0, 0, 70, 0},
		{"action-list-down", 7, 31457, 50800, 31457, 19200, 380, 0},
		{"action-list-up", 8, 31457, 19200, 31457, 50800, 380, 0},
		{"action-library", 9, 55705, 36044, 9830, 36044, 350, 0},
		{"action-groups-down", 10, 32768, 49000, 32768, 27000, 400, 0},
		{"action-groups-up", 11, 32768, 27000, 32768, 43000, 400, 0},
		{"action-control", 12, 58982, 328, 58982, 45875, 450, 0},
		{"action-notices", 13, 19661, 328, 19661, 49151, 450, 0},
		{"action-dismiss", 14, 32768, 65207, 32768, 29491, 250, 0},
		/* Let SpringBoard produce the feedback for a real icon menu.
		 * No motion samples while stationary, no menu command selected. */
		{"action-icon-menu", 15, 136, 582, 0, 0, 750, 0},
		{"action-switcher-hold", 16, 32768, 65100, 32768, 41800, 340, 650},
		{"action-switcher-ease", 17, 32768, 65100, 32768, 41800, 340, 650},
		{"action-switcher-short", 18, 32768, 65100, 32768, 49700, 480, 650},
		{"action-today", 19, 11000, 38000, 54500, 38000, 360, 0},
		{"action-leave-today", 20, 54500, 38000, 11000, 38000, 360, 0},
		{"action-groups-back", 21, 32768, 27000, 32768, 34000, 420, 0},
		{"action-camera", 22, 310, 276, 0, 0, 70, 0},
	};
	for (unsigned i = 0; i < sizeof(paths) / sizeof(paths[0]); i++) {
		if (strcmp(name, paths[i].name)) continue;
		if (paths[i].id == 22 && !camera_test) return false;
		uint64_t now = mach_absolute_time();
		if (now >= deadline || deadline - now < 2300000000ull * tb.denom / tb.numer ||
		    !still_requested(sequence)) return false;
		note("action-id", paths[i].id);
		if (paths[i].to_x) {
			if (!timed_path(paths[i].x, paths[i].y, paths[i].to_x, paths[i].to_y,
			    paths[i].ms, paths[i].hold, paths[i].id == 17 || paths[i].id == 18)) return false;
		} else {
			uint64_t start = mach_absolute_time();
			if (!press(paths[i].x, paths[i].y, paths[i].ms)) return false;
			uint64_t end = mach_absolute_time();
			uint64_t us = (end - start) * tb.numer / tb.denom / 1000;
			unsigned requested = paths[i].ms * 1000;
			if (us < requested || us > requested + 120000) return false;
			note("down-us", (unsigned)(start * tb.numer / tb.denom / 1000));
			note("up-us", (unsigned)(end * tb.numer / tb.denom / 1000));
			note("touch-worst-us", (unsigned)(us - requested));
		}
		/* No more input. Retain the release transition without creating
		 * another display link, or manufacturing a final transfer. */
		uint64_t until = mach_absolute_time() + 900000000ull * tb.denom / tb.numer;
		if (until >= deadline || mach_wait_until(until) != KERN_SUCCESS || !still_requested(sequence))
			return false;
		note("observed-us", (unsigned)(mach_absolute_time() * tb.numer / tb.denom / 1000));
		return true;
	}
	return false;
}
