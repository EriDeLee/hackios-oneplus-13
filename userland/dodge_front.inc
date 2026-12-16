/* An optional index into backboardd's existing, verified ANNHARV1
 * records. The index contains digests, sizes and stages, never shader
 * bytes. It is built on the normal Metal replay thread. Only an immutable
 * complete table is visible to lookups. No wait on a cold/missing entry. */
#define DODGE_FRONT_MAX 128u
#define DODGE_FRONT_BYTES (1u << 20)
#define DODGE_FRONT_PATH "/annibale/share/dodge-compositor-air-v1"

struct dodge_front_row {
	uint8_t lookup[32], pipeline[32], digest[32];
	uint32_t stage, bytes;
};
struct dodge_front_header {
	char magic[8];
	uint32_t length, count;
	uint8_t seed[32], rows[32];
};
_Static_assert(sizeof(struct dodge_front_header) == 80 && sizeof(struct dodge_front_row) == 104,
    "compositor specialization index ABI");

struct dodge_front_build {
	unsigned count;
	NSMutableDictionary *entries;
	struct dodge_front_row rows[DODGE_FRONT_MAX];
};
static void *dodge_front_table;

static struct dodge_front_build *
dodge_front_parse(NSData *index, const void *seed, size_t available)
{
	struct dodge_front_header h;
	if (!seed || index.length < sizeof(h)) return NULL;
	[index getBytes:&h length:sizeof(h)];
	if (memcmp(h.magic, "DGFRONT1", 8) || !h.count || h.count > DODGE_FRONT_MAX ||
	    h.length < 16 || h.length > (16u << 20) || h.length > available ||
	    index.length != sizeof(h) + h.count * sizeof(struct dodge_front_row)) return NULL;
	/* A successful pipeline build may already have appended a record.
	 * Match the entire packaged prefix, excluding any new tail. */
	uint8_t sum[32];
	CC_SHA256(seed, h.length, sum);
	if (memcmp(sum, h.seed, sizeof(sum))) return NULL;
	const uint8_t *rows = (const uint8_t *)index.bytes + sizeof(h);
	CC_SHA256(rows, (CC_LONG)(index.length - sizeof(h)), sum);
	if (memcmp(sum, h.rows, sizeof(sum))) return NULL;
	struct dodge_front_build *b = calloc(1, sizeof(*b));
	if (!b) return NULL;
	b->count = h.count;
	memcpy(b->rows, rows, index.length - sizeof(h));
	unsigned left = DODGE_FRONT_BYTES;
	for (unsigned i = 0; i < b->count; ++i) {
		const struct dodge_front_row *r = &b->rows[i];
		if ((r->stage != 1 && r->stage != 2) || r->bytes < 4 || r->bytes > left ||
		    (i && memcmp(b->rows[i - 1].lookup, r->lookup, 32) >= 0)) {
			free(b);
			return NULL;
		}
		left -= r->bytes;
	}
	b->entries = [[NSMutableDictionary alloc] initWithCapacity:h.count];
	if (!b->entries) { free(b); return NULL; }
	return b;
}

/* Called only after rw_harvest_parse verified FNV and rw_pipe_key_bytes
 * reproduced the full pipeline identity. Never borrow the worker's bytes. */
static void
dodge_front_add(struct dodge_front_build *b, const uint8_t pipeline[32], unsigned stage,
    const char *name, const void *bytes, size_t length)
{
	if (!name || !*name || !bytes || length < 4 || length > DODGE_FRONT_BYTES) return;
	for (unsigned i = 0; i < b->count; ++i) {
		const struct dodge_front_row *r = &b->rows[i];
		if (r->stage != stage || r->bytes != length || memcmp(r->pipeline, pipeline, 32)) continue;
		uint8_t sum[32];
		CC_SHA256(bytes, (CC_LONG)length, sum);
		if (memcmp(r->digest, sum, 32)) continue;
		@autoreleasepool {
			char hex[65];
			dodge_air_hex(hex, r->lookup);
			NSString *label = [NSString stringWithUTF8String:name];
			NSString *key = [NSString stringWithUTF8String:hex];
			NSData *data = [NSData dataWithBytes:bytes length:length];
			if (label && key && data) [b->entries setObject:@[label, @(stage), data] forKey:key];
		}
	}
}

static unsigned
dodge_front_publish(struct dodge_front_build *b)
{
	if (!b) return 0;
	unsigned n = 0;
	if (b->entries.count == b->count) {
		NSDictionary *table = [b->entries copy];
		void *empty = NULL;
		/* One owner for the process lifetime, independent of the device. */
		if (table && __atomic_compare_exchange_n(&dodge_front_table, &empty, (void *)table,
		    false, __ATOMIC_RELEASE, __ATOMIC_RELAXED)) n = b->count;
		else [table release];
	}
	[b->entries release];
	free(b);
	return n;
}

static NSData *
dodge_front_find(NSString *key, NSString *name, NSUInteger stage)
{
	NSDictionary *table = (NSDictionary *)__atomic_load_n(&dodge_front_table, __ATOMIC_ACQUIRE);
	if (!table || !key || !name.length) return nil;
	NSArray *item = [table objectForKey:key];
	return item && [item[0] isEqualToString:name] && [item[1] unsignedIntegerValue] == stage ? item[2] : nil;
}
