"""Specialize the pinned Metal command buffer for the OnePlus compositor."""
from pathlib import Path
import sys

if __package__:
    from . import (patch_dodge_access, patch_dodge_bindings, patch_dodge_fp16, patch_dodge_icons,
                   patch_dodge_import, patch_dodge_memory, patch_dodge_roles, patch_dodge_schedule,
                   patch_dodge_variants, patch_dodge_views)
else:
    import patch_dodge_access
    import patch_dodge_bindings
    import patch_dodge_fp16
    import patch_dodge_icons
    import patch_dodge_import
    import patch_dodge_memory
    import patch_dodge_roles
    import patch_dodge_schedule
    import patch_dodge_variants
    import patch_dodge_views


def change(file: Path, old: str, new: str):
    source = file.read_text(encoding="utf-8")
    if source.count(old) != 1:
        raise RuntimeError(f"unexpected Metal anchor in {file.name}: {old[:72]}")
    file.write_text(source.replace(old, new), encoding="utf-8")


def compact_stitching(driver: Path):
    """Leave graph validation enabled; walk object properties only for verbose diagnostics."""
    stitch = driver / "annibalemetal_stitch.inc"
    # R80: 3,144 recursive property prints during the original drag.
    change(stitch, "if (rw_stitch_dumps >= RW_STITCH_DUMPS) {",
           "if (!rw_log_verbose || rw_stitch_dumps >= RW_STITCH_DUMPS) {")
    change(stitch, 'rw_print("stitch: a library of %lu stitched function(s), the first %s\\n",',
           'if (rw_log_verbose) rw_print("stitch: a library of %lu stitched function(s), the first %s\\n",')
    change(driver / "annibalemetal_device.inc", "\trw_stitch_dump_linked(descriptor);",
           "\tif (rw_log_verbose) rw_stitch_dump_linked(descriptor);")
    helper = Path(__file__).resolve().parents[1] / "userland/dodge_air_variants.inc"
    anchor = "#include <CommonCrypto/CommonDigest.h>"
    change(stitch, anchor, anchor + "\n\n" + helper.read_text(encoding="utf-8"))
    change(stitch, """\t\tfor (unsigned i = 0; i < CC_SHA256_DIGEST_LENGTH; i++)
\t\t\tsnprintf(&hex[i * 2], 3, "%02x", digest[i]);""", "\t\tdodge_air_hex(hex, digest);")
    change(stitch, """\tfor (int i = 0; i < CC_SHA256_DIGEST_LENGTH; i++) {
\t\tsnprintf(&hex[i * 2], 3, "%02x", digest[i]);
\t}
\thex[CC_SHA256_DIGEST_LENGTH * 2] = '\\0';""", "\tdodge_air_hex(hex, digest);")
    change(stitch, "\tNSMutableArray *all = [NSMutableArray array];\n\tunsigned n = 0;",
           """\tif (!linked) return 0;
\tNSArray *functions = [linked functions], *privateFunctions = [linked privateFunctions];
\tif (![functions count] && ![privateFunctions count]) return 0;
\tNSMutableArray *all = [NSMutableArray arrayWithCapacity:[functions count] + [privateFunctions count]];
\tunsigned n = 0;""")
    change(stitch, """\tif ([linked functions] != nil) {
\t\t[all addObjectsFromArray:[linked functions]];
\t}
\tif ([linked privateFunctions] != nil) {
\t\t[all addObjectsFromArray:[linked privateFunctions]];
\t}""", """\tif (functions) [all addObjectsFromArray:functions];
\tif (privateFunctions) [all addObjectsFromArray:privateFunctions];""")


def index_render_cache(driver: Path):
    cache = driver / "annibalemetal_pipecache.inc"
    index = Path(__file__).resolve().parents[1] / "userland/dodge_pipe_index.inc"
    change(cache, "\tstruct rw_pipe_entry *next;\n};",
           "\tstruct rw_pipe_entry *next, *key_next, *render_next;\n};")
    change(cache, "static struct rw_pipe_entry *rw_pipes;",
           "static struct rw_pipe_entry *rw_pipes;\n" + index.read_text(encoding="utf-8"))
    # Leave the global release order intact for LRU eviction and device teardown.
    change(cache, """\tfor (struct rw_pipe_entry *e = rw_pipes; e != NULL; e = e->next) {
\t\tif (e->device == device && memcmp(e->key, key, CC_SHA256_DIGEST_LENGTH) == 0) {
\t\t\tif (e->users++ == 0) {
\t\t\t\trw_pipes_idle--;
\t\t\t}
\t\t\t*info = e->info;
\t\t\trender = e->render;
\t\t\tbreak;
\t\t}
\t}""", """\tstruct rw_pipe_entry *e = dodge_pipe_lookup(device, key);
\tif (e) {
\t\tif (e->users++ == 0) rw_pipes_idle--;
\t\t*info = e->info;
\t\trender = e->render;
\t}""")
    change(cache, """\tfor (struct rw_pipe_entry *e = rw_pipes; e != NULL; e = e->next) {
\t\tif (e->device == device && memcmp(e->key, key, CC_SHA256_DIGEST_LENGTH) == 0) {
\t\t\tfound = true;
\t\t\tbreak;
\t\t}
\t}""", "\tfound = dodge_pipe_lookup(device, key) != NULL;")
    change(cache, """\tfor (struct rw_pipe_entry *cur = rw_pipes; cur != NULL; cur = cur->next) {
\t\tif (cur->device == device && memcmp(cur->key, key, CC_SHA256_DIGEST_LENGTH) == 0) {
\t\t\tos_unfair_lock_unlock(&rw_pipes_lock);
\t\t\tfree(e);
\t\t\treturn;
\t\t}
\t}
\te->next = rw_pipes;""", """\tif (dodge_pipe_lookup(device, key)) {
\t\tos_unfair_lock_unlock(&rw_pipes_lock);
\t\tfree(e);
\t\treturn;
\t}
\tdodge_pipe_link(e);
\te->next = rw_pipes;""")
    change(cache, "for (e = rw_pipes; e != NULL; e = e->next) {",
           "for (e = dodge_by_render[dodge_render_bucket(render)]; e; e = e->render_next) {")
    change(cache, "\t\t*oldest = drop->next;\n\t\trw_pipes_idle--;",
           "\t\t*oldest = drop->next;\n\t\tdodge_pipe_unlink(drop);\n\t\trw_pipes_idle--;")
    change(cache, "\t\t\tmine = e;\n\t\t\trw_pipes_idle--;",
           "\t\t\tmine = e;\n\t\t\tdodge_pipe_unlink(e);\n\t\t\trw_pipes_idle--;")


def scene_prewarm(driver: Path):
    """Replay the UI interaction tail before the already busy startup prefix."""
    file = driver / "annibalemetal_prewarm.inc"
    # R60's first publication had 108 SpringBoard records and 13 widget
    # records. The 14 and 60 added during motion are at the other end of
    # the files. Do not hard-code counts or rewrite the append-only files.
    change(file, "static void *\nrw_prewarm_thread(void *arg)", r"""static unsigned
dodge_replay_order(const char *client, const uint8_t *bytes, size_t size, uint32_t *offsets)
{
	if (!client || (strcmp(client, "SpringBoard") && strcmp(client, "WidgetRenderer_Default")) ||
	    size > (16u << 20) || size < sizeof(struct rw_harvest_header)) return 0;
	unsigned count = 0;
	size_t at = sizeof(struct rw_harvest_header);
	while (at < size) {
		if (count >= RW_HARVEST_MAX_RECORDS || size - at < RW_HARVEST_FIXED + 4 ||
		    rw_harvest_u32(bytes + at) != RW_HARVEST_REC_MAGIC) return 0;
		uint32_t length = rw_harvest_u32(bytes + at + 4);
		if (length < RW_HARVEST_FIXED + 4 || length > size - at ||
		    rw_harvest_fnv1a(bytes + at, length - 4) != rw_harvest_u32(bytes + at + length - 4))
			return 0;
		offsets[count++] = (uint32_t)at;
		at += length;
	}
	return count;
}

static void *
rw_prewarm_thread(void *arg)""")
    change(file, """\t\twhile ((size_t)(end - at) >= RW_HARVEST_FIXED + 4) {
\t\t\tstruct rw_harvest_rec rec;""", r"""		uint32_t offsets[RW_HARVEST_MAX_RECORDS];
		unsigned pending = dodge_replay_order(getprogname(), bytes, (size_t)size, offsets);
		bool scene_first = pending != 0;
		if (scene_first) rw_print("dodge: scene-first Metal replay %u records\n", pending);
		while (scene_first ? pending != 0 : (size_t)(end - at) >= RW_HARVEST_FIXED + 4) {
			if (scene_first) at = bytes + offsets[--pending];
			struct rw_harvest_rec rec;""")
    # A foreground build owns its key. Skip ahead rather than spending
    # the utility worker's time waiting for a result it will not use.
    change(file, "\t\t\tif (!rw_pipe_inflight_enter(job->device, key)) {", r"""			bool claimed = scene_first ? rw_pipe_inflight_try_enter(job->device, key)
			    : rw_pipe_inflight_enter(job->device, key);
			if (!claimed) {""")
    change(file, "\t\t\tstruct rwa_render_info info = { 0 };", r"""			if (scene_first && rw_pipe_present(job->device, key)) {
				rw_pipe_inflight_leave(job->device, key);
				cached++;
				rw_harvest_free_rec(&rec);
				continue;
			}
			struct rwa_render_info info = { 0 };""")


def compact_work(driver: Path):
    command = driver / "annibalemetal_commandbuffer.inc"
    submit = driver / "annibalemetal_commandbuffer_submit.inc"
    completion = driver / "annibalemetal_completion.inc"
    # One recording site for all encoders. A pending older deferred commit
    # still diverts the next one, even if the latter contains no wait.
    change(command, "\tNSMutableArray *_work;", """\tNSMutableArray *_work;
\tBOOL _dodgeHasWait, _dodgeHasSignal, _dodgeHasDraw;""")
    change(command, "\t[work retainResources];", """\tif (work->copyKind == RW_COPY_WAIT_EVENT) _dodgeHasWait = YES;
\tif (work->copyKind == RW_COPY_SIGNAL_EVENT) _dodgeHasSignal = YES;
\tif (work->render != nil) _dodgeHasDraw = YES;
\t[work retainResources];""")
    change(command, "_work = [[NSMutableArray alloc] init];",
           "_work = [[NSMutableArray alloc] initWithCapacity:dodge_compositor() ? 96 : 8];")
    change(submit, "i = 0; !needs_defer && i < [_work count];",
           "i = 0; _dodgeHasWait && !needs_defer && i < [_work count];")
    change(submit, "\tif (on_defer_q) {", "\tif (on_defer_q && _dodgeHasWait) {")
    change(submit, "BOOL pacing = rw_gpu_yield() &&", "BOOL pacing = !_dodgeHasDraw && rw_gpu_yield() &&")
    change(completion, "\tif (!wait_failed) {\n\t\tfor (AnnibaleMetalWork *work in _work)",
           "\tif (!wait_failed && _dodgeHasSignal) {\n\t\tfor (AnnibaleMetalWork *work in _work)")
    # Do not format a diagnostic on each reuse, or collect and sort a
    # diagnostic-only table for every draw in every process by default.
    change(driver / "annibalemetal_device.inc", '\t\trw_print("render pipelines: %lu built,',
           '\t\tif (!reused || rw_log_verbose) rw_print("render pipelines: %lu built,')
    device = driver / "annibalemetal_device.inc"
    change(device, "if (configured > 0) {\n\t\t\trw_print(\"this pipeline's vertex descriptor",
           "if (configured > 0 && rw_log_verbose) {\n\t\t\trw_print(\"this pipeline's vertex descriptor")
    change(device, "for (unsigned i = 0; i < shape.color_count; i++) {\n\t\tblend_is_new",
           "for (unsigned i = 0; rw_log_verbose && i < shape.color_count; i++) {\n\t\tblend_is_new")
    change(device, "if (shape.color_count > 0) {\n\t\trw_blend_result",
           "if (rw_log_verbose && shape.color_count > 0) {\n\t\trw_blend_result")
    encoder = driver / "annibalemetal_renderencoder.inc"
    text = encoder.read_text(encoding="utf-8")
    first = text.index("\tid firstColor = nil;")
    block = text[first:text.index("\tif (__builtin_expect(rw_g31_trace_limit()", first)]
    if block.count("rw_pipeline_note(") != 1 or "recordWork:" in block:
        raise RuntimeError("unexpected render diagnostics")
    change(encoder, block, "\tif (rw_log_verbose) {\n" +
           "".join("\t" + line for line in block.splitlines(keepends=True)) + "\t}\n")
    change(command, 'rw_print("dodge: Metal interactive completion and compact bindings\\n");',
           'rw_print("dodge: Metal interactive completion and compact bindings; indexed render cache\\n");')


