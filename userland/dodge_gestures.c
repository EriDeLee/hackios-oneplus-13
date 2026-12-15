/* Opt-in PJZ110 RAM test. Fixed gestures only; no shell, file upload,
 * coordinate input, or persistent jobs in a normal helper. */
#include <errno.h>
#include <fcntl.h>
#include <mach/mach_time.h>
#include <AudioToolbox/AudioQueue.h>
#include <math.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/sysctl.h>
#include <sys/qos.h>
#include <unistd.h>
#include "annibale_input.h"

static int fd;
static bool speaker_test;
static bool pcm_after_failure;
static bool motion_test;
static bool camera_test;
static mach_timebase_info_data_t tb;

static void
note(const char *name, unsigned n)
{
	char text[100];
	snprintf(text, sizeof(text), "dodge-test: %s %u", name, n);
	sysctlbyname("kern.annibale.say", NULL, NULL, text, strlen(text) + 1);
}

static bool
send_one(uint32_t type, uint32_t finger, uint32_t x, uint32_t y)
{
	struct annibale_touch t = {.type = type, .finger = finger, .x = x, .y = y};
	ssize_t n;
	do n = write(fd, &t, sizeof(t)); while (n < 0 && errno == EINTR);
	return n == (ssize_t)sizeof(t);
}

static bool
button(unsigned key)
{
	if (!send_one(ANNIBALE_BUTTON_DOWN, key, 0, 0)) return false;
	usleep(75000);
	return send_one(ANNIBALE_BUTTON_UP, key, 0, 0);
}

/* Position samples are 0..65535. Keep an absolute cadence and release
 * the finger even when a motion event fails or the test runs late. */
static bool
swipe(int x0, int y0, int x1, int y1, unsigned samples)
{
	int x = x0, y = y0;
	if (!send_one(ANNIBALE_TOUCH_DOWN, 0, x, y)) return false;
	uint64_t began = mach_absolute_time();
	bool ok = true;
	for (unsigned i = 1; i <= samples; i++) {
		uint64_t due = began + (uint64_t)i * 4000000 * tb.denom / tb.numer;
		if (mach_wait_until(due) != KERN_SUCCESS) { ok = false; break; }
		x = x0 + (x1 - x0) * (int)i / (int)samples;
		y = y0 + (y1 - y0) * (int)i / (int)samples;
		if (!send_one(ANNIBALE_TOUCH_MOVE, 0, x, y)) { ok = false; break; }
	}
	return send_one(ANNIBALE_TOUCH_UP, 0, x, y) && ok;
}

static unsigned completed_buffers;
extern int dodge_media_session(int active);
extern unsigned dodge_media_level(void);
extern void dodge_media_wait(unsigned ms);

static void
playback_done(void *context, AudioQueueRef queue, AudioQueueBufferRef buffer)
{
	(void)context;
	(void)queue;
	(void)buffer;
	__atomic_add_fetch(&completed_buffers, 1, __ATOMIC_RELEASE);
}

static int16_t
sample(unsigned t, unsigned hz)
{
	double fade = t < 960 ? t / 960.0 : t > 47040 ? (48000 - t) / 960.0 : 1.0;
	return (int16_t)(800 * fade * sin(t * (2 * M_PI / 48000) * hz));
}

