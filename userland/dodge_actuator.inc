/* Only the explicit PJZ110 iOS trial publishes the PCM node. It can
 * appear after the audio server's first buffer. Do not queue or replay
 * any earlier samples when a later open succeeds. */
#include <sys/sysctl.h>
static UInt64 dodge_retry_ticks, dodge_probe_at;
static unsigned dodge_reopens, dodge_muted, dodge_missing, dodge_short, dodge_quiet, dodge_sent;

static void
dodge_actuator_init(void)
{
	char args[1024] = {0};
	size_t length = sizeof(args);
	if (sysctlbyname("kern.bootargs", args, &length, NULL, 0)) return;
	args[sizeof(args) - 1] = 0;
	const char *key = "dodge_haptic=3";
	const char *p = strstr(args, key);
	if (p && (p == args || p[-1] == ' ') && (!p[strlen(key)] || p[strlen(key)] == ' '))
		dodge_retry_ticks = (UInt64)(ticks_per_frame * (ANNIBALE_AUDIO_RATE / 4));
}

/* Only the actuator I/O thread touches the retry deadline. Missing nodes
 * on other boots keep the HAL's single open. No periodic wakeups. */
static bool
dodge_actuator_retry(int fd, bool muted, int peak)
{
	if (fd != -2 || !dodge_retry_ticks || muted || peak <= 256 ||
	    mach_absolute_time() < dodge_probe_at) return false;
	__atomic_fetch_add(&dodge_reopens, 1u, __ATOMIC_RELAXED);
	return true;
}

/* Cumulative callback counts, reported when the last HAL client stops.
 * Separate nonzero input below the motor threshold from a refused write.
 * No formatting, logging or PCM retention on the trial's audio callback. */
static void
dodge_actuator_report(void)
{
	if (!dodge_retry_ticks) return;
	say("dodge: actuator path v1 %llu %u %u %u %u %u %u\n",
	    (unsigned long long)mach_absolute_time(),
	    __atomic_load_n(&dodge_reopens, __ATOMIC_RELAXED),
	    __atomic_load_n(&dodge_muted, __ATOMIC_RELAXED),
	    __atomic_load_n(&dodge_missing, __ATOMIC_RELAXED),
	    __atomic_load_n(&dodge_short, __ATOMIC_RELAXED),
	    __atomic_load_n(&dodge_quiet, __ATOMIC_RELAXED),
	    __atomic_load_n(&dodge_sent, __ATOMIC_RELAXED));
}