def fast_submit(driver: Path):
    command = driver / "annibalemetal_commandbuffer.inc"
    submit = driver / "annibalemetal_commandbuffer_submit.inc"
    completion = driver / "annibalemetal_completion.inc"
    diag = driver / "annibalemetal_diag.inc"
    # -1 is uninitialized, -2 means no frame was requested. Testing <0
    # made the normal path call getenv and compare-exchange on every draw.
    change(diag, 'if (wanted < 0) {\n\t\tconst char *env = getenv("ANNIBALE_AUDIT_FRAME");',
           'if (wanted == -1) {\n\t\tconst char *env = getenv("ANNIBALE_AUDIT_FRAME");')
    change(command, "#include <pthread.h>", """#include <pthread.h>
#include <sys/qos.h>

/* Preserve application-selected handler queues. Keep the display
 * compositor ahead of its wallpaper and widget producers. */
static bool
dodge_compositor(void)
{
\tstatic dispatch_once_t once;
\tstatic bool interactive;
\tdispatch_once(&once, ^{
\t\tconst char *name = getprogname();
\t\tinteractive = name && (!strcmp(name, "backboardd") || !strcmp(name, "SpringBoard"));
\t\tif (interactive) rw_print("dodge: Metal interactive completion and compact bindings\\n");
\t});
\treturn interactive;
}

static bool
dodge_ui_producer(void)
{
\tstatic dispatch_once_t once;
\tstatic bool producer;
\tdispatch_once(&once, ^{
\t\tconst char *name = getprogname();
\t\tproducer = name && (!strcmp(name, "WidgetRenderer_Default") ||
\t\t    !strcmp(name, "MercuryPosterExtension"));
\t\tif (producer) rw_print("dodge: Metal UI producer completion\\n");
\t});
\treturn producer;
}

static dispatch_queue_t
dodge_serial(const char *name)
{
\tdispatch_queue_attr_t attr = DISPATCH_QUEUE_SERIAL;
\tif (dodge_compositor())
\t\tattr = dispatch_queue_attr_make_with_qos_class(attr, QOS_CLASS_USER_INTERACTIVE, 0);
\telse if (dodge_ui_producer())
\t\tattr = dispatch_queue_attr_make_with_qos_class(attr, QOS_CLASS_USER_INITIATED, 0);
\treturn dispatch_queue_create(name, attr);
}""")
    for file, name in ((submit, "eventwait"), (completion, "handlers")):
        change(file, f'dispatch_queue_create("annibale.metal.{name}", DISPATCH_QUEUE_SERIAL)',
               f'dodge_serial("annibale.metal.{name}")')
    change(completion, '\tpthread_setname_np("annibale.metal.completion");',
           '''\tpthread_setname_np("annibale.metal.completion");
\tif (dodge_compositor()) (void)pthread_set_qos_class_self_np(QOS_CLASS_USER_INTERACTIVE, 0);
\telse if (dodge_ui_producer()) (void)pthread_set_qos_class_self_np(QOS_CLASS_USER_INITIATED, 0);''')
    # Drain a FIFO batch under one lock, then finish every item in order
    # outside it. Completion and shared event publication still follow EOP.
    change(completion, '''\t\titem = rw_completion_head;
\t\tpthread_mutex_unlock(&rw_completion_lock);
\t\t@autoreleasepool {
\t\t\t[item->buffer annibaleCompleteWithFence:item->fence commit:item->commit queued:item->queued_us];
\t\t}
\t\tpthread_mutex_lock(&rw_completion_lock);
\t\trw_completion_head = item->next;
\t\tif (rw_completion_head == NULL) {
\t\t\trw_completion_tail = &rw_completion_head;
\t\t}
\t\tpthread_mutex_unlock(&rw_completion_lock);
\t\t[item->buffer release];
\t\tfree(item);''', '''\t\titem = rw_completion_head;
\t\trw_completion_head = NULL;
\t\trw_completion_tail = &rw_completion_head;
\t\tpthread_mutex_unlock(&rw_completion_lock);
\t\twhile (item) {
\t\t\tstruct rw_completion *next = item->next;
\t\t\t@autoreleasepool {
\t\t\t\t[item->buffer annibaleCompleteWithFence:item->fence commit:item->commit queued:item->queued_us];
\t\t\t\t[item->buffer release];
\t\t\t}
\t\t\tfree(item);
\t\t\titem = next;
\t\t}''')
    # R52, R55, R57 and R59 each read 48 diagnostic texture samples
    # during the first drag. Do not run GPU readbacks on a normal boot.
    change(completion, 'if (!wait_failed && probe_budget < 128) {',
           'if (rw_log_verbose && !wait_failed && probe_budget < 128 && !dodge_compositor()) {')
    change(submit, "if (commit_count <= RW_TRACE_COMMITS) {",
           "if (rw_log_verbose && commit_count <= RW_TRACE_COMMITS) {")
    change(submit, "\t\tcommit_progress_us = rw_now_us();\n\n\t\t/* A commit that is slow",
           "\t\tcommit_progress_us = rw_ticks_us(work_began);\n\n\t\t/* A commit that is slow")
    change(submit, "\t\t\tbool matched = rw_take_matched_draw(work, commit_count, work_index);",
           "\t\t\tbool matched = rw_matched_sync() && rw_take_matched_draw(work, commit_count, work_index);")
    # Leave the 1-second timing aggregates, slow-work reports, completion
    # timestamps and hang detection active independently of verbose mode.
    change(command, "rw_work_time(int kind, uint64_t began)\n{",
           "rw_work_time(int kind, uint64_t began)\n{\n\tif (!rw_log_verbose) return;")
    change(submit, "\t\tif (window_commits == 64) {", "\t\tif (rw_log_verbose && window_commits == 64) {")
    change(submit, """\t\tstruct mach_timebase_info tb;
\t\tuint64_t encode;

\t\tmach_timebase_info(&tb);
\t\tencode = encode_us;
\t\tcommits++;
\t\twindow_commits++;
\t\twindow_works += [_work count];
\t\twindow_encode += encode;""", """\t\tif (rw_log_verbose) {
\t\t\tcommits++;
\t\t\twindow_commits++;
\t\t\twindow_works += [_work count];
\t\t\twindow_encode += encode_us;
\t\t}""")
    change(submit, """\t\twindow_flush += (mach_absolute_time() - before) * tb.numer / tb.denom / 1000;
\t\twindow_flushes++;
\t\t{
\t\t\tuint64_t flushed_us = (mach_absolute_time() - before) * tb.numer / tb.denom / 1000;""",
           """\t\t{
\t\t\tuint64_t flushed_us = rw_ticks_us(mach_absolute_time() - before);
\t\t\tif (rw_log_verbose) {
\t\t\t\twindow_flush += flushed_us;
\t\t\t\twindow_flushes++;
\t\t\t}""")
    # Each hint indexes the existing, mutex-protected table. Validate the
    # entire ID before trusting it; a collision takes the normal path.
    change(completion, 'static unsigned rw_completed_commit;',
           'static unsigned rw_completed_commit;\nstatic uint8_t dodge_sid_hint[RW_SURFACE_WRITES];')
    change(completion, '\tuint32_t sid = ann_surface_id(sf);\n\tpthread_mutex_lock(&rw_completion_lock);',
           '''\tuint32_t sid = ann_surface_id(sf);
\tunsigned key = (sid ^ (sid >> 8)) & (RW_SURFACE_WRITES - 1);
\tpthread_mutex_lock(&rw_completion_lock);
\tunsigned prior = dodge_sid_hint[key];
\tif (sid && rw_surface_writes[prior].sid == sid) {
\t\trw_surface_writes[prior].commit = commit;
\t\tpthread_mutex_unlock(&rw_completion_lock);
\t\treturn;
\t}''')
    change(completion, '\t\t\trw_surface_writes[slot].sid = sid;',
           '\t\t\tdodge_sid_hint[key] = (uint8_t)slot;\n\t\t\trw_surface_writes[slot].sid = sid;')
    # A producer only needs to signal an empty -> nonempty transition.
    change(completion, '\t*rw_completion_tail = item;\n\trw_completion_tail = &item->next;\n\tpthread_cond_signal(&rw_completion_more);',
           '''\tBOOL wake = rw_completion_head == NULL;
\t*rw_completion_tail = item;
\trw_completion_tail = &item->next;
\tif (wake) pthread_cond_signal(&rw_completion_more);''')
    change(command, 'vertex_buffers[i] = [work->vertexBuffers[i] mesaBuffer];',
           '''vertex_buffers[i] = !(stream_mask & (1u << i)) ?
\t\t    vertex_table[i].buffer : [work->vertexBuffers[i] mesaBuffer];''')
    change(command, 'if ([work->render vertexStreamCount] > RW_MAX_BUFFERS) {',
           'unsigned stream_count = [work->render vertexStreamCount];\n\tif (stream_count > RW_MAX_BUFFERS) {')
    change(command, '.vertex_stream_count = [work->render vertexStreamCount],', '.vertex_stream_count = stream_count,')
    change(command, '''\t__atomic_store_n(&rw_draw_serial, __atomic_add_fetch(&rw_draw_serial, 1, __ATOMIC_RELAXED),
\t    __ATOMIC_RELEASE);''', '''\t(void)__atomic_add_fetch(&rw_draw_serial, 1, __ATOMIC_RELEASE);''')
    change(submit, '''\t\t\t\tstruct mach_timebase_info tb;
\t\t\t\tuint64_t draw_us;

\t\t\t\tmach_timebase_info(&tb);
\t\t\t\tdraw_us = (mach_absolute_time() - work_began) * tb.numer / tb.denom / 1000;''',
           '''\t\t\t\tuint64_t draw_us = rw_ticks_us(mach_absolute_time() - work_began);''')
    change(submit, '\t\t\tif (sample)\n\t\t\t\t[self thumbWork:work index:work_index after:NO];',
           '\t\t\tif (sync && sample)\n\t\t\t\t[self thumbWork:work index:work_index after:NO];')


