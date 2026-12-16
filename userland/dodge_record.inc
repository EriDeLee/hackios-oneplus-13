/* Backboardd only, diagnostic boots. No buffer pointers or references
 * in TLS. Another buffer on this thread invalidates the older sample;
 * a commit on a different thread cannot claim it. Count only outer
 * calls so a texture allocating a buffer never charges the same time twice. */
#include <mach/mach.h>
#include <pthread.h>
enum dodge_api {
	DG_PRIVATE, DG_SURFACE, DG_BUFFER, DG_PIPE, DG_ENCODER, DG_DRAW,
	DG_RELEASE, DG_PURGE, DG_UPLOAD, DG_COUNT
};
struct dodge_texture_time {
	uint64_t begin, end, allocated;
	unsigned width, height, format, usage, private_fp16;
};
struct dodge_record {
	uint64_t serial, cpu, ticks[DG_COUNT];
	uint32_t count[DG_COUNT];
	uint64_t native_ticks, keyed_ticks;
	unsigned native_count, keyed_count, replayed;
	unsigned slow;
	struct dodge_texture_time texture[16];
	bool inside;
};
struct dodge_scope {
	uint64_t serial, start;
	enum dodge_api api;
};
static _Thread_local struct dodge_record dodge_current;
static uint64_t rw_ticks_us(uint64_t ticks);

/* Calls inside another measured API already belong to that API. Count
 * only standalone lookups on the thread making this command buffer. */
static uint64_t
dodge_front_charge(uint64_t ticks, bool keyed, bool hit)
{
	if (!dodge_current.serial || dodge_current.inside) return 0;
	if (hit) {
		dodge_current.replayed++;
	} else {
		dodge_current.native_count++;
		dodge_current.native_ticks += ticks;
		if (keyed) {
			dodge_current.keyed_count++;
			dodge_current.keyed_ticks += ticks;
		}
	}
	return dodge_current.serial;
}

static uint64_t
dodge_thread_us(void)
{
	thread_basic_info_data_t t;
	mach_msg_type_number_t count = THREAD_BASIC_INFO_COUNT;
	if (thread_info(pthread_mach_thread_np(pthread_self()), THREAD_BASIC_INFO,
	    (thread_info_t)&t, &count) != KERN_SUCCESS || count != THREAD_BASIC_INFO_COUNT ||
	    t.user_time.seconds < 0 || t.system_time.seconds < 0 ||
	    t.user_time.microseconds < 0 || t.system_time.microseconds < 0) return 0;
	return (t.user_time.seconds + (uint64_t)t.system_time.seconds) * 1000000ull +
	    t.user_time.microseconds + t.system_time.microseconds;
}

static inline uint64_t
dodge_record_begin(void)
{
	static uint64_t next;
	dodge_current = (struct dodge_record){
		.serial = __atomic_add_fetch(&next, 1, __ATOMIC_RELAXED), .cpu = dodge_thread_us()
	};
	return dodge_current.serial;
}

static inline struct dodge_scope
dodge_call_begin(enum dodge_api api)
{
	if (!dodge_commit_clock || !dodge_current.serial || dodge_current.inside) return (struct dodge_scope){0};
	dodge_current.inside = true;
	return (struct dodge_scope){ dodge_current.serial, mach_absolute_time(), api };
}

static inline void
dodge_call_end(struct dodge_scope *s)
{
	if (!s->serial || s->serial != dodge_current.serial) return;
	uint64_t end = mach_absolute_time();
	dodge_current.inside = false;
	if (end < s->start) {
		dodge_current.serial = 0;
		return;
	}
	dodge_current.ticks[s->api] += end - s->start;
	dodge_current.count[s->api]++;
}

#define DODGE_RECORD_CALL(op) \
	struct dodge_scope dodge_scope __attribute__((unused, cleanup(dodge_call_end))) = dodge_call_begin(op)

/* Keep intervals of successful AIR allocations only. Include the actual
 * size returned by the driver: a deferred layout has no resident BO yet.
 * Delay console output until after the matching outer commit. */
static void
dodge_record_texture(const struct dodge_scope *scope, uint64_t begin,
    const struct rwa_texture_shape *shape, bool private_fp16, struct rwa_texture *texture)
{
	uint64_t end = mach_absolute_time();
	if (!texture || !begin || begin >= end || scope->serial != dodge_current.serial ||
	    rw_ticks_us(end - begin) < 1000 || !mesa.dodge_allocated) return;
	unsigned n = dodge_current.slow++;
	if (n >= sizeof(dodge_current.texture) / sizeof(dodge_current.texture[0])) return;
	dodge_current.texture[n] = (struct dodge_texture_time){
		begin, end, mesa.dodge_allocated(NULL, texture),
		shape->width, shape->height, shape->pixel_format, shape->usage, private_fp16
	};
}

static inline bool
dodge_record_end(uint64_t serial, struct dodge_record *out)
{
	if (!serial || serial != dodge_current.serial) return false;
	/* Consume the TLS slot even on an interrupted call. The completed
	 * sample still needs the same serial as its native function keys. */
	dodge_current.serial = 0;
	if (dodge_current.inside) return false;
	*out = dodge_current;
	out->serial = serial;
	uint64_t cpu = dodge_thread_us();
	out->cpu = out->cpu && cpu >= out->cpu ? cpu - out->cpu : 0;
	return true;
}

static void
dodge_record_log(const struct dodge_record *r, unsigned commit, uint64_t begin, uint64_t end)
{
	if (!begin || begin >= end) return;
	char line[224];
	int n = snprintf(line, sizeof(line), "dodge: record v1 %u %llu %llu %llu", commit,
	    (unsigned long long)begin, (unsigned long long)end, (unsigned long long)r->cpu);
	uint64_t left = end - begin;
	for (unsigned i = 0; i < DG_COUNT; ++i) {
		if (n <= 0 || (size_t)n >= sizeof(line) || r->ticks[i] > left) return;
		left -= r->ticks[i];
		int wrote = snprintf(line + n, sizeof(line) - (size_t)n, " %u %llu", r->count[i],
		    (unsigned long long)r->ticks[i]);
		if (wrote <= 0) return;
		n += wrote;
	}
	if (n > 0 && (size_t)n < sizeof(line)) rw_print("%s\n", line);
	if ((r->native_count || r->replayed) && r->native_ticks <= left)
		rw_print("dodge: front time v1 %u %llu %llu %u %llu %u %llu %u\n", commit,
		    (unsigned long long)dodge_front_epoch, (unsigned long long)r->serial,
		    r->native_count, (unsigned long long)r->native_ticks,
		    r->keyed_count, (unsigned long long)r->keyed_ticks, r->replayed);
	uint64_t tid = 0;
	if (!r->slow || pthread_threadid_np(NULL, &tid) || !tid) return;
	for (unsigned i = 0; i < r->slow && i < sizeof(r->texture) / sizeof(r->texture[0]); ++i) {
		const struct dodge_texture_time *t = &r->texture[i];
		rw_print("dodge: texture v1 %u %llu %u %u %llu %llu %u %u %u %u %u %llu\n",
		    commit, (unsigned long long)tid, i + 1, r->slow, (unsigned long long)t->begin,
		    (unsigned long long)t->end, t->width, t->height, t->format, t->usage,
		    t->private_fp16, (unsigned long long)t->allocated);
	}
}