static bool
play_queue(void)
{
	/* Two seconds, left then right, at -32 dBFS. Send through the normal
	 * iOS mixer so that the volume buttons have an active media route. */
	AudioStreamBasicDescription fmt = {
		.mSampleRate = 48000, .mFormatID = kAudioFormatLinearPCM,
		.mFormatFlags = kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
		.mBytesPerPacket = 4, .mFramesPerPacket = 1, .mBytesPerFrame = 4,
		.mChannelsPerFrame = 2, .mBitsPerChannel = 16
	};
	AudioQueueRef queue = NULL;
	OSStatus status = AudioQueueNewOutput(&fmt, playback_done, NULL, NULL, NULL, 0, &queue);
	if (status) { note("audio-create", (unsigned)status); return false; }
	for (unsigned block = 0; block < 8 && !status; block++) {
		AudioQueueBufferRef buffer;
		status = AudioQueueAllocateBuffer(queue, 12000 * 4, &buffer);
		if (status) break;
		int16_t *samples = buffer->mAudioData;
		for (unsigned i = 0; i < 12000; i++) {
			unsigned t = (block % 4) * 12000 + i;
			int16_t v = sample(t, block < 4 ? 432 : 576);
			samples[2 * i] = block < 4 ? v : 0;
			samples[2 * i + 1] = block < 4 ? 0 : v;
		}
		buffer->mAudioDataByteSize = 12000 * 4;
		status = AudioQueueEnqueueBuffer(queue, buffer, 0, NULL);
	}
	if (!status) status = AudioQueueStart(queue, NULL);
	note("audio-start", (unsigned)status);
	bool ok = false;
	if (!status) {
		dodge_media_wait(500);
		unsigned before = dodge_media_level();
		note("level-before", before);
		bool lower = before >= 625;
		ok = before <= 10000 && button(lower ? ANNIBALE_BUTTON_VOLUME_DOWN : ANNIBALE_BUTTON_VOLUME_UP);
		dodge_media_wait(520);
		note("level-changed", dodge_media_level());
		if (ok) ok = button(lower ? ANNIBALE_BUTTON_VOLUME_UP : ANNIBALE_BUTTON_VOLUME_DOWN);
		dodge_media_wait(450);
		note("level-after", dodge_media_level());
		dodge_media_wait(650);
		unsigned complete = __atomic_load_n(&completed_buffers, __ATOMIC_ACQUIRE);
		note("audio-played", complete);
		status = AudioQueueStop(queue, true);
		ok = ok && complete == 8;
	}
	unsigned completed = __atomic_load_n(&completed_buffers, __ATOMIC_ACQUIRE);
	OSStatus disposed = AudioQueueDispose(queue, true);
	note("audio-buffers", completed);
	return ok && !status && !disposed && completed == 8;
}

static bool
playback(void)
{
	if (!speaker_test) return false;
	speaker_test = false;
	pcm_after_failure = true;
	int status = dodge_media_session(1);
	note("audio-session", (unsigned)status);
	if (status) return false;
	bool ok = play_queue();
	pcm_after_failure = !ok;
	return !dodge_media_session(0) && ok;
}

/* Only after the iOS test has failed, isolate the board path with one
 * short PCM stream through the same kernel gain, mute and speaker guard. */
static bool
pcm_check(void)
{
	if (!pcm_after_failure) return false;
	pcm_after_failure = false;
	int sink = open("/dev/annibale-audio", O_WRONLY);
	if (sink < 0) return false;
	int16_t frames[960 * 2];
	unsigned sent = 0;
	uint64_t start = mach_absolute_time();
	for (; sent < 50; sent++) {
		for (unsigned i = 0; i < 960; i++) {
			unsigned t = (sent % 25) * 960 + i;
			int16_t v = sample(2 * t, sent < 25 ? 216 : 288);
			frames[2 * i] = sent < 25 ? v : 0;
			frames[2 * i + 1] = sent < 25 ? 0 : v;
		}
		if (write(sink, frames, sizeof(frames)) != (ssize_t)sizeof(frames)) break;
		if (mach_wait_until(start + (uint64_t)(sent + 1) * 20000000 * tb.denom / tb.numer) != KERN_SUCCESS) break;
	}
	close(sink);
	note("pcm-periods", sent);
	return sent == 50;
}

static bool
press(unsigned x, unsigned y, unsigned ms)
{
	/* Fixed destinations in the 360 x 792 point PJZ110 RAM layout. */
	x = x * 65535u / 360u;
	y = y * 65535u / 792u;
	if (!send_one(ANNIBALE_TOUCH_DOWN, 0, x, y)) return false;
	bool ok = usleep(ms * 1000) == 0;
	return send_one(ANNIBALE_TOUCH_UP, 0, x, y) && ok;
}

static bool
tap(unsigned x, unsigned y)
{
	return press(x, y, 70);
}

/* Independent of the 4 ms continuous stress test. These normalized paths,
 * timings and 8 ms sample spacing match the K90 23G90 UI comparison.
 * Store actual input times, not the requested duration, on the same
 * absolute clock as the kernel's direct transfer completions. */