def compositor_gaps(driver: Path):
    """Bracket backboardd's long inter-commit gaps without waiting on the GPU."""
    diag = driver / "annibalemetal_diag.inc"
    command = driver / "annibalemetal_commandbuffer.inc"
    submit = driver / "annibalemetal_commandbuffer_submit.inc"
    change(diag, "static bool dodge_poster_trace, dodge_draw_reuse;",
           "static bool dodge_poster_trace, dodge_draw_reuse, dodge_commit_clock;\nstatic uint64_t dodge_front_epoch;")
    anchor = '\tif (!strcmp(self, "backboardd")) {\n\t\tchar flags[1024] = {0};'
    change(diag, anchor, anchor + """
		const char *passes = getenv("ANNIBALE_PASS_TIMES");
		dodge_commit_clock = passes && !strcmp(passes, "1");
		if (dodge_commit_clock) dodge_front_epoch = mach_absolute_time();""")
    change(command, "\tunsigned _phase;", "\tunsigned _phase;\n\tuint64_t _dodgeAsked, _dodgeObtained;")
    anchor = "\tself = [super initWithQueue:queue retainedReferences:YES synchronousDebugMode:NO];"
    change(command, anchor, "\tuint64_t asked = dodge_commit_clock ? mach_absolute_time() : 0;\n" + anchor)
    change(command, "\t_queue = [queue retain];", """	if (asked) {
		_dodgeAsked = asked;
		_dodgeObtained = mach_absolute_time();
	}
	_queue = [queue retain];""")
    change(submit, "\tuint64_t prev_started = commit_started;", """	uint64_t prev_started = commit_started;
	uint64_t dodge_locked = dodge_commit_clock && !prev_started ? mach_absolute_time() : 0;
	uint64_t dodge_encoded = 0, dodge_previous = 0, dodge_finished = 0;
	uint64_t dodge_asked = 0, dodge_obtained = 0;""")
    change(submit, "\tencode_us = rw_ticks_us(mach_absolute_time() - started);",
           """	dodge_encoded = mach_absolute_time();
	encode_us = rw_ticks_us(dodge_encoded - started);""")
    anchor = "\trw_timing_commit(commit_count, encode_us, refresh_us, flush_us);"
    change(submit, anchor, """	/* Serialized, outer commits only. Record both ends of the slot
	 * acquisition and retain the original recording interval. */
	if (dodge_locked) {
		static uint64_t last_finished;
		static unsigned reports;
		uint64_t now = mach_absolute_time();
		if (last_finished && now > last_finished && _dodgeAsked && reports < 2048 &&
		    (rw_ticks_us(now - last_finished) >= 25000 || rw_ticks_us(now - started) >= 8000)) {
			dodge_previous = last_finished;
			dodge_finished = now;
			dodge_asked = _dodgeAsked;
			dodge_obtained = _dodgeObtained;
			reports++;
		}
		last_finished = now;
	}
""" + anchor)
    anchor = "\t[self annibaleCompleteLater:this_commit fence:submission_fence];"
    change(submit, anchor, anchor + r'''
	if (dodge_finished) {
		rw_print("dodge: compositor gap v1 %u %u %llu %llu %llu %llu %llu %llu %llu\n",
		    this_commit, (unsigned)on_defer_q, (unsigned long long)dodge_previous,
		    (unsigned long long)dodge_asked, (unsigned long long)dodge_obtained,
		    (unsigned long long)started, (unsigned long long)dodge_locked,
		    (unsigned long long)dodge_encoded, (unsigned long long)dodge_finished);
	}''')


def recording_costs(driver: Path):
    """Partition only the actual recording thread's matching interval."""
    code = (Path(__file__).resolve().parents[1] / "userland/dodge_record.inc").read_text("utf-8")
    anchor = '#include "annibalemetal_device.inc"'
    change(driver / "annibalemetal.m", anchor, code + "\n" + anchor)
    command = driver / "annibalemetal_commandbuffer.inc"
    submit = driver / "annibalemetal_commandbuffer_submit.inc"
    change(command, "uint64_t _dodgeAsked, _dodgeObtained;", "uint64_t _dodgeAsked, _dodgeObtained, _dodgeRecord;")
    change(command, "\t\t_dodgeObtained = mach_absolute_time();",
           "\t\t_dodgeObtained = mach_absolute_time();\n\t\t_dodgeRecord = dodge_record_begin();")
    change(submit, "\tstatic _Thread_local BOOL on_defer_q;", """\tstatic _Thread_local BOOL on_defer_q;
\tstruct dodge_record recorded;
\tbool matched_record = dodge_commit_clock && !on_defer_q && dodge_record_end(_dodgeRecord, &recorded);""")
    change(submit, "\tif (dodge_finished) {", """\tif (dodge_finished) {
\t\tif (matched_record) dodge_record_log(&recorded, this_commit, dodge_obtained, started);""")
    for file, marker, op in (
            ("device", "- (id)newTextureWithDescriptor:(MTLTextureDescriptor *)descriptor", "PRIVATE"),
            ("texture", "- (id)newTextureWithDescriptor:(MTLTextureDescriptor *)d iosurface:", "SURFACE"),
            ("device_caps", "- (id)newBufferWithLength:(NSUInteger)length", "BUFFER"),
            ("device", "- (id)newRenderPipelineStateWithDescriptor:(MTLRenderPipelineDescriptor *)descriptor", "PIPE"),
            ("commandbuffer", "- (id)renderCommandEncoderWithDescriptor:(id)descriptor", "ENCODER"),
            ("renderencoder", "- (void)recordDraw:(NSUInteger)primitive", "DRAW"),
            ("texture", "- (void)dealloc\n{", "RELEASE"),
            ("texture", "- (NSUInteger)setPurgeableState:(NSUInteger)state", "PURGE"),
            ("texture", "\tbytesPerImage:(NSUInteger)image\n{", "UPLOAD")):
        path = driver / f"annibalemetal_{file}.inc"
        source = path.read_text("utf-8")
        i = source.index(marker)
        end = source.index("\n{", i) + 2
        method = source[i:end]
        if end - i > 400 or ";" in method:
            raise RuntimeError(f"unexpected encoder declaration: {op}")
        change(path, method, method + f"\n\tDODGE_RECORD_CALL(DG_{op});")


def draw_scratch(driver: Path):
    """Reduce repeated table initialization under the serial Metal commit lock."""
    command = driver / "annibalemetal_commandbuffer.inc"
    submit = driver / "annibalemetal_commandbuffer_submit.inc"
    diag = driver / "annibalemetal_diag.inc"
    slots = Path(__file__).resolve().parents[1] / "userland/dodge_draw_slots.h"
    change(diag, "static bool dodge_poster_trace;", "static bool dodge_poster_trace, dodge_draw_reuse;")
    change(diag, "\tsize_t self_length = strlen(self);", r'''	size_t self_length = strlen(self);
	if (!strcmp(self, "backboardd")) {
		char flags[1024] = {0};
		size_t n = sizeof(flags) - 1;
		if (!sysctlbyname("kern.bootargs", flags, &n, NULL, 0) &&
		    dodge_has_flag(flags, "dodge_perf=9") && dodge_has_flag(flags, "dodge_direct=1") &&
		    dodge_has_flag(flags, "dodge_timing=1") && dodge_has_flag(flags, "dodge_gestures=1")) {
			dodge_draw_reuse = true;
			rw_print("dodge: per-commit draw slots enabled\n");
		}
	}''')
    change(command, "#define RW_TRACE_COMMITS 16", slots.read_text("utf-8") + "\n#define RW_TRACE_COMMITS 16")
    change(submit, "\trw_audit_commit_begin(_work, commit_count);", """	struct dodge_draw_scratch dodge_scratch;
	dodge_scratch.short_clear = false;
	rw_audit_commit_begin(_work, commit_count);""")
    change(submit, "[self runDraw:work why:why size:sizeof(why)]",
           "[self runDraw:work why:why size:sizeof(why) scratch:&dodge_scratch]")
    change(command, "- (BOOL)runDraw:(AnnibaleMetalWork *)work why:(char *)why size:(size_t)size",
           "- (BOOL)runDraw:(AnnibaleMetalWork *)work why:(char *)why size:(size_t)size scratch:(struct dodge_draw_scratch *)scratch")
    text = command.read_text("utf-8")
    begin = text.index("\tstruct rwa_buffer *vertex_buffers[RW_MAX_BUFFERS] =")
    end = text.index("\t/* Pairs with the `rd out`", begin)
    declarations = text[begin:end]
    fields = ("vertex_buffers", "fragment_buffers", "vertex_streams", "fragment_textures", "vertex_textures",
              "fragment_samplers", "vertex_samplers", "vertex_table", "fragment_table")
    if declarations.count("[RW_MAX_BUFFERS] =") != len(fields) or any(
            declarations.count(f"{key}[RW_MAX_BUFFERS] =") != 1 for key in fields):
        raise RuntimeError("unexpected draw slot layout")
    change(command, declarations, """	dodge_clean_slots(scratch, dodge_draw_reuse, work->vertexBufferCount, work->count,
	    work->textureCount, work->samplerCount, work->vertexTextureCount, work->vertexSamplerCount);
""" + "".join(f"\t__typeof__(scratch->slots.{key}[0]) *{key} = scratch->slots.{key};\n" for key in fields) + "\n")


