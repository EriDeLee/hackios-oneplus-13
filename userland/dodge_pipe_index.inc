/* Secondary indexes of the live render cache. All reads, insertions and
 * removals hold rw_pipes_lock. Entries still belong to rw_pipes, including
 * idle ones; neither index takes ownership of a pipeline or a device. */
static struct rw_pipe_entry *dodge_by_key[256], *dodge_by_render[256];

static unsigned
dodge_render_bucket(const struct rwa_render *render)
{
	uintptr_t value = (uintptr_t)render;
	return (unsigned)((value >> 4) ^ (value >> 12)) & 255u;
}

static struct rw_pipe_entry *
dodge_pipe_lookup(struct rwa_device *device, const unsigned char *key)
{
	for (struct rw_pipe_entry *e = dodge_by_key[key[0]]; e; e = e->key_next) {
		if (e->device == device && !memcmp(e->key, key, CC_SHA256_DIGEST_LENGTH)) return e;
	}
	return NULL;
}

static void
dodge_pipe_link(struct rw_pipe_entry *e)
{
	unsigned bucket = dodge_render_bucket(e->render);
	e->key_next = dodge_by_key[e->key[0]];
	e->render_next = dodge_by_render[bucket];
	dodge_by_key[e->key[0]] = dodge_by_render[bucket] = e;
}

static void
dodge_pipe_unlink(struct rw_pipe_entry *e)
{
	struct rw_pipe_entry **at = &dodge_by_key[e->key[0]];
	while (*at && *at != e) at = &(*at)->key_next;
	if (*at) *at = e->key_next;
	at = &dodge_by_render[dodge_render_bucket(e->render)];
	while (*at && *at != e) at = &(*at)->render_next;
	if (*at) *at = e->render_next;
}