static bool
timed_path(unsigned x0, unsigned y0, unsigned x1, unsigned y1, unsigned ms, unsigned hold, bool brake)
{
	int x = (int)x0, y = (int)y0;
	uint64_t start = mach_absolute_time();
	if (!send_one(ANNIBALE_TOUCH_DOWN, 0, x, y)) return false;
	uint64_t worst = 0;
	bool ok = true;
	uint64_t total = (uint64_t)ms * 1000;
	for (uint64_t t = 8000; ; ) {
		if (t > total) t = total;
		uint64_t due = start + t * 1000 * tb.denom / tb.numer;
		if (mach_absolute_time() < due && mach_wait_until(due) != KERN_SUCCESS) { ok = false; break; }
		uint64_t elapsed = (mach_absolute_time() - start) * tb.numer / tb.denom / 1000;
		if (elapsed > t && elapsed - t > worst) worst = elapsed - t;
		if (worst > 120000) { ok = false; break; }
		/* Never replay a burst of obsolete moves after being descheduled. */
		uint64_t at = elapsed > t ? elapsed : t;
		if (at > total) at = total;
		/* R143's linear stroke stopped sending MOVE at full velocity.
		 * For the separate switcher trials decelerate while still in
		 * contact. Hold timing begins only at the true endpoint. */
		uint64_t progress = brake ? at * (2 * total - at) / total : at;
		x = (int)x0 + (int)(((int64_t)x1 - x0) * (int64_t)progress / (int64_t)total);
		y = (int)y0 + (int)(((int64_t)y1 - y0) * (int64_t)progress / (int64_t)total);
		if (!send_one(ANNIBALE_TOUCH_MOVE, 0, x, y)) { ok = false; break; }
		if (at == total) break;
		t = (at / 8000 + 1) * 8000;
	}
	uint64_t stopped = 0;
	if (ok && hold) {
		stopped = mach_absolute_time();
		uint64_t due = stopped + (uint64_t)hold * 1000000 * tb.denom / tb.numer;
		if (mach_wait_until(due) != KERN_SUCCESS) ok = false;
		total += (uint64_t)hold * 1000;
	}
	bool released = send_one(ANNIBALE_TOUCH_UP, 0, x, y);
	uint64_t end = mach_absolute_time();
	if (stopped) {
		uint64_t elapsed = (end - stopped) * tb.numer / tb.denom / 1000;
		uint64_t target = (uint64_t)hold * 1000;
		if (elapsed > target && elapsed - target > worst) worst = elapsed - target;
		note("drag-stop-us", (unsigned)(stopped * tb.numer / tb.denom / 1000));
	}
	note("down-us", (unsigned)(start * tb.numer / tb.denom / 1000));
	note("up-us", (unsigned)(end * tb.numer / tb.denom / 1000));
	note("touch-worst-us", (unsigned)worst);
	return ok && released && (end - start) * tb.numer / tb.denom / 1000 <= total + 120000;
}

static bool
timed_swipe(unsigned x0, unsigned y0, unsigned x1, unsigned y1, unsigned ms)
{
	return timed_path(x0, y0, x1, y1, ms, 0, false);
}

/* Long runs only: honor a host stop between contacts, never strand a
 * finger. Reject an unreadable mailbox rather than continuing blindly. */
static bool
still_requested(unsigned long long sequence)
{
	char line[160] = {0}, *end = NULL;
	size_t size = sizeof(line);
	if (sysctlbyname("kern.annibale.cmd", line, &size, NULL, 0) || size >= sizeof(line)) return false;
	return strtoull(line, &end, 10) == sequence && !strncmp(end, " dodge-test ", 12);
}

static bool
scene(const char *name, unsigned long long sequence, uint64_t deadline)
{
	bool extended = !strcmp(name, "desk-48") || !strcmp(name, "control-48") || !strcmp(name, "notices-48");
	bool desktop = !strcmp(name, "desk-six") || !strcmp(name, "desk-48");
	bool library = !strcmp(name, "library-six");
	bool cc = !strcmp(name, "control-eight") || !strcmp(name, "control-48");
	unsigned contacts = extended ? 48u : (desktop || library ? 6u : 8u);
	for (unsigned i = 0; i < contacts; i++) {
		if (extended && (mach_absolute_time() >= deadline || !still_requested(sequence))) return false;
		bool back = i & 1;
		bool ok;
		if (desktop) {
			ok = timed_swipe(back ? 9830 : 55705, 36044, back ? 55705 : 9830, 36044, 400);
		} else if (library) {
			ok = timed_swipe(32768, back ? 22937 : 51117, 32768, back ? 49151 : 16384, 450);
		} else if (back) {
			ok = timed_swipe(32768, 65207, 32768, 29491, 250);
		} else {
			unsigned x = cc ? 58982 : 19661;
			ok = timed_swipe(x, 328, x, cc ? 45875 : 49151, 450);
		}
		if (!ok) return false;
		unsigned idle = desktop || library ? 1200 : 800;
		if (mach_wait_until(mach_absolute_time() + (uint64_t)idle * 1000000ull * tb.denom / tb.numer)
		    != KERN_SUCCESS) return false;
	}
	return true;
}