def fold_initial_clear(air: Path):
    """Use a full attachment clear instead of a separate A830 blit and idle."""
    private = air / "air_metal_resource_private.h"
    allocation = air / "air_metal_allocation.inc"
    purge = air / "air_metal_purgeable.inc"
    draw = air / "air_metal_render_draw.inc"
    clear = air / "air_metal_clear.inc"
    # Only the owning public constructor can defer. Internal buffer copies,
    # RGB2P scratch, imports and volatile backing rebuilds stay eager.
    change(private, "   bool has_res_templ;", "   bool has_res_templ, dodge_needs_zero;")
    change(allocation, """texture_of_shape(struct rwa_device *device, const struct rwa_texture_shape *shape,
                 const struct rwa_surface_import *import, char *why, size_t why_size)""",
           """dodge_allocate_texture(struct rwa_device *device, const struct rwa_texture_shape *shape,
                       const struct rwa_surface_import *import, char *why, size_t why_size,
                       bool direct, bool private_fp16)""")
    change(allocation, """   }
   return texture;
}

static struct rwa_texture *
texture_make(""", r"""   } else if (!import) {
      const struct pipe_resource *r = texture->res;
      const char *client = direct && !device->software ? getprogname() : NULL;
      if (client && (!strcmp(client, "backboardd") || !strcmp(client, "SpringBoard")) &&
          device->pipe->clear && device->pipe->clear_texture && texture->has_res_templ &&
          (shape->usage & RWA_USAGE_RENDER_TARGET) && (r->bind & PIPE_BIND_RENDER_TARGET) &&
          shape->type == RWA_TYPE_2D && r->target == PIPE_TEXTURE_2D && r->depth0 == 1 &&
          !r->last_level && r->array_size == 1 && !r->nr_samples &&
          r->width0 == shape->width && r->height0 == shape->height &&
          r->width0 >= 128 && r->height0 >= 128 &&
          (r->format == PIPE_FORMAT_B8G8R8A8_UNORM || r->format == PIPE_FORMAT_R8G8B8A8_UNORM ||
           r->format == PIPE_FORMAT_R16G16B16A16_FLOAT || r->format == PIPE_FORMAT_R16G16_UINT)) {
         texture->dodge_needs_zero = true;
      } else {
         texture_start_zeroed(device, texture);
      }
   }
   return texture;
}

static struct rwa_texture *
texture_of_shape(struct rwa_device *device, const struct rwa_texture_shape *shape,
                 const struct rwa_surface_import *import, char *why, size_t why_size)
{
   return dodge_allocate_texture(device, shape, import, why, why_size, false, false);
}

static struct rwa_texture *
texture_make(""")
    change(allocation, "   return texture_start_zeroed(device, texture);", "   return texture;")
    change(allocation, "   return texture_of_shape(device, shape, NULL, why, why_size);",
           "   return dodge_allocate_texture(device, shape, NULL, why, why_size, true);")
    # The library serializes resource access with rwa_lock. Validation of an
    # attachment must not consume the pending zero: a draw can still fail.
    change(purge, "texture_require_backing(const struct rwa_texture *texture, const char *op,",
           "texture_check_backing(const struct rwa_texture *texture, const char *op,")
    change(purge, "static bool\ntexture_can_purge(", r"""static inline void
dodge_materialize(struct rwa_texture *t)
{
   if (!t->dodge_needs_zero) return;
   texture_start_zeroed(t->device, t);
   t->dodge_needs_zero = false;
}

/* Sampling, image access, blits, CPU maps and view creation all need
 * the original whole-resource clear before they expose any bytes. */
static bool
texture_require_backing(struct rwa_texture *texture, const char *op, char *why, size_t why_size)
{
   if (!texture_check_backing(texture, op, why, why_size)) return false;
   dodge_materialize(texture);
   return true;
}

static bool
texture_can_purge(""")
    change(purge, "   texture->purgeable_state = RWA_PURGEABLE_EMPTY;",
           "   texture->dodge_needs_zero = false;\n   texture->purgeable_state = RWA_PURGEABLE_EMPTY;")
    change(air / "air_metal_texels.inc", "   u_box_2d(0, 0, width, height, &box);",
           "   dodge_materialize(texture);\n   u_box_2d(0, 0, width, height, &box);")
    change(clear, "      texture_written(into);", "      dodge_materialize(into);\n      texture_written(into);")
    change(clear, 'texture_require_backing(t, "clear attachment"', 'texture_check_backing(t, "clear attachment"')
    change(draw, "texture_require_backing(t, what, why, why_size)", "texture_check_backing(t, what, why, why_size)")
    # Cache the validated Gallium write state and both descriptions of
    # Metal color inputs on the pipeline. Do not infer these from an
    # attachment count or an absent clear request.
    change(air / "air_metal_reflect_vertex.inc", "   unsigned filter_count, filter_slot;",
           "   unsigned filter_count, filter_slot;\n   bool dodge_unused_second;")
    change(air / "air_metal_render_create.inc", "   out.vertex_attribute_count = render->vstate.count;",
           """   unsigned reads = render->finfo.fbfetch_targets;
   render->dodge_unused_second =
      fragment_bitcode && shape->color_count == 2 && shape->color_format[1] == 115 &&
      shape->color_blend_count >= 2 && !shape->color_blend[1].write_mask &&
      blend.independent_blend_enable && blend.rt[0].colormask && !blend.rt[1].colormask &&
      !(out.color_write_masks & 0xf0u) && reads <= 1 &&
      fs->info.fs.uses_fbfetch_output == (reads != 0) &&
      fs->info.outputs_read == (reads ? BITFIELD64_BIT(FRAG_RESULT_DATA0) : 0);
   out.vertex_attribute_count = render->vstate.count;""")
    # fd6_clear_texture emits an independent batch, cache flush and WAIT_FOR_IDLE.
    # A matching full, one-level render pass can instead use fd6_clear, which
    # clears the tiles before rasterization, including outside the draw scissor.
    change(clear, "clear_bound_attachments(struct pipe_context *pipe, const struct rwa_draw *draw)",
           """clear_bound_attachments(struct pipe_context *pipe, const struct rwa_draw *draw,
                        const struct pipe_framebuffer_state *fb, bool unused_second)""")
    change(clear, "   for (unsigned n = 0; n < color_clear_count; n++) {", r"""   unsigned zeros = 0, channels = 0, folded = 0;
   for (unsigned i = 0; i < draw->color_count; i++) {
      struct rwa_texture *t = draw->color[i];
      if (!t || !t->dodge_needs_zero) continue;
      const struct pipe_resource *r = t->res;
      bool full = t->device->pipe == pipe && fb->samples == 1 && !t->first_level && !t->first_layer &&
                  !t->storage_owner && !t->chroma && !t->imported && !t->backing &&
                  fb->width == r->width0 && fb->height == r->height0 &&
                  fb->cbufs[i].texture == r && fb->cbufs[i].format == r->format;
      for (unsigned j = 0; full && j < fb->nr_cbufs; j++)
         if (i != j && fb->cbufs[j].texture == r) full = false;
      if (!full) {
         dodge_materialize(t);
         continue;
      }
      unsigned mask = 0xfu << (4 * i);
      bool replaced = false;
      for (unsigned n = 0; n < color_clear_count; n++)
         if (color_clears[n].attachment == i && color_clears[n].write_mask == mask)
            replaced = true;
      /* A stand-alone pass clear touches only its listed attachments.
       * A masked draw can also leave a fresh secondary target pending.
       * Sampling through an argument buffer already materialized it
       * during bind_stage. Re-evaluate on every draw in the batch. */
      if (!replaced && unused_second && i == 1 && fb->nr_cbufs == 2 &&
          fb->cbufs[0].texture && !draw->depth && (!draw->resolve || !draw->resolve[i]) &&
          r->format == PIPE_FORMAT_R16G16B16A16_FLOAT) {
         static unsigned deferred;
         if ((++deferred & 16383u) == 1)
            printf("dodge: AIR untouched FP16 still pending %u at %ux%u\n",
                   deferred, fb->width, fb->height);
         continue;
      }
      if (!replaced) {
         zeros |= PIPE_CLEAR_COLOR0 << i;
         channels |= mask;
      }
      folded |= 1u << i;
   }
   if (zeros) {
      union pipe_color_union zero = { 0 };
      pipe->clear(pipe, zeros, channels, 0xff, NULL, &zero, 0.0, 0);
   }
   for (unsigned n = 0; n < color_clear_count; n++) {""")
    change(clear, "   unsigned depth_stencil_mask = 0;", r"""   if (folded) {
      static unsigned count;
      for (unsigned i = 0; i < draw->color_count; i++)
         if (folded & (1u << i)) draw->color[i]->dodge_needs_zero = false;
      if ((++count & 1023u) == 1)
         printf("dodge: AIR first-pass clears %u at %ux%u targets %u zero %u\n",
                count, fb->width, fb->height, folded, zeros >> 2);
   }
   unsigned depth_stencil_mask = 0;""")
    change(clear, "   clear_bound_attachments(pipe, draw);", "   clear_bound_attachments(pipe, draw, &fb, true);")
    change(draw, "   clear_bound_attachments(pipe, draw);",
           "   clear_bound_attachments(pipe, draw, &fb, render->dodge_unused_second && fragment_cso == render->fs_cso);")


def plan_color_runs(driver: Path):
    """Veto a narrow start if the same commit already contains a wider draw."""
    # This is an optional, read-only query on the retained compiled pipeline.
    # A second output can be *read* even if its write mask is zero.
    mesa = driver / "annibalemetal_mesa.inc"
    change(mesa, "\tvoid (*render_destroy)(struct rwa_render *);",
           "\tbool (*dodge_primary)(const struct rwa_render *);\n\tvoid (*render_destroy)(struct rwa_render *);")
    change(mesa, '\t*(void **)&mesa.render_draw = dlsym(mesa.handle, "rwa_render_draw");',
           '''\t*(void **)&mesa.render_draw = dlsym(mesa.handle, "rwa_render_draw");
\t*(void **)&mesa.dodge_primary = dlsym(mesa.handle, "rwa_dodge_primary");''')
    # Low eight bits are the Metal load actions, the next eight are the
    # explicit clears. Bit 16 is a veto only; the public ABI stays identical.
    change(driver / "annibalemetal.m", "struct rwa_draw {",
           "#define RWA_KEEP_PAIR (1u << 16)\nstruct rwa_draw {")
    change(driver / "annibalemetal_work_private.h", "\tBOOL clears;",
           "\tBOOL clears;\n\tBOOL dodgePair;  /* scheduling hint, written only under rw_commit_lock */")
    command = driver / "annibalemetal_commandbuffer.inc"
    change(command, "#define RW_TRACE_COMMITS 16", """#define RW_TRACE_COMMITS 16

/* The first work can be a pass clear. Bind the original pair there
 * instead of cutting a batch and loading it again on the first fetch.
 * No inference across copies, events, dispatches or attachment changes. */
static inline AnnibaleMetalWork *
dodge_pair_step(AnnibaleMetalWork *first, AnnibaleMetalWork *item)
{
\tbool clear = item->copyKind == RW_COPY_CLEAR;
\tif ((!clear && (item->copyKind != RW_COPY_NONE || !item->render)) ||
\t    item->colorCount != 2 || !item->color[0] || !item->color[1] || item->depth)
\t\treturn NULL;
\tif (!first || first->color[0] != item->color[0] || first->color[1] != item->color[1])
\t\tfirst = item;
\tif (!first->dodgePair && (item->resolve[0] || item->resolve[1] ||
\t    item->clearsDepth || item->clearsStencil || (item->discards & 0x200u) ||
\t    (!clear && !mesa.dodge_primary([item->render render]))))
\t\tfirst->dodgePair = YES;
\treturn first;
}""")
    submit = driver / "annibalemetal_commandbuffer_submit.inc"
    change(submit, "\tstatic BOOL dodge_all, dodge_deferred;",
           "\tstatic BOOL dodge_all, dodge_deferred, dodge_plan;")
    change(submit, '\t\tconst char *setting = getenv("DODGE_PRESENT_SYNC");',
           '''\t\tconst char *setting = getenv("DODGE_PRESENT_SYNC");
\t\tconst char *client = getprogname();
\t\tdodge_plan = client && !strcmp(client, "backboardd") && mesa.dodge_primary != NULL;''')
    change(submit, "\tfor (AnnibaleMetalWork *mark in _work) {",
           """\tAnnibaleMetalWork *dodge_first = nil;
\tfor (AnnibaleMetalWork *mark in _work) {
\t\tif (dodge_plan) dodge_first = dodge_pair_step(dodge_first, mark);""")
    for path in (command, driver / "annibalemetal_blit.inc"):
        change(path, ".discard = work->discards,",
               ".discard = work->discards | (work->dodgePair ? RWA_KEEP_PAIR : 0),")


