"""Specialize the pinned Metal command buffer for the OnePlus compositor."""
from pathlib import Path
import sys


def change(file: Path, old: str, new: str):
    source = file.read_text(encoding="utf-8")
    if source.count(old) != 1:
        raise RuntimeError(f"unexpected Metal anchor in {file.name}: {old[:72]}")
    file.write_text(source.replace(old, new), encoding="utf-8")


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

/* Preserve application-selected handler queues. Only the two system
 * compositors get interactive scheduling for the driver's own workers. */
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

static dispatch_queue_t
dodge_serial(const char *name)
{
\tdispatch_queue_attr_t attr = DISPATCH_QUEUE_SERIAL;
\tif (dodge_compositor())
\t\tattr = dispatch_queue_attr_make_with_qos_class(attr, QOS_CLASS_USER_INTERACTIVE, 0);
\treturn dispatch_queue_create(name, attr);
}""")
    for file, name in ((submit, "eventwait"), (completion, "handlers")):
        change(file, f'dispatch_queue_create("annibale.metal.{name}", DISPATCH_QUEUE_SERIAL)',
               f'dodge_serial("annibale.metal.{name}")')
    change(completion, '\tpthread_setname_np("annibale.metal.completion");',
           '''\tpthread_setname_np("annibale.metal.completion");
\tif (dodge_compositor()) (void)pthread_set_qos_class_self_np(QOS_CLASS_USER_INTERACTIVE, 0);''')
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
    change(completion, 'if (!wait_failed && probe_budget < 128) {',
           'if (!wait_failed && probe_budget < 128 && !dodge_compositor()) {')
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


def patch_air(air: Path):
    bind = air / "air_metal_bind.inc"
    draw = air / "air_metal_render_draw.inc"
    compute = air / "air_metal_dispatch.inc"
    # bind_stage allocates per stage. Render does not unbind the state
    # cache between draws, so it must release the temporary upload itself.
    # The caller zero-initializes each rwa_bound, including its inline area.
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


def patch(driver: Path) -> None:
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
    fast_submit(driver)


if __name__ == "__main__":
    patch(Path(sys.argv[1]))
    if len(sys.argv) == 3:
        patch_air(Path(sys.argv[2]))
        optimize_targets(Path(sys.argv[2]).parents[2] / "userland/compile_targets.py")