static bool
glide(bool interior, bool sustained, unsigned long long sequence, uint64_t deadline)
{
	/* The legacy return crosses into Today View. For a separate control,
	 * move 28 extra samples into the page, then run exactly the same 40
	 * cycles there. The endurance run uses the unmodified boundary. */
	const unsigned y = 38000, count = sustained ? 150000 : 10000;
	const unsigned lead = interior ? 28 : 0;
	int x = 54500;
	uint64_t down = mach_absolute_time();
	if (sustained && (interior || down >= deadline ||
	    deadline - down < 601000000000ull * tb.denom / tb.numer)) return false;
	if (!send_one(ANNIBALE_TOUCH_DOWN, 0, x, y)) return false;
	uint64_t start = mach_absolute_time(), worst = 0;
	bool ok = true;
	for (unsigned i = 1; i <= count + lead; i++) {
		uint64_t due = start + (uint64_t)i * 4000000 * tb.denom / tb.numer;
		if (mach_wait_until(due) != KERN_SUCCESS) { ok = false; break; }
		uint64_t now = mach_absolute_time();
		uint64_t late = now > due ? (now - due) * tb.numer / tb.denom / 1000 : 0;
		if (late > worst) worst = late;
		if (worst > 120000) { ok = false; break; }
		int phase = i > lead ? (int)((i - lead) % 250) : 0;
		int delta = phase <= 125 ? phase : 250 - phase;
		x = 54500 - ((int)(i < lead ? i : lead) + delta) * 348;
		if (!send_one(ANNIBALE_TOUCH_MOVE, 0, x, y)) { ok = false; break; }
		/* A host stop cancels the endurance run even during contact. */
		if (sustained && i % 125 == 0 && (now >= deadline || !still_requested(sequence))) {
			ok = false;
			break;
		}
	}
	bool released = send_one(ANNIBALE_TOUCH_UP, 0, x, y);
	uint64_t up = mach_absolute_time();
	note("down-us", (unsigned)(down * tb.numer / tb.denom / 1000));
	note("up-us", (unsigned)(up * tb.numer / tb.denom / 1000));
	note("touch-worst-us", (unsigned)worst);
	return ok && released && (up - down) * tb.numer / tb.denom / 1000 <= (count + lead) * 4000ull + 120000;
}

#include "dodge_actions.inc"

static bool
run(const char *name, unsigned long long sequence, uint64_t deadline)
{
	if (motion_test && !strncmp(name, "action-", 7)) return action(name, sequence, deadline);
	if (!strcmp(name, "desk-six") || !strcmp(name, "library-six") ||
	    !strcmp(name, "control-eight") || !strcmp(name, "notices-eight") ||
	    !strcmp(name, "desk-48") || !strcmp(name, "control-48") || !strcmp(name, "notices-48"))
		return scene(name, sequence, deadline);
	if (!strcmp(name, "library-next")) return timed_swipe(55705, 36044, 9830, 36044, 250);
	if (!strcmp(name, "library-cancel")) return tap(326, 71);
	if (!strcmp(name, "edit-done")) return tap(321, 24);
	if (!strcmp(name, "wifi-row-one")) return tap(117, 427);
	if (!strcmp(name, "wifi-row-two")) return tap(117, 480);
	if (!strcmp(name, "glide")) return glide(false, false, sequence, deadline);
	if (!strcmp(name, "glide-inner")) return glide(true, false, sequence, deadline);
	if (!strcmp(name, "glide-600")) return glide(false, true, sequence, deadline);
	if (!strcmp(name, "settings")) return tap(136, 582);
	if (!strcmp(name, "wifi-pane")) return tap(120, 348);
	if (!strcmp(name, "bluetooth-pane")) return tap(120, 400);
	if (!strcmp(name, "playback")) return playback();
	if (!strcmp(name, "pcm-check")) return pcm_check();
	if (!strcmp(name, "back")) return tap(37, 60);
	if (!strcmp(name, "volume-down")) return button(ANNIBALE_BUTTON_VOLUME_DOWN);
	if (!strcmp(name, "volume-up")) return button(ANNIBALE_BUTTON_VOLUME_UP);
	if (!strcmp(name, "home")) return swipe(32768, 65100, 32768, 27000, 60);
	if (!strcmp(name, "left")) return swipe(54500, 38000, 11000, 38000, 75);
	if (!strcmp(name, "right")) return swipe(11000, 38000, 54500, 38000, 75);
	if (strcmp(name, "pages")) return false;
	/* 40 page transitions in 32s. No sleeps during each 500ms drag. */
	for (unsigned i = 0; i < 40; i++) {
		bool back = (i & 1) != 0;
		if (!swipe(back ? 11000 : 54500, 38000, back ? 54500 : 11000, 38000, 125)) return false;
		usleep(300000);
	}
	return true;
}

