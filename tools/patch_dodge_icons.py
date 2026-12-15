"""Expire already retired icon images in the gap between UI requests."""
from pathlib import Path


def patch_driver(driver: Path, change):
    mesa = driver / "annibalemetal_mesa.inc"
    command = driver / "annibalemetal_commandbuffer.inc"
    submit = driver / "annibalemetal_commandbuffer_submit.inc"
    change(mesa, "\tstruct rwa_device *(*device_open)(char *, size_t);",
           """	bool dodge_icon_trace;
	unsigned (*dodge_icon_expire)(void);
	struct rwa_device *(*device_open)(char *, size_t);""")
    anchor = '\t*(void **)&mesa.dodge_allocated = dlsym(mesa.handle, "rwa_dodge_allocated");'
    change(mesa, anchor, anchor + r'''
	const char *expiry = getenv("DODGE_ICON_EXPIRY");
	mesa.dodge_icon_trace = expiry && (!strcmp(expiry, "observe") || !strcmp(expiry, "trace")) &&
	    getprogname() && !strcmp(getprogname(), "iconservicesagent");
	if (expiry && (!strcmp(expiry, "idle") || !strcmp(expiry, "trace")) &&
	    getprogname() && !strcmp(getprogname(), "iconservicesagent"))
		*(void **)&mesa.dodge_icon_expire = dlsym(mesa.handle, "rwa_dodge_icon_expire");''')
    # Use the two existing Mach timestamps, and only look up the calling
    # thread on a slow draw. Driver-wide counters can span many requests.
    anchor = "\tuint64_t rd_draw_us = rw_ticks_us(rd_t2 - rd_t1);"
    change(command, anchor, anchor + r'''
	if (mesa.dodge_icon_trace && rd_draw_us >= 1000) {
		uint64_t tid = 0;
		if (!pthread_threadid_np(NULL, &tid) && tid)
			rw_print("dodge: icon draw v1 %u %llu %llu %llu\n", commit_count,
			    (unsigned long long)tid, (unsigned long long)rd_t1, (unsigned long long)rd_t2);
	}''')
    # Use the existing 250 ms watcher. Each successful commit arms only a
    # short window. A new commit cancels it before acquiring the AIR lock.
    change(command, "static unsigned commit_dumped;", "static uint64_t dodge_icon_due;\nstatic unsigned commit_dumped;")
    change(submit, "\tcommit_started = started;", """	if (mesa.dodge_icon_expire) __atomic_store_n(&dodge_icon_due, 0, __ATOMIC_RELEASE);
	commit_started = started;""")
    change(submit, "\tcommit_started = prev_started;", """	if (mesa.dodge_icon_expire && !prev_started)
		__atomic_store_n(&dodge_icon_due, rw_now_us() + 1000000ull, __ATOMIC_RELEASE);
	commit_started = prev_started;""")
    change(command, "\t\tnanosleep(&nap, NULL);", r"""		if (mesa.dodge_icon_expire) {
			uint64_t due = __atomic_load_n(&dodge_icon_due, __ATOMIC_ACQUIRE);
			uint64_t now = rw_now_us();
			if (due && now >= due && now - due < 10000000ull) {
				for (unsigned pass = 0; pass < 12; pass++) {
					if ((pass && rw_now_us() - now >= 8000) ||
					    due != __atomic_load_n(&dodge_icon_due, __ATOMIC_ACQUIRE) ||
					    !mesa.dodge_icon_expire()) break;
				}
			}
		}
		nanosleep(&nap, NULL);""")


def patch_air(air: Path, change):
    source = air / "air_metal.c"
    # A weak registry, protected by precisely the same mutex as device
    # destruction. No queued device pointer survives an unlock or close.
    anchor = "static const float rwa_quad_verts[] = {"
    change(source, anchor, """static struct rwa_device *dodge_icon_owner;
#ifdef GALLIUM_FREEDRENO
unsigned fd_dodge_icon_screen(struct pipe_screen *screen);
#endif
__attribute__((visibility("default"))) unsigned rwa_dodge_icon_expire(void);

unsigned
rwa_dodge_icon_expire(void)
{
   unsigned count = 0;
#ifdef GALLIUM_FREEDRENO
   if (pthread_mutex_trylock(&rwa_lock)) return 0;
   if (dodge_icon_owner) count = fd_dodge_icon_screen(dodge_icon_owner->screen);
   pthread_mutex_unlock(&rwa_lock);
#endif
   return count;
}

""" + anchor)
    change(source, "   return device;\n\nfail:", """   const char *expiry = getenv("DODGE_ICON_EXPIRY");
   if (!software && expiry && (!strcmp(expiry, "idle") || !strcmp(expiry, "trace")) &&
       getprogname() && !strcmp(getprogname(), "iconservicesagent")) {
      RWA_LOCKED;
      if (!dodge_icon_owner) dodge_icon_owner = device;
   }
   return device;

fail:""")
    change(source, "   rwa_deferred_drain_locked(device);\n   state_release(device);",
           """   if (device == dodge_icon_owner) dodge_icon_owner = NULL;
   rwa_deferred_drain_locked(device);
   state_release(device);""")