def bind_used_colors(air: Path):
    """Keep both Metal attachments owned, but bind only the active output to Gallium."""
    private = air / "air_metal_resource_private.h"
    state = air / "air_metal_state.inc"
    draw = air / "air_metal_render_draw.inc"
    clear = air / "air_metal_clear.inc"
    change(private, "   struct pipe_framebuffer_state fb;", """   struct pipe_framebuffer_state fb;
   bool dodge_single_bound;""")
    change(private, "   bool software;", "   bool software, dodge_window_server, dodge_layout_profile;")
    change(air / "air_metal.c", "   device->software = software;", """   device->software = software;
   device->dodge_window_server = !software && getprogname() && !strcmp(getprogname(), "backboardd");
   const char *layout_trace = device->dodge_window_server ? getenv("ANNIBALE_PASS_TIMES") : NULL;
   device->dodge_layout_profile = layout_trace && !strcmp(layout_trace, "1");""")
    change(air / "air_metal_reflect_vertex.inc", "   bool dodge_unused_second;",
           "   bool dodge_unused_second, dodge_primary_output;")
    change(air / "air_metal_render_create.inc", "   out.vertex_attribute_count = render->vstate.count;",
           """   out.vertex_attribute_count = render->vstate.count;
   /* A masked target alone says nothing about dual-source blending.
    * Require a single first-color output in both AIR and NIR. */
   if (device->dodge_window_server && render->dodge_unused_second &&
       render->finfo.num_render_targets == 1 && !out.fragment_writes_depth &&
       !shape->depth_format && !shape->stencil_format && shape->sample_count <= 1 &&
       shape->color_format[0] == 80 && !shape->color_blend[1].blending_enabled) {
      const struct rwa_color_blend *first = &shape->color_blend[0];
      unsigned outputs = 0;
      bool single = first->source_rgb_blend_factor < 15 && first->destination_rgb_blend_factor < 15 &&
                    first->source_alpha_blend_factor < 15 && first->destination_alpha_blend_factor < 15;
      nir_foreach_shader_out_variable(var, fs) {
         if (var->data.location != FRAG_RESULT_DATA0 || var->data.index) single = false;
         outputs++;
      }
      render->dodge_primary_output = single && outputs == 1;
   }""")
    change(clear, "/* Render-pass clears run without a pipeline or shader bindings. */", r"""/* The driver can request the ordinary two-target binding, never force
 * a narrow one. Keep the independent runtime shader and surface checks. */
#define RWA_KEEP_PAIR (1u << 16)
__attribute__((visibility("default")))
bool rwa_dodge_primary(const struct rwa_render *render);

bool
rwa_dodge_primary(const struct rwa_render *render)
{
   return render && render->dodge_primary_output;
}

/* Only the unused private FP16 auxiliary attachment may disappear
 * from the physical layout. Keep the logical framebuffer intact for
 * shape checks, state comparisons, surface accounting and teardown. */
static bool
dodge_primary_layout(struct rwa_device *device, const struct rwa_draw *draw,
                     const struct pipe_framebuffer_state *fb)
{
   if (!device->dodge_window_server || fb->nr_cbufs != 2 || draw->color_count != 2 ||
       fb->samples != 1 || draw->depth || fb->zsbuf.texture || draw->clear_depth || draw->clear_stencil ||
       (draw->resolve && (draw->resolve[0] || draw->resolve[1])) ||
       (draw->discard & 0x200u) || !draw->color[0] || !draw->color[1]) return false;
   const struct rwa_texture *second = draw->color[1];
   /* A cached full-size attachment has already been initialized. It is
    * still unused by a proven primary-only draw. Widening takes the
    * ordinary barrier and preserves its prior contents, not a new clear. */
   if ((!second->dodge_needs_zero && (fb->width != 1440 || fb->height != 3168)) ||
       !second->has_res_templ || second->imported || second->storage_owner ||
       second->chroma || second->backing || second->device != device ||
       draw->color[0]->device != device || draw->color[0]->res == second->res ||
       fb->cbufs[0].format != PIPE_FORMAT_B8G8R8A8_UNORM ||
       fb->cbufs[1].format != PIPE_FORMAT_R16G16B16A16_FLOAT) return false;
   for (unsigned i = 0; i < 2; i++) {
      const struct pipe_surface *surface = &fb->cbufs[i];
      const struct pipe_resource *r = surface->texture;
      if (!r || draw->color[i]->res != r || surface->format != r->format ||
          r->target != PIPE_TEXTURE_2D || r->nr_samples > 1 || surface->nr_samples ||
          surface->first_layer || surface->last_layer || surface->level ||
          r->width0 != fb->width || r->height0 != fb->height ||
          r->array_size != 1 || r->depth0 != 1 || r->last_level) return false;
   }
   if (draw->discard & RWA_KEEP_PAIR) {
      if (device->dodge_layout_profile) {
         static unsigned pairs;
         if ((++pairs & 1023u) == 1)
            printf("dodge: AIR planned pairs %u at %ux%u\n", pairs, fb->width, fb->height);
      }
      return false;
   }
   return true;
}

/* Render-pass clears run without a pipeline or shader bindings. */""")
    change(clear, "   state_framebuffer(device, &fb);",
           "   state_framebuffer(device, &fb, mask == 1 && dodge_primary_layout(device, draw, &fb));")
    change(draw, "   state_framebuffer(device, &fb);", r"""   bool primary_shader = render->dodge_primary_output && fragment_cso == render->fs_cso;
   bool primary_layout = primary_shader && dodge_primary_layout(device, draw, &fb);
   state_framebuffer(device, &fb, primary_layout);
   if (device->dodge_layout_profile && fb.width == 1440 && fb.height == 3168 && fb.nr_cbufs == 2) {
      static unsigned total, masked, shader, eligible, bound, used, fp16, shared, views;
      masked += render->dodge_unused_second;
      shader += primary_shader;
      eligible += primary_layout;
      bound += device->bound.dodge_single_bound;
      if (draw->color[1]) {
         used += !draw->color[1]->dodge_needs_zero;
         fp16 += fb.cbufs[1].format == PIPE_FORMAT_R16G16B16A16_FLOAT;
         shared += draw->color[1]->imported;
         views += draw->color[1]->storage_owner != NULL;
      }
      if (++total == 8192) {
         printf("dodge: AIR native 8192 masked %u shader %u eligible %u bound %u initialized %u fp16 %u imported %u views %u\n",
                masked, shader, eligible, bound, used, fp16, shared, views);
         total = masked = shader = eligible = bound = used = fp16 = shared = views = 0;
      }
   }""")
    change(state, "state_framebuffer(struct rwa_device *device, const struct pipe_framebuffer_state *fb)",
           "state_framebuffer(struct rwa_device *device, const struct pipe_framebuffer_state *fb, bool primary)")
    # A later draw can use the second target. Take the same barrier and
    # unbind path as any other framebuffer change, then stay wide until
    # either attachment changes. Never narrow in the middle of a wide pass.
    change(state, """   if (b->fb_set && util_framebuffer_state_equal(&b->fb, fb))
      return;""", """   bool same = b->fb_set && util_framebuffer_state_equal(&b->fb, fb);
   if (same && (!b->dodge_single_bound || primary))
      return;""")
    change(state, """   device->pipe->set_framebuffer_state(device->pipe, fb);
   util_copy_framebuffer_state(&b->fb, fb);""", r"""   if (primary) {
      struct pipe_framebuffer_state one = *fb;
      one.nr_cbufs = 1;
      one.cbufs[1] = (struct pipe_surface){0};
      device->pipe->set_framebuffer_state(device->pipe, &one);
   } else {
      device->pipe->set_framebuffer_state(device->pipe, fb);
   }
   if (device->dodge_window_server && (primary || same)) {
      static unsigned binds, widened;
      if (same) widened++;
      if (primary && (++binds & 2047u) == 1)
         printf("dodge: AIR primary layout %u widened %u at %ux%u\n", binds, widened, fb->width, fb->height);
   }
   b->dodge_single_bound = primary;
   util_copy_framebuffer_state(&b->fb, fb);""")


def lower_fragment_angles(air: Path):
    """R86: six poster fragments each used five scalar inverse angles."""
    intrinsics = air / "air_intrinsics.c"
    code = Path(__file__).resolve().parents[1] / "userland/dodge_air_angles.inc"
    anchor = '#include "air_math_private.h"'
    atan2 = code.with_name("dodge_air_atan2.inc")
    change(intrinsics, anchor, anchor + r'''
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/sysctl.h>

/* Decide once per process, before generating NIR. Both alternatives
 * reach Mesa's normal NIR serialization and variant cache key. */
static bool
dodge_poster_five(void)
{
   static unsigned choice;
   unsigned known = __atomic_load_n(&choice, __ATOMIC_RELAXED);
   if (known) return known == 2;
   int saved = errno;
   const char *process = getprogname();
   bool use = process && !strcmp(process, "MercuryPosterExtension");
   if (use) {
      char args[1024] = {0};
      size_t size = sizeof(args);
      use = !sysctlbyname("kern.bootargs", args, &size, NULL, 0);
      args[sizeof(args) - 1] = 0;
      const char *required[] = {"dodge_perf=18", "dodge_gestures=1", "dodge_timing=1",
                                "dodge_direct=1", "dodge_ui_scale=4", "batt_dsp=4"};
      for (unsigned i = 0; use && i < ARRAY_SIZE(required); ++i) {
         const char *p = strstr(args, required[i]);
         size_t n = strlen(required[i]);
         use = p && (p == args || p[-1] == ' ') && (!p[n] || p[n] == ' ');
      }
   }
   if (__atomic_compare_exchange_n(&choice, &known, use ? 2u : 1u, false,
                                   __ATOMIC_RELAXED, __ATOMIC_RELAXED)) {
      if (use) printf("dodge: AIR poster five v1\n");
   } else {
      use = known == 2;
   }
   errno = saved;
   return use;
}

''' + atan2.read_text("utf-8") + "\n" + code.read_text("utf-8"))
    ordinary = '   } else if (!strcmp(op, "fast_atan2") || !strcmp(op, "atan2")) {'
    change(intrinsics, ordinary, r'''   } else if (argc == 2 && is_float && !strcmp(op, "fast_atan2") &&
              a[0]->bit_size == 32 && a[1]->bit_size == 32 &&
              a[0]->num_components == 1 && a[1]->num_components == 1 &&
              c->b.shader->info.stage == MESA_SHADER_FRAGMENT &&
              getprogname() && !strcmp(getprogname(), "MercuryPosterExtension")) {
      static unsigned reported;
      if (!__atomic_exchange_n(&reported, 1u, __ATOMIC_RELAXED))
         printf("dodge: AIR poster atan2 single reciprocal\n");
      r = dodge_fast_atan2(&c->b, a[0], a[1]);
''' + ordinary)
    fallback = '   } else if (!strcmp(op, "fast_asin") || !strcmp(op, "asin") ||'
    change(intrinsics, fallback, r'''   } else if (argc == 1 && is_float && a[0]->bit_size == 32 && a[0]->num_components == 1 &&
              c->b.shader->info.stage == MESA_SHADER_FRAGMENT &&
              (!strcmp(op, "fast_asin") || !strcmp(op, "fast_acos"))) {
      static unsigned reported;
      if (!__atomic_exchange_n(&reported, 1u, __ATOMIC_RELAXED))
         printf("dodge: AIR reduced float32 fragment angles\n");
      r = dodge_fast_angle(&c->b, a[0], !strcmp(op, "fast_acos"), dodge_poster_five());
''' + fallback)


def encode_faces(driver: Path):
    """Snapshot per-draw winding and culling, including in the poster GPU trace."""
    diag = driver / "annibalemetal_diag.inc"
    change(diag, "__attribute__((constructor)) static void\nrw_runtime_env(void)",
           """static bool dodge_poster_trace;

static bool
dodge_has_flag(const char *args, const char *key)
{
\tsize_t len = strlen(key);
\tconst char *p = strstr(args, key);
\treturn p && (p == args || p[-1] == ' ') && (!p[len] || p[len] == ' ');
}

__attribute__((constructor)) static void
rw_runtime_env(void)""")
    change(diag, "\tsize_t self_length = strlen(self);", r'''	size_t self_length = strlen(self);
	/* ExtensionKit does not inherit the compositor's launchd job. */
	if (!strcmp(self, "MercuryPosterExtension")) {
		char flags[1024] = {0};
		size_t count = sizeof(flags) - 1;
		if (!sysctlbyname("kern.bootargs", flags, &count, NULL, 0) &&
		    dodge_has_flag(flags, "dodge_gestures=1") && dodge_has_flag(flags, "dodge_timing=1") &&
		    dodge_has_flag(flags, "gpu_tl=1") && dodge_has_flag(flags, "gpu_log=1") &&
		    dodge_has_flag(flags, "xfm_log=1") &&
		    !getenv("FD_GPU_TRACEPOINT") && !getenv("ANNIBALE_PASS_TIMES") &&
		    !setenv("FD_GPU_TRACEPOINT", "-all,+render_pass,+compute,+blit,+nondraw,+tile_loads,+tile_stores", 0) &&
		    !setenv("ANNIBALE_PASS_TIMES", "1", 0)) {
			dodge_poster_trace = true;
			rw_print("dodge: poster GPU ranges enabled\n");
		}
	}''')
    encoder = driver / "annibalemetal_renderencoder.inc"
    # Preserve the paired ABI. The attachment masks occupy bits 0..15;
    # the batch planner uses 16. Clears never inherit face state.
    change(encoder, "@implementation AnnibaleMetalRenderEncoder {", """_Static_assert(MTLCullModeNone == 0 && MTLCullModeFront == 1 && MTLCullModeBack == 2 &&
    MTLWindingClockwise == 0 && MTLWindingCounterClockwise == 1 &&
    MTLPrimitiveTypeTriangle == 3 && MTLPrimitiveTypeTriangleStrip == 4, "Metal face state ABI");
@implementation AnnibaleMetalRenderEncoder {""")
    change(encoder, "\tuint8_t _loadAction[8];", "\tuint8_t _loadAction[8];\n\tunsigned _dodgeCull, _dodgeWinding;")
    change(encoder, "- (void)setCullMode:(NSUInteger)mode                  { (void)mode; }",
           "- (void)setCullMode:(NSUInteger)mode { if (mode <= MTLCullModeBack) _dodgeCull = (unsigned)mode; }")
    change(encoder, "- (void)setFrontFacingWinding:(NSUInteger)winding     { (void)winding; }",
           "- (void)setFrontFacingWinding:(NSUInteger)winding { if (winding <= MTLWindingCounterClockwise) _dodgeWinding = (unsigned)winding; }")
    change(encoder, "\twork->discards = _discards;\n\t_discards = 0;",
           "\twork->discards = _discards | (_dodgeCull << 17) | (_dodgeWinding << 19);\n\t_discards = 0;")
    change(encoder, "\twork->render = _pipeline;", r'''	if (dodge_poster_trace) {
		static unsigned samples;
		unsigned n = __atomic_fetch_add(&samples, 1u, __ATOMIC_RELAXED);
		if (n < 24 || (n & 2047u) == 0)
			rw_print("dodge: poster draw %u %ux%u prim %u count %u indexed %d instances %u "
			         "depth %d state %d cull %u winding %u\n",
			    n, (unsigned)[_color[0] width], (unsigned)[_color[0] height],
			    (unsigned)primitive, (unsigned)count, indexBuffer != nil, (unsigned)instances,
			    _depth != nil, _depthStencilState != nil, _dodgeCull, _dodgeWinding);
	}
	work->render = _pipeline;''')


