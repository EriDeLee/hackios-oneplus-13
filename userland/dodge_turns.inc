/* Use sb_metal_experiment.m's two observer orders around Core Animation.
 * This brackets a run-loop phase, not proof that a surface was submitted.
 * Only the diagnostic SpringBoard and Settings processes register these
 * observers. There is no timer or extra display link. */
#include <limits.h>
#include <mach/mach_time.h>
#include <pthread.h>

struct dodge_turn {
	uint64_t woke, before, bar;
	unsigned layouts;
};
static struct dodge_turn active_turn;
static mach_timebase_info_data_t turn_clock;
static dispatch_queue_t turn_writer;
static unsigned turn_role, turn_queued, turn_depth;

static inline uint64_t
turn_us(void)
{
	return mach_absolute_time() * turn_clock.numer / turn_clock.denom / 1000;
}

static void
report_turn(struct dodge_turn t, uint64_t done)
{
	static uint64_t second;
	static unsigned serial, sent, skipped;
	if (done >= 1200000000ull || serial >= 2048 || !t.woke ||
	    t.before < t.woke || done < t.before || t.bar > done - t.woke) return;
	if (done - t.woke < 8000 && t.bar < 1000) return;
	if (done / 1000000 != second) {
		second = done / 1000000;
		sent = 0;
	}
	if (sent >= 16 || __atomic_load_n(&turn_queued, __ATOMIC_RELAXED) >= 8) {
		skipped++;
		return;
	}
	sent++;
	unsigned seq = ++serial, omitted = skipped;
	skipped = 0;
	__atomic_add_fetch(&turn_queued, 1u, __ATOMIC_RELAXED);
	dispatch_async(turn_writer, ^{
		char line[176];
		int n = snprintf(line, sizeof(line), "dodge: producer v1 %u %u %llu %llu %llu %u %llu %u",
		    turn_role, seq, (unsigned long long)t.woke, (unsigned long long)t.before,
		    (unsigned long long)done, t.layouts, (unsigned long long)t.bar, omitted);
		if (n > 0 && (size_t)n < sizeof(line))
			sysctlbyname("kern.annibale.say", NULL, NULL, line, (size_t)n + 1);
		__atomic_sub_fetch(&turn_queued, 1u, __ATOMIC_RELAXED);
	});
}

static void
turn_event(CFRunLoopObserverRef observer, CFRunLoopActivity activity, void *after)
{
	(void)observer;
	/* An inner run loop can interrupt the bracket. Lose the outer
	 * observation instead of counting time spent in the inner one. */
	if (activity == kCFRunLoopEntry || activity == kCFRunLoopExit) {
		active_turn = (struct dodge_turn){0};
	} else if (activity == kCFRunLoopAfterWaiting) {
		active_turn = (struct dodge_turn){.woke = turn_us()};
	} else if (active_turn.woke && !after) {
		active_turn.before = turn_us();
	} else if (active_turn.woke) {
		struct dodge_turn sample = active_turn;
		active_turn = (struct dodge_turn){0};
		report_turn(sample, turn_us());
	}
}

static void
install_turn_observers(void)
{
	if (mach_timebase_info(&turn_clock) != KERN_SUCCESS || !turn_clock.numer || !turn_clock.denom) return;
	CFRunLoopObserverContext after = {.info = &active_turn};
	CFRunLoopObserverRef observers[] = {
	    CFRunLoopObserverCreate(NULL, kCFRunLoopEntry | kCFRunLoopExit | kCFRunLoopAfterWaiting,
	        true, LONG_MIN, turn_event, NULL),
	    CFRunLoopObserverCreate(NULL, kCFRunLoopBeforeWaiting, true, 1999999, turn_event, NULL),
	    CFRunLoopObserverCreate(NULL, kCFRunLoopBeforeWaiting, true, 2000001, turn_event, &after),
	};
	if (observers[0] && observers[1] && observers[2]) {
		turn_writer = dispatch_queue_create("dodge.turns", DISPATCH_QUEUE_SERIAL);
		if (turn_writer) {
			for (unsigned i = 0; i < 3; i++)
				CFRunLoopAddObserver(CFRunLoopGetMain(), observers[i], kCFRunLoopCommonModes);
			note_once(TurnReady, "main loop timing ready");
		}
	}
	for (unsigned i = 0; i < 3; i++) if (observers[i]) CFRelease(observers[i]);
}

static void
timed_bar_layout(unsigned slot, UIView *bar, SEL cmd)
{
	if (!turn_role || !pthread_main_np() || !active_turn.woke || turn_depth) {
		layout_bar(slot, bar, cmd);
		return;
	}
	uint64_t woke = active_turn.woke, start = turn_us();
	turn_depth++;
	layout_bar(slot, bar, cmd);
	turn_depth--;
	if (active_turn.woke == woke) {
		active_turn.layouts++;
		active_turn.bar += turn_us() - start;
	}
}