def patch_freedreno(fd: Path, change):
    drm = fd.parents[2] / "freedreno/drm"
    cache = drm / "freedreno_bo_cache.c"
    change(cache, '#include "util/os_time.h"', '#include "util/os_time.h"\n#include <mach/mach_time.h>\n#include <pthread.h>')
    helper = Path(__file__).resolve().parents[1] / "userland/dodge_icon_expiry.inc"
    change(drm / "freedreno_drmif.h", "uint64_t fd_dodge_active_bytes(struct fd_device *dev);",
           """uint64_t fd_dodge_active_bytes(struct fd_device *dev);
unsigned fd_dodge_icon_idle(struct fd_device *dev);""")
    change(drm / "freedreno_priv.h", "   bool dodge_compositor, dodge_trace;",
           "   bool dodge_compositor, dodge_trace, dodge_icons, dodge_icon_trace;\n   unsigned dodge_icon_bucket;")
    change(cache, "   cache->dodge_next_trim = 0;", """   const char *expiry = getenv("DODGE_ICON_EXPIRY");
   bool icons = !coarse && client && !strcmp(client, "iconservicesagent") && os_page_size == 16384 && expiry;
   cache->dodge_icons = icons && (!strcmp(expiry, "idle") || !strcmp(expiry, "trace"));
   cache->dodge_icon_trace = icons && (!strcmp(expiry, "observe") || !strcmp(expiry, "trace"));
   cache->dodge_icon_bucket = 0;
   cache->dodge_next_trim = 0;""")
    anchor = "static void\ndump_cache_stats("
    change(cache, anchor, helper.read_text("utf-8") + r"""
static void
dodge_icon_report(unsigned idle, unsigned count, uint64_t began)
{
   static unsigned reports[2];
   if (!count || __atomic_add_fetch(&reports[idle], 1u, __ATOMIC_RELAXED) > 512) return;
   uint64_t ended = mach_absolute_time(), tid = 0;
   if (ended >= began && !pthread_threadid_np(NULL, &tid) && tid)
      printf("dodge: icon expiry v1 %u %u %llu %llu %llu\n", idle, count,
             (unsigned long long)tid, (unsigned long long)began, (unsigned long long)ended);
}

unsigned
fd_dodge_icon_idle(struct fd_device *dev)
{
   struct timespec now;
   if (!dev || !dev->bo_cache.dodge_icons || clock_gettime(CLOCK_MONOTONIC, &now)) return 0;
   uint64_t began = dev->bo_cache.dodge_icon_trace ? mach_absolute_time() : 0;
   unsigned count = dodge_icon_expire(dev, now.tv_sec);
   if (began) dodge_icon_report(1, count, began);
   return count;
}

""" + anchor)
    # Preserve synchronous expiry, OOM purge and teardown, including cache->time.
    change(cache, "   fd_bo_del_list_nocache(&freelist);\n\n   if (cnt > 0) {",
           """   uint64_t began = time && cnt && cache->dodge_icon_trace ? mach_absolute_time() : 0;
   fd_bo_del_list_nocache(&freelist);
   if (began) dodge_icon_report(0, (unsigned)cnt, began);

   if (cnt > 0) {""")
    change(fd / "freedreno_resource.c", "uint64_t fd_dodge_allocation(struct pipe_screen *, struct pipe_resource *);",
           """unsigned fd_dodge_icon_screen(struct pipe_screen *screen);
unsigned
fd_dodge_icon_screen(struct pipe_screen *screen)
{
   if (!screen || screen->resource_get_param != fd_resource_get_param) return 0;
   return fd_dodge_icon_idle(fd_screen(screen)->dev);
}

uint64_t fd_dodge_allocation(struct pipe_screen *, struct pipe_resource *);""")