def bind_faces(air: Path):
    """Reuse the validated pipeline's exact depth/clip/sample state in each variant."""
    create = air / "air_metal_render_create.inc"
    draw = air / "air_metal_render_draw.inc"
    code = Path(__file__).resolve().parents[1] / "userland/dodge_air_faces.inc"
    change(air / "air_metal_reflect_vertex.inc", "   void *blend, *dsa, *rast, *velem;",
           """   void *blend, *dsa, *rast, *velem;
   struct pipe_rasterizer_state dodge_raster;
   void *dodge_faces[10];""")
    start = "static bool\nrender_create_gallium_states("
    change(create, start, code.read_text(encoding="utf-8") + "\n" + start)
    change(create, """   render->rast = device->pipe->create_rasterizer_state(device->pipe,
      &(struct pipe_rasterizer_state){""", """   render->dodge_raster = (struct pipe_rasterizer_state){""")
    change(create, """         .multisample = samples > 1, .line_width = 1.0f });
   render->rast_scissor = device->pipe->create_rasterizer_state(device->pipe,
      &(struct pipe_rasterizer_state){
         .cull_face = PIPE_FACE_NONE, .half_pixel_center = 1, .bottom_edge_rule = 1,
         .depth_clip_near = 1, .depth_clip_far = 1, .clip_halfz = zs_format != 0,
         .clip_plane_enable = BITFIELD_MASK(render->vinfo.clip_distances),
         .multisample = samples > 1, .line_width = 1.0f, .scissor = 1 });""",
           """         .multisample = samples > 1, .line_width = 1.0f };
   render->rast = device->pipe->create_rasterizer_state(device->pipe, &render->dodge_raster);
   struct pipe_rasterizer_state clipped = render->dodge_raster;
   clipped.scissor = 1;
   render->rast_scissor = device->pipe->create_rasterizer_state(device->pipe, &clipped);""")
    change(create, """   if (render->rast_scissor) {
      pipe->delete_rasterizer_state(pipe, render->rast_scissor);
   }
   if (render->rast) {
      pipe->bind_rasterizer_state(pipe, NULL);
      pipe->delete_rasterizer_state(pipe, render->rast);
   }""", "   dodge_release_faces(render, pipe);")
    change(draw, "   void *fragment_cso = render->fs_cso;", """   void *raster = dodge_face_state(render, draw);
   if (!raster) {
      say(why, why_size, "could not create the requested Metal face state");
      return -1;
   }
   void *fragment_cso = render->fs_cso;""")
    change(draw, "draw->scissor != NULL ? render->rast_scissor : render->rast,", "raster,")


def specialize_index_range(air: Path):
    """Preserve Metal's bounds check while reducing both unsigned index widths in parallel."""
    reflect = air / "air_metal_reflect_vertex.inc"
    source = reflect.read_text("utf-8")
    start = source.index("static void\nindex_range(")
    old = source[start:source.index("/* What a stage expects", start)]
    if old.count("if (v == restart)") != 1 or "min <= max ? min : 0" not in old:
        raise RuntimeError("unexpected AIR index bounds")
    helper = Path(__file__).resolve().parents[1] / "userland/dodge_indices.h"
    change(reflect, old, helper.read_text("utf-8") + "\n\n")
    change(air / "air_metal_resource_private.h", "   bool software, dodge_window_server, dodge_layout_profile;",
           """   bool software, dodge_window_server, dodge_layout_profile, dodge_poster_profile;
   unsigned dodge_index_draws, dodge_index_16;
   uint64_t dodge_indices, dodge_index_time, dodge_index_peak;""")
    change(air / "air_metal.c", '   device->dodge_layout_profile = layout_trace && !strcmp(layout_trace, "1");',
           """   device->dodge_layout_profile = layout_trace && !strcmp(layout_trace, "1");
   const char *poster_trace = !software && getprogname() && !strcmp(getprogname(), "MercuryPosterExtension")
      ? getenv("ANNIBALE_PASS_TIMES") : NULL;
   device->dodge_poster_profile = poster_trace && !strcmp(poster_trace, "1");""")
    draw = air / "air_metal_render_draw.inc"
    change(draw, """      index_range((const uint8_t *)rwa_buffer_map(draw->index_buffer) +
                  draw->index_buffer_offset, draw->vertex_count, index_size, &min_index,
                  &max_index);""", r"""      bool sample_indices = device->dodge_poster_profile && draw->vertex_count >= 4096;
      uint64_t start_indices = sample_indices ? device_us() : 0;
      dodge_index_range((const uint8_t *)rwa_buffer_map(draw->index_buffer) +
                        draw->index_buffer_offset, draw->vertex_count, index_size, &min_index, &max_index);
      if (sample_indices) {
         uint64_t elapsed = device_us() - start_indices;
         device->dodge_index_16 += index_size == 2;
         device->dodge_indices += draw->vertex_count;
         device->dodge_index_time += elapsed;
         device->dodge_index_peak = MAX2(device->dodge_index_peak, elapsed);
         if (++device->dodge_index_draws == 512) {
            printf("dodge: AIR mesh 512 u16 %u indices %llu total %llu peak %llu us\n",
                   device->dodge_index_16, (unsigned long long)device->dodge_indices,
                   (unsigned long long)device->dodge_index_time, (unsigned long long)device->dodge_index_peak);
            device->dodge_index_draws = device->dodge_index_16 = 0;
            device->dodge_indices = device->dodge_index_time = device->dodge_index_peak = 0;
         }
      }""")


def patch_air(air: Path):
    bind_faces(air)
    lower_fragment_angles(air)
    fold_initial_clear(air)
    patch_dodge_memory.patch_air(air, change)
    patch_dodge_icons.patch_air(air, change)
    anchor = "const char *\nrwa_device_name(struct rwa_device *device)"
    change(air / "air_metal.c", anchor, """/* Dedicated test context only. Commands carry a shape and a mode,
 * never a resource, GPU address or command stream from the caller. */
#ifdef GALLIUM_FREEDRENO
unsigned fd_dodge_pair_control(struct pipe_context *, unsigned, unsigned);
#endif
__attribute__((visibility("default")))
unsigned rwa_dodge_pair_v1(struct rwa_device *device, unsigned mode, unsigned shape);

unsigned
rwa_dodge_pair_v1(struct rwa_device *device, unsigned mode, unsigned shape)
{
#ifdef GALLIUM_FREEDRENO
   RWA_LOCKED;
   const char *client = getprogname(), *trial = getenv("DODGE_OFFSCREEN");
   if (device && !device->software && client && !strcmp(client, "dodge-offscreen") &&
       trial && !strcmp(trial, "pair-v1"))
      return fd_dodge_pair_control(device->pipe, mode, shape);
#endif
   return 0;
}

""" + anchor)
    bind = air / "air_metal_bind.inc"
    draw = air / "air_metal_render_draw.inc"
    compute = air / "air_metal_dispatch.inc"
    # R53 sampled snprintf under the AIR draw lock. A successful draw
    # needs none of these labels. Keep the original error text and sizes.
    args = air / "air_metal_argbuf.inc"
    change(args, """                 const char *what, char *why, size_t why_size)
{
   if (offset > b->size) {""", """                 const char *member, char *why, size_t why_size)
{
   if (offset <= b->size &&
       (r->kind != AIR_RESOURCE_DEVICE_BUFFER || offset % device->ssbo_offset_align == 0))
      return 0;
   char what[192];
   if (member)
      snprintf(what, sizeof(what), "the buffer encoded at id %u of the argument buffer at "
                                   "Metal buffer index %u (member `%s`)", r->argbuf_id,
               r->argbuf_set, member);
   else
      snprintf(what, 96, "buffer %u of %s", r->index, name);
   if (offset > b->size) {""")
    change(args, """      char what[192];

      snprintf(what, sizeof(what), "the buffer encoded at id %u of the argument buffer at "
                                   "Metal buffer index %u (member `%s`)", r->argbuf_id,
               r->argbuf_set, member);
      if (buffer_offset_ok(sl->buffer->device, r, sl->buffer, sl->offset, name, what, why,""",
           "      if (buffer_offset_ok(sl->buffer->device, r, sl->buffer, sl->offset, name, member, why,")
    change(bind, "            char what[96];\n\n            if (direct_buffer_offset(",
           "            if (direct_buffer_offset(")
    change(bind, """            snprintf(what, sizeof(what), "buffer %u of %s", r->index, name);
            if (buffer_offset_ok(b->device, r, b, moffset, name, what, why, why_size) != 0)""",
           "            if (buffer_offset_ok(b->device, r, b, moffset, name, NULL, why, why_size) != 0)")
    change(draw, "      char what[48];\n      if (render->shape.color_format[i]", """      static const char *const labels[] = {
         "colour attachment 0", "colour attachment 1", "colour attachment 2", "colour attachment 3",
         "colour attachment 4", "colour attachment 5", "colour attachment 6", "colour attachment 7",
      };
      _Static_assert(PIPE_MAX_COLOR_BUFS <= ARRAY_SIZE(labels), "attachment labels");
      if (render->shape.color_format[i]""")
    change(draw, """      snprintf(what, sizeof(what), "colour attachment %u", i);
      if (!attachment_shape_fits(t, samples, what, why, why_size))""",
           "      if (!attachment_shape_fits(t, samples, labels[i], why, why_size))")
    # bind_stage allocates per stage. Render does not unbind the state
    # cache between draws, so it must release the temporary upload itself.
    # The binding patch initializes the inline area on its first use.
    change(bind, "   void *const_win;\n};", """   void *const_win;
   _Alignas(16) unsigned char dodge_constants[256];
};

static void
dodge_release_constants(const struct rwa_bound *bound)
{
   if (bound->const_win && bound->const_win != bound->dodge_constants)
      free(bound->const_win);
}""")
    change(bind, "      bound->const_win = calloc(1, info->const_win_size);",
           """      bound->const_win = info->const_win_size <= sizeof(bound->dodge_constants)
         ? bound->dodge_constants : calloc(1, info->const_win_size);""")
    change(bind, "   free(bound->const_win);\n   if (bound->num_views)",
           "   dodge_release_constants(bound);\n   if (bound->num_views)")
    change(draw, "unbind:\n   /* The framebuffer,", """unbind:
   dodge_release_constants(&vbound);
   dodge_release_constants(&fbound);
   /* The framebuffer,""")
    change(compute, "name, &bound, why, why_size) != 0)\n      return -1;",
           """name, &bound, why, why_size) != 0) {
      dodge_release_constants(&bound);
      return -1;
   }""")
    # No phase aggregation or periodic printf/fflush while draw_mark is
    # disabled. Preserve FD_PERF_DRAW=1 for genuine phase measurements.
    change(bind, "   bind_phase_us[phase] += draw_mark() - began;",
           "   if (began) bind_phase_us[phase] += draw_mark() - began;")
    change(bind, "   if (++bind_phase_calls != 512) {",
           "   if (!began) return;\n   if (++bind_phase_calls != 512) {")
    change(bind, "   bind_phase_resources += info->num_resources;",
           "   if (entry) bind_phase_resources += info->num_resources;")
    change(draw, "   if (!draw_phase_marks_on)", "   if (!began || !draw_phase_marks_on)")
    change(draw, "   whole += draw_mark() - began;",
           "   if (!began) return;\n   whole += draw_mark() - began;")
    change(draw, "      draw_phase_verts += sc.count;", "      if (began) draw_phase_verts += sc.count;")
    # Each set_blend_color dirties a hardware state group even for the
    # default transparent black. Keep the exact bits, including signed zero.
    state = air / "air_metal_state.inc"
    change(air / "air_metal_resource_private.h", "   bool fb_set, viewport_set, stencil_set, scissor_set;",
           """   bool fb_set, viewport_set, stencil_set, scissor_set, blend_color_set;
   struct pipe_blend_color blend_color;""")
    change(state, "   b->viewport_set = b->stencil_set = b->scissor_set = false;",
           "   b->blend_color_set = b->viewport_set = b->stencil_set = b->scissor_set = false;")
    change(draw, "      pipe->set_blend_color(pipe, &bc);", """      struct rwa_bound_state *b = &device->bound;
      if (!b->blend_color_set || memcmp(b->blend_color.color, bc.color, sizeof(bc.color))) {
         pipe->set_blend_color(pipe, &bc);
         b->blend_color = bc;
         b->blend_color_set = true;
      }""")
    # The A830 sampler barrier already flushes the context. Unbinding
    # empty views between that and set_framebuffer_state emits no work.
    # Leave the barrier, unbind and final command-buffer fence in place.
    change(state, """      device->pipe->flush(device->pipe, NULL, 0);
   }
   device->pipe->set_framebuffer_state(device->pipe, fb);""",
           """      if (device->software || !device->pipe->texture_barrier)
         device->pipe->flush(device->pipe, NULL, 0);
   }
    device->pipe->set_framebuffer_state(device->pipe, fb);""")
    bind_used_colors(air)
    patch_dodge_access.patch(air, change)
    patch_dodge_bindings.patch(air, change)
    specialize_index_range(air)
    patch_dodge_fp16.patch_air(air, change)