int
main(void)
{
	char args[1024] = {0};
	size_t size = sizeof(args);
	if (sysctlbyname("kern.bootargs", args, &size, NULL, 0) || size >= sizeof(args) ||
	    !strstr(args, "dodge_gestures=1") || !strstr(args, "dodge_ui_scale=4") ||
	    !strstr(args, "rootdev=md0") || strstr(args, "root_apfs=") || strstr(args, "ufs=")) return 0;
	speaker_test = strstr(args, "dodge_sound=1") && strstr(args, "batt_dsp=4");
	motion_test = strstr(args, "dodge_timing=1") != NULL;
	camera_test = strstr(args, " dodge_burst=9 ") && strstr(args, " cam=5 ") &&
	    strstr(args, " dodge_camera_mode=7 ") && strstr(args, " batt_dsp=4 ");
	if (mach_timebase_info(&tb) != KERN_SUCCESS || !tb.numer || !tb.denom || tb.denom > 1000000) return 0;
	/* iOS may reclaim an idle test job (R30: LONGIDLE_EXIT). All
	 * instances share the same boot-relative deadline. This limits only
	 * command intake, never the lifetime of the desktop. */
	uint64_t second = 1000000000ull * tb.denom / tb.numer;
	uint64_t deadline = 1200 * second;
	uint64_t now = mach_absolute_time();
	if (!second || now >= deadline) return 0;
	fd = open(ANNIBALE_TOUCH_DEVICE, O_WRONLY);
	if (fd < 0) return 1;
	unsigned long long last = 0;
	/* The command mailbox survives a process restart. Never replay a
	 * request that predates this instance, including a partial swipe run. */
	char existing[160] = {0};
	size = sizeof(existing);
	if (sysctlbyname("kern.annibale.cmd", existing, &size, NULL, 0) || size >= sizeof(existing)) {
		close(fd);
		return 1;
	}
	char *end = NULL;
	last = strtoull(existing, &end, 10);
	if (last && !strcmp(end, " dodge-test done")) {
		close(fd);
		return 0;
	}
	note("window-left", (unsigned)((deadline - now) / second));
	note("ready", 1);
	for (;;) {
		char line[160] = {0}, *end = NULL;
		size = sizeof(line);
		usleep(100000);
		if (mach_absolute_time() >= deadline) break;
		if (sysctlbyname("kern.annibale.cmd", line, &size, NULL, 0) || size >= sizeof(line)) continue;
		unsigned long long seq = strtoull(line, &end, 10);
		if (!seq || seq == last) continue;
		last = seq;
		if (strncmp(end, " dodge-test ", 12)) continue;
		const char *name = end + 12;
		if (!strcmp(name, "done")) break;
		note("begin", (unsigned)seq);
		(void)pthread_set_qos_class_self_np(QOS_CLASS_USER_INTERACTIVE, 0);
		bool ok = run(name, seq, deadline);
		(void)pthread_set_qos_class_self_np(QOS_CLASS_DEFAULT, 0);
		note(ok ? "complete" : "failed", (unsigned)seq);
	}
	close(fd);
	note("closed", 0);
	return 0;
}
