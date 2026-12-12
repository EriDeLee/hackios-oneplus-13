"""Specialize the pinned Metal command buffer for the OnePlus compositor."""
from pathlib import Path
import sys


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
	id dodge_seen[64] = { nil };
	BOOL dodge_present = NO;
	const char *setting = getenv("DODGE_PRESENT_SYNC");
	BOOL dodge_sync = setting && (!strcmp(setting, "always") ||
	    (on_defer_q && !strcmp(setting, "deferred")));
	struct rwa_fence *dodge_fence = NULL;
#define dodge_mark(obj, output) do { \
	id texture = (obj); \
	if (!texture) break; \
	unsigned index = (unsigned)(((uintptr_t)texture >> 4) & 63); \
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


if __name__ == "__main__":
    patch(Path(sys.argv[1]))