def track_tile_inputs(fd: Path):
    """Prove which color attachments a completed A830 batch can leave in memory."""
    # fd6_image reserves descriptors for ALL the attachments on any fetch.
    # The lowered texture operand, not the number of descriptors, identifies
    # the attachment this shader actually reads. Accumulate every fetch in
    # the variant's serialized fragment state. Dynamic indices veto both.
    ir3 = fd.parents[2] / "freedreno/ir3"
    change(ir3 / "ir3_shader.h", "         enum gl_frag_depth_layout depth_layout;\n      } fs;",
           """         enum gl_frag_depth_layout depth_layout;
         uint8_t dodge_fb_reads;
      } fs;""")
    compiler = ir3 / "ir3_compiler_nir.c"
    change(compiler, """         nir_src tex_src = tex->src[base_index].src;

         if (nir_src_is_const(tex_src)) {
            texture = create_immed_typed(b,""", """         nir_src tex_src = tex->src[base_index].src;

         if (nir_src_is_const(tex_src)) {
            uint64_t target = nir_src_as_uint(tex_src);
            ctx->so->fs.dodge_fb_reads |= target < 2 ? (1u << target) : 3u;
            texture = create_immed_typed(b,""")
    change(compiler, """            texture = create_immed_typed(
               b, ctx->compiler->options.bindless_fb_read_slot, TYPE_U32);""",
           """            ctx->so->fs.dodge_fb_reads = 3;
            texture = create_immed_typed(
               b, ctx->compiler->options.bindless_fb_read_slot, TYPE_U32);""")
    change(compiler, "         /* Otherwise append a sampler to be patched into the texture",
           """         ctx->so->fs.dodge_fb_reads = 3;
         /* Otherwise append a sampler to be patched into the texture""")
    change(fd / "freedreno_batch.h", "   bool prev_draw_read_fb;", """   bool prev_draw_read_fb;
   unsigned dodge_masked_draws[2], dodge_known_draws, dodge_reads;""")
    draw = fd / "freedreno_draw.c"
    if "if (!cbuf_written(ctx, i)) {" not in draw.read_text(encoding="utf-8"):
        raise RuntimeError("expected the upstream per-attachment write mask patch")
    change(draw, "   batch->num_draws++;\n   batch->subpass->num_draws++;", """   batch->num_draws++;
   batch->subpass->num_draws++;
   if (batch->framebuffer.nr_cbufs == 2) {
      for (unsigned i = 0; i < 2; i++)
         batch->dodge_masked_draws[i] += !cbuf_written(ctx, i);
   }""")
    # Count the actual variant for every draw, including when it did not
    # change. An aborted draw cannot contribute positive evidence.
    change(fd / "a6xx/fd6_draw.cc", "   ctx->batch->prev_draw_read_fb = emit.fs->fb_read;", """   ctx->batch->prev_draw_read_fb = emit.fs->fb_read;
   if (CHIP == A8XX && ctx->batch->framebuffer.nr_cbufs == 2) {
      unsigned reads = emit.fs->fs.dodge_fb_reads;
      if (emit.fs->fb_read == (reads != 0) && emit.fs->fb_read == emit.fs->fs.uses_fbfetch_output) {
         ctx->batch->dodge_known_draws++;
         ctx->batch->dodge_reads |= reads;
      }
   }""")
    change(fd / "a6xx/fd6_gmem.cc", """prepare_tile_setup(struct fd_batch *batch)
{
   if (batch->restore) {""", """prepare_tile_setup(struct fd_batch *batch)
{
   /* Do not alter stores, fetch descriptors, barriers or ownership.
    * A missing resolve bit alone does not rule out a prior write. */
   const struct pipe_framebuffer_state *fb = &batch->framebuffer;
   const bool fetch = batch->dodge_reads != 0;
   if (CHIP == A8XX && batch->num_draws && batch->dodge_known_draws == batch->num_draws &&
       batch->dodge_reads < 3 && fetch == !!(batch->gmem_reason & FD_GMEM_FB_READ) &&
       fetch == !!fd_patch_num_elements(&batch->fb_read_patches) &&
       fb->nr_cbufs == 2 && fb->samples == 1 && !fb->zsbuf.texture &&
       !fb->cbufs[0].nr_samples && !fb->cbufs[1].nr_samples &&
       fb->cbufs[0].texture && fb->cbufs[1].texture &&
       fb->cbufs[0].texture != fb->cbufs[1].texture &&
       fd_resource(fb->cbufs[0].texture)->bo != fd_resource(fb->cbufs[1].texture)->bo &&
       fb->cbufs[0].texture->nr_samples <= 1 && fb->cbufs[1].texture->nr_samples <= 1 &&
       (fb->cbufs[0].format == PIPE_FORMAT_B8G8R8A8_UNORM ||
        fb->cbufs[0].format == PIPE_FORMAT_R16G16B16A16_FLOAT ||
        fb->cbufs[0].format == PIPE_FORMAT_R16G16_UINT) &&
       fb->cbufs[1].format == PIPE_FORMAT_R16G16B16A16_FLOAT) {
      for (unsigned i = 0; i < 2; i++) {
         const unsigned bit = PIPE_CLEAR_COLOR0 << i;
         if (!(batch->restore & bit) || (batch->dodge_reads & (1u << i)) ||
             batch->dodge_masked_draws[i] != batch->num_draws ||
             ((batch->resolve | batch->cleared) & bit) ||
             !(batch->resolve & (PIPE_CLEAR_COLOR0 << (1u - i)))) continue;
         batch->restore &= ~bit;
         static unsigned reported;
         const unsigned flag = 1u << (i + 2u * fetch);
         if (!(__atomic_load_n(&reported, __ATOMIC_RELAXED) & flag) &&
             !(__atomic_fetch_or(&reported, flag, __ATOMIC_RELAXED) & flag)) {
            if (i)
               printf("dodge: skipped unused FP16 tile load %ux%u reads %u\\n",
                      fb->width, fb->height, batch->dodge_reads);
            else
               printf("dodge: skipped masked color0 tile load %ux%u reads %u\\n",
                      fb->width, fb->height, batch->dodge_reads);
         }
      }
   }
   if (batch->restore) {""")


def graphics_pressure(ir3: Path):
    """Restrict extra register headroom, not the registers a program needs."""
    src = ir3 / "ir3_ra.c"
    budget = (Path(__file__).resolve().parents[1] / "userland/dodge_ir3_budget.h").read_text("utf-8")
    change(src, "static unsigned\ncalc_target_full_pressure(",
           "#include <stdio.h>\n#include <stdlib.h>\n" + budget + "\nstatic unsigned\ncalc_target_full_pressure(")
    change(src, "   while (target <= RA_FULL_SIZE / (2 * 4) &&", r"""   const struct ir3_compiler *hw = v->compiler;
   if (hw->gen == 8 && hw->dev_id && hw->dev_id->chip_id == 0x44050001ull &&
       hw->reg_size_vec4 == 96 && !double_threadsize && reg_count &&
       (v->type == MESA_SHADER_VERTEX || v->type == MESA_SHADER_FRAGMENT)) {
      unsigned old_target = target_waves;
      target_waves = dodge_graphics_waves(old_target, reg_dependent_max_waves,
         ir3_shader_branchstack_hw(v), hw->branchstack_size, hw->info->fibers_per_sp,
         hw->info->threadsize_base, hw->info->wave_granularity);
      if (target_waves != old_target) {
         const char *profile = getenv("ANNIBALE_PASS_TIMES");
         if (profile && profile[0] == '1' && !profile[1]) {
            static unsigned changes;
            unsigned n = __atomic_add_fetch(&changes, 1u, __ATOMIC_RELAXED);
            if (!(n & (n - 1)))
               printf("dodge: IR3 graphics budgets %u pressure %u waves %u to %u\n",
                      n, reg_count, old_target, target_waves);
         }
      }
   }

   while (target <= RA_FULL_SIZE / (2 * 4) &&""")


def patch_freedreno(fd: Path):
    """Choose the A830 render path only after the last draw in a batch."""
    barrier = (fd / "a6xx/fd6_barrier.cc").read_text(encoding="utf-8")
    sampler = barrier.split("if (flags & PIPE_TEXTURE_BARRIER_SAMPLER) {", 1)[1].split("\n   }", 1)[0]
    if "pctx->flush(pctx, NULL, 0);\n      return;" not in sampler:
        raise RuntimeError("AIR requires the synchronous submission of the freedreno sampler barrier")
    track_tile_inputs(fd)
    patch_dodge_memory.patch_freedreno(fd, change)
    patch_dodge_fp16.patch_freedreno(fd, change)
    patch_dodge_icons.patch_freedreno(fd, change)
    patch_dodge_import.patch(fd, change)
    patch_dodge_views.patch(fd, change)
    patch_dodge_roles.patch(fd, change)
    graphics_pressure(fd.parents[2] / "freedreno/ir3")
    patch_dodge_schedule.patch(fd.parents[2] / "freedreno/ir3", change)
    # R55's expanded sysmem path increased GPU wait on the Today turn.
    # Keep the standard tuner. Elide an identical vertex fetch descriptor
    # only when the driver already tracks this resource in this draw batch.
    change(fd / "freedreno_state.c", """   struct fd_vertexbuf_stateobj *so = &ctx->vtx.vertexbuf;
   int i;""", """   struct fd_vertexbuf_stateobj *so = &ctx->vtx.vertexbuf;
   unsigned i;

   if (ctx->screen->gen == 8 && vb && count == 1 && so->enabled_mask == 1 &&
       !vb[0].is_user_buffer && vb[0].buffer.resource &&
       vb[0].buffer.resource == so->vb[0].buffer.resource &&
       vb[0].buffer_offset == so->vb[0].buffer_offset &&
       ctx->batch && !ctx->batch_nondraw && !ctx->last.dirty &&
       !(ctx->dirty & (FD_DIRTY_VTXSTATE | FD_DIRTY_VTXBUF)) &&
       !needs_dirty_resource(ctx, vb[0].buffer.resource, false))
      return;""")


def optimize_targets(file: Path):
    text = file.read_text(encoding="utf-8")
    for name in ("libannibalemetal.dylib", "AnnibaleMetal"):
        start = text.index(f'"name": "{name}",')
        end = text.index("\n    },", start)
        target = text[start:end]
        if target.count('"-O1"') != 1 or '"{DRV}/annibalemetal.m"' not in target:
            raise RuntimeError(f"unexpected {name} compiler flags")
        text = text[:start] + target.replace('"-O1"', '"-O2"') + text[end:]
    file.write_text(text, encoding="utf-8")


def motion_profile(rate: Path):
    """Allow the upstream run-loop sampler during a bounded direct-display experiment."""
    # touch_lat=1 switches to the copy path. Keep it off for a direct trial.
    # Require the existing test and motion options together and stop sampling
    # when the gesture window expires. Leave stock timing-only runs alone.
    change(rate, "static unsigned xfm_active_touches;", """static atomic_uint xfm_active_touches;
static int dodge_motion_profile;
static _Atomic(uint64_t) dodge_down_us, dodge_lift_us;""")
    change(rate, "        if (!xfm_active_touches)\n            atomic_fetch_add_explicit(&xfm_gesture, 1, memory_order_relaxed);",
           """        if (!xfm_active_touches) {
            if (dodge_motion_profile) {
                atomic_store(&dodge_lift_us, 0);
                atomic_store(&dodge_down_us, dl_micros());
            }
            atomic_fetch_add_explicit(&xfm_gesture, 1, memory_order_relaxed);
        }""")
    change(rate, "    if (active_before && !xfm_active_touches) xfm_schedule_settle_flush();",
           """    if (active_before && !xfm_active_touches) {
        if (dodge_motion_profile) atomic_store(&dodge_lift_us, dl_micros());
        xfm_schedule_settle_flush();
    }""")
    change(rate, "static volatile uint64_t turn_began;", "static _Atomic(uint64_t) turn_began;")
    change(rate, """    if (!sb26_boot_arg_present("touch_lat=1")) {
        return;
    }""", """    dodge_motion_profile = xfm_log && sb26_boot_arg_present("dodge_timing=1") &&
        sb26_boot_arg_present("dodge_gestures=1");
    if (!dodge_motion_profile && !sb26_boot_arg_present("touch_lat=1")) return;""")
    change(rate, "    uint64_t said_turn = 0, next_ms = 25;",
           """    uint64_t said_turn = 0, next_ms = 25;
    /* Long swipes must not exhaust the tap-release budget before a launch. */
    unsigned remaining[] = {160, 96, 64}, gesture = 0, used = 0;""")
    change(rate, """        usleep(5000);
        uint64_t began = turn_began;""", """        usleep(5000);
        unsigned phase = 0;
        if (dodge_motion_profile) {
            uint64_t now = dl_micros();
            if (!(remaining[0] || remaining[1] || remaining[2]) || now >= 1200000000ull) return NULL;
            unsigned current = atomic_load(&xfm_gesture);
            if (!current) continue;
            if (current != gesture) {
                gesture = current;
                used = 0;
            }
            if (!atomic_load(&xfm_active_touches)) {
                uint64_t lift = atomic_load(&dodge_lift_us), down = atomic_load(&dodge_down_us);
                if (!lift || !down || lift < down || now < lift || now - lift >= 900000 || used >= 24) continue;
                phase = lift - down <= 160000 ? 2 : 1;
            }
            if (!remaining[phase]) continue;
        }
        uint64_t began = turn_began;""")
    change(rate, "            stall_say(main_thread, ms);", """            if (dodge_motion_profile) {
                if (turn_began != began || atomic_load(&xfm_gesture) != gesture) continue;
                remaining[phase]--;
                if (phase) used++;
            }
            stall_say(main_thread, ms, began, gesture, phase);""")
    change(rate, "stall_say(thread_t thread, uint64_t ms)",
           "stall_say(thread_t thread, uint64_t ms, uint64_t began, unsigned gesture, unsigned phase)")
    change(rate, "    if (thread_suspend(thread) != KERN_SUCCESS) {", """    unsigned long long sampled = 0, read_us = 0, cpu_us = 0;
    unsigned run_state = 0;
    if (dodge_motion_profile) {
        /* Capture the state BEFORE suspending. TH_RUN also includes a thread
         * waiting to be scheduled. Only the counter delta measures CPU time. */
        thread_basic_info_data_t info;
        mach_msg_type_number_t n = THREAD_BASIC_INFO_COUNT;
        sampled = dl_micros();
        if (thread_info(thread, THREAD_BASIC_INFO, (thread_info_t)&info, &n) == KERN_SUCCESS &&
            n == THREAD_BASIC_INFO_COUNT && info.run_state >= 1 && info.run_state <= 5) {
            cpu_us = ((uint64_t)info.user_time.seconds + info.system_time.seconds) * 1000000ull +
                info.user_time.microseconds + info.system_time.microseconds;
            run_state = (unsigned)info.run_state;
        }
        read_us = dl_micros() - sampled;
        if (turn_began != began || atomic_load(&xfm_gesture) != gesture ||
            (!!atomic_load(&xfm_active_touches) != (phase == 0))) return;
    }
    if (thread_suspend(thread) != KERN_SUCCESS) {""")
    change(rate, "    thread_resume(thread);", """    int same_turn = !dodge_motion_profile || turn_began == began;
    thread_resume(thread);
    if (!same_turn) return;""")
    change(rate, '    at = snprintf(line, sizeof(line), "tl: t %llu", (unsigned long long)ms);',
           '''    at = dodge_motion_profile ?
        snprintf(line, sizeof(line), "dodge: turn %llu at %llu cpu1 %u %u %llu %llu %llu %u",
            (unsigned long long)ms, sampled, gesture, phase,
            (unsigned long long)(began * timebase.numer / timebase.denom / 1000), read_us, cpu_us, run_state) :
        snprintf(line, sizeof(line), "tl: t %llu", (unsigned long long)ms);''')
    change(rate, '    fprintf(stderr, "sb26: stall_watch: main loop observer installed for touch_lat=1\\n");',
           '''    fprintf(stderr, "sb26: stall_watch: main loop observer installed for %s\\n",
        dodge_motion_profile ? "dodge direct motion" : "touch_lat=1");''')


def patch(driver: Path) -> None:
    patch_dodge_memory.patch_driver(driver, change)
    encode_faces(driver)
    compact_stitching(driver)
    patch_dodge_variants.patch(driver, change)
    file = driver / "annibalemetal_commandbuffer_submit.inc"
    text = file.read_text(encoding="utf-8")
    first = text.index("\tfor (AnnibaleMetalWork *mark in _work)")
    last = text.index("\tpthread_once(&rw_watch_once", first)
    marks = text[first:last]
    if marks.count("rw_surface_commit_mark(") != 5:
        raise RuntimeError("unexpected Metal resource list")
    # All five mark sites still participate. Collisions merely repeat a
    # mark; never use the index as an identity or cache it across commits.
    marks = marks.replace("rw_surface_commit_mark(", "dodge_mark(")
    marks = marks.replace("mark->color[i], this_commit", "mark->color[i], YES")
    marks = marks.replace("mark->resolve[i], this_commit", "mark->resolve[i], YES")
    marks = marks.replace(", this_commit);", ", NO);")
    text = text[:first] + r'''	/* Do not take the completion mutex once per layer when a set of
	 * passes reuses the same attachments. Resources live through commit. */
	id dodge_seen[128] = { nil };
	BOOL dodge_present = NO;
	static dispatch_once_t dodge_once;
	static BOOL dodge_all, dodge_deferred;
	dispatch_once(&dodge_once, ^{
		const char *setting = getenv("DODGE_PRESENT_SYNC");
		dodge_all = setting && !strcmp(setting, "always");
		dodge_deferred = setting && !strcmp(setting, "deferred");
	});
	BOOL dodge_sync = dodge_all || (on_defer_q && dodge_deferred);
	struct rwa_fence *dodge_fence = NULL;
#define dodge_mark(obj, output) do { \
	id texture = (obj); \
	if (!texture) break; \
	uintptr_t bits = (uintptr_t)texture; \
	unsigned index = (unsigned)(((bits >> 4) ^ (bits >> 12)) & 127); \
	if (dodge_seen[index] && dodge_seen[index] != texture) index ^= 1; \
	if (dodge_seen[index] != texture) { \
		dodge_seen[index] = texture; \
		rw_surface_commit_mark(texture, this_commit); \
	} \
	if ((output) && dodge_sync && !dodge_present && \
	    [texture isKindOfClass:[AnnibaleMetalTexture class]] && \
	    [(id<MTLTexture>)texture width] == 1440 && [(id<MTLTexture>)texture height] == 3168 && \
	    [(id<MTLTexture>)texture pixelFormat] == MTLPixelFormatBGRA8Unorm && \
	    [texture respondsToSelector:sel_registerName("iosurface")] && \
	    ((void *(*)(id, SEL))objc_msgSend)(texture, sel_registerName("iosurface"))) dodge_present = YES; \
} while (0)
''' + marks + "#undef dodge_mark\n" + text[last:]
    for anchor, extra in [
        ("\t\t\tsubmission_fence = mesa.fence_take([[_queue device] mesaDevice]);",
         r'''
			if (dodge_present && submission_fence && mesa.fence_wait && mesa.fence_release)
				dodge_fence = mesa.fence_take(yield_device);'''),
        ("\t[self annibaleCompleteLater:this_commit fence:submission_fence];",
         r'''
	/* Independent reference to the final flush only. Never wait under the
	 * commit lock or for unrelated work submitted after this buffer. */
	if (dodge_fence) {
		int rc = mesa.fence_wait(yield_device, dodge_fence);
		mesa.fence_release(yield_device, dodge_fence);
		static unsigned logged;
		if (!__atomic_exchange_n(&logged, 1u, __ATOMIC_RELAXED) || rc)
			rw_print("dodge: native Metal output fence %u result %d\n", this_commit, rc);
	}'''),
    ]:
        if text.count(anchor) != 1:
            raise RuntimeError("unexpected Metal flush path")
        text = text.replace(anchor, anchor + extra)
    file.write_text(text, encoding="utf-8")
    plan_color_runs(driver)
    fast_submit(driver)
    index_render_cache(driver)
    scene_prewarm(driver)
    compact_work(driver)
    draw_scratch(driver)
    patch_dodge_icons.patch_driver(driver, change)
    compositor_gaps(driver)
    recording_costs(driver)
    patch_dodge_fp16.patch_driver(driver, change)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--freedreno":
        patch_freedreno(Path(sys.argv[2]))
        sys.exit(0)
    patch(Path(sys.argv[1]))
    if len(sys.argv) == 3:
        air = Path(sys.argv[2])
        userland = air.parents[2] / "userland"
        patch_air(air)
        optimize_targets(userland / "compile_targets.py")
        motion_profile(userland / "src/inject/inject_sb26_rate.c")
