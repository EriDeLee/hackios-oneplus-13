"""Connect Metal's resource queries to live, device-owned A830 storage."""
from pathlib import Path


def patch_freedreno(fd: Path, change):
    drm = fd.parents[2] / 'freedreno/drm'
    public, private, bo = (drm / n for n in ('freedreno_drmif.h', 'freedreno_priv.h', 'freedreno_bo.c'))
    code = (Path(__file__).resolve().parents[1] / 'userland/dodge_memory.h').read_text('utf-8')
    change(private, 'struct fd_device {\n   int fd;',
           code + '\nstruct fd_device {\n   int fd;\n   struct dodge_memory dodge_memory;')
    change(public, '   bool prefaulted;', '   bool dodge_charged;\n   bool prefaulted;')
    change(public, 'void fd_device_del(struct fd_device *dev);',
           'void fd_device_del(struct fd_device *dev);\nuint64_t fd_dodge_active_bytes(struct fd_device *dev);')
    change(bo, '   bo->dev = dev;\n   bo->iova = bo->funcs->iova(bo);',
           '   bo->dev = dev;\n   bo->dodge_charged = false;\n   bo->iova = bo->funcs->iova(bo);')
    # Imports and heap slices also call fd_bo_init_common, so do not charge
    # there. Only real allocations and successful cache reactivations count.
    change(bo, '   bo = fd_bo_cache_alloc(cache, &size, flags);\n   if (bo)\n      return bo;',
           '''   bo = fd_bo_cache_alloc(cache, &size, flags);
   if (bo) {
      dodge_memory_acquire(&dev->dodge_memory, &bo->dodge_charged, bo->size);
      return bo;
   }''')
    change(bo, '   fd_bo_stats_note(FD_BO_STAT_MADE, flags);',
           '''   dodge_memory_acquire(&dev->dodge_memory, &bo->dodge_charged, bo->size);
   fd_bo_stats_note(FD_BO_STAT_MADE, flags);''')
    patch_pressure(drm, change)
    # Both single and array releases reach try_recycle on the 1 -> 0
    # transition. Remove the charge BEFORE publishing the BO to the cache.
    # Cache eviction is a separate path and must never subtract again.
    change(bo, '   /* No point in BO cache for suballocated buffers: */',
           '''   dodge_memory_release(&dev->dodge_memory, &bo->dodge_charged, bo->size);
   /* No point in BO cache for suballocated buffers: */''')
    change(bo, 'uint32_t\nfd_bo_size(struct fd_bo *bo)',
           '''uint64_t
fd_dodge_active_bytes(struct fd_device *dev)
{
   return dodge_memory_read(&dev->dodge_memory);
}

uint32_t
fd_bo_size(struct fd_bo *bo)''')
    change(fd / 'freedreno_resource.c', '/* special case to resize query buf after allocated.. */',
           '''/* AIR passes NULL to read the device counter. Query a particular
 * texture only while allocating or restoring its private backing. */
uint64_t fd_dodge_allocation(struct pipe_screen *, struct pipe_resource *);
uint64_t
fd_dodge_allocation(struct pipe_screen *screen, struct pipe_resource *resource)
{
   if (!screen || screen->resource_get_param != fd_resource_get_param) return 0;
   if (!resource) return fd_dodge_active_bytes(fd_screen(screen)->dev);
   if (resource->screen != screen) return 0;
   struct fd_bo *bo = fd_resource(resource)->bo;
   return bo ? fd_bo_size(bo) : 0;
}

/* special case to resize query buf after allocated.. */''')


def patch_pressure(drm: Path, change):
    cache = drm / "freedreno_bo_cache.c"
    private = drm / "freedreno_priv.h"
    policy = Path(__file__).resolve().parents[1] / "userland/dodge_cold_images.inc"
    change(private, "struct fd_bo_cache {\n   const char *name;",
           """struct fd_bo_cache {
   const char *name;
   uint64_t dodge_next_trim;
   unsigned dodge_reports;
   bool dodge_compositor, dodge_trace;""")
    change(private, "unsigned fd_bo_cache_cleanup(struct fd_bo_cache *cache, time_t time);",
           """unsigned fd_bo_cache_cleanup(struct fd_bo_cache *cache, time_t time);
void fd_dodge_pressure(struct fd_device *dev, uint64_t began);""")
    change(cache, '#include "freedreno_priv.h"', '''#include "freedreno_priv.h"
#include "util/os_time.h"
#include <sys/sysctl.h>''')
    change(cache, "   cache->name = name;", """   cache->name = name;
   const char *client = getprogname();
   cache->dodge_compositor = !coarse && client && !strcmp(client, "backboardd") && os_page_size == 16384;
   const char *trace = cache->dodge_compositor ? getenv("ANNIBALE_PASS_TIMES") : NULL;
   cache->dodge_trace = trace && !strcmp(trace, "1");
   cache->dodge_next_trim = 0;
   cache->dodge_reports = 0;""")
    change(cache, "static void\ndump_cache_stats(", policy.read_text("utf-8") + r"""
/* Reuse bo_new's timestamp. Only one pressure pass at a time per device.
 * Query XNU before taking the cache lock, and close after releasing it. */
void
fd_dodge_pressure(struct fd_device *dev, uint64_t began)
{
   struct fd_bo_cache *cache = &dev->bo_cache;
   if (!cache->dodge_compositor) return;
   uint64_t next = __atomic_load_n(&cache->dodge_next_trim, __ATOMIC_RELAXED);
   if (began < next || !__atomic_compare_exchange_n(&cache->dodge_next_trim, &next, UINT64_MAX,
                                                    false, __ATOMIC_ACQUIRE, __ATOMIC_RELAXED)) return;
   int saved = errno;
   uint32_t pages = UINT32_MAX;
   size_t length = sizeof(pages);
   bool known = !sysctlbyname("kern.memorystatus_available_pages", &pages, &length, NULL, 0) &&
                length == sizeof(pages) && pages != UINT32_MAX;
   bool pressure = known && pages < 384u * 64;
   struct dodge_cold result = {0};
   struct timespec now;
   if (pressure && !clock_gettime(CLOCK_MONOTONIC, &now))
      dodge_cold_images(dev, now.tv_sec, &result);
   uint64_t ended = os_time_get_nano() / 1000;
   if (cache->dodge_trace && cache->dodge_reports < 128 &&
       (!cache->dodge_reports || pressure)) {
      printf("dodge: cold images v1 %u %u %u %u %u %u %u %llu us\n",
             ++cache->dodge_reports, known ? pages : UINT32_MAX,
             result.seen, result.idle_kib, result.cold_kib, result.count, result.released_kib,
             (unsigned long long)(ended >= began ? ended - began : 0));
   }
   errno = saved;
   __atomic_store_n(&cache->dodge_next_trim, ended + (!known ? 1000000 : pressure ? 16000 : 64000),
                    __ATOMIC_RELEASE);
}

static void
dump_cache_stats(""")
    change(drm / 'freedreno_bo.c', """   uint64_t began = os_time_get_nano() / 1000;
   bo = dev->funcs->bo_new(dev, size, flags);""", """   uint64_t began = os_time_get_nano() / 1000;
   if (size >= (8u << 20) && flags == (FD_BO_NOMAP | FD_BO_HINT_IMAGE) &&
       cache == &dev->bo_cache && dodge_memory_read(&dev->dodge_memory) >= (512ull << 20))
      fd_dodge_pressure(dev, began);
   bo = dev->funcs->bo_new(dev, size, flags);""")


def patch_air(air: Path, change):
    private = air / 'air_metal_resource_private.h'
    change(private, 'struct rwa_texture {\n   unsigned references;',
           'struct rwa_texture {\n   uint64_t dodge_allocated;\n   unsigned references;')
    # A query can run on the UI thread. Never acquire rwa_lock there, walk
    # descriptors or dereference backing that could concurrently be purged.
    change(air / 'air_metal.c', '#include "air_metal_allocation.inc"', r'''
#ifdef GALLIUM_FREEDRENO
uint64_t fd_dodge_allocation(struct pipe_screen *, struct pipe_resource *);
#endif

static inline uint64_t
dodge_storage_bytes(struct rwa_device *device, struct pipe_resource *res)
{
#ifdef GALLIUM_FREEDRENO
   if (device && !device->software) return fd_dodge_allocation(device->screen, res);
#endif
   return 0;
}

static inline void
dodge_note_texture_size(struct rwa_texture *t)
{
   uint64_t bytes = t->res && !t->imported && !t->storage_owner ?
      dodge_storage_bytes(t->device, t->res) : 0;
   __atomic_store_n(&t->dodge_allocated, bytes, __ATOMIC_RELAXED);
}

__attribute__((visibility("default")))
uint64_t rwa_dodge_allocated(struct rwa_device *device, const struct rwa_texture *texture);

uint64_t
rwa_dodge_allocated(struct rwa_device *device, const struct rwa_texture *texture)
{
   if (texture)
      return __atomic_load_n(&texture->dodge_allocated, __ATOMIC_RELAXED);
   uint64_t bytes = dodge_storage_bytes(device, NULL);
   if (device && device->dodge_layout_profile) {
      static unsigned queries;
      unsigned n = __atomic_add_fetch(&queries, 1u, __ATOMIC_RELAXED);
      if (n && !(n & (n - 1)))
         printf("dodge: Metal memory queries %u active %llu KiB\n", n,
                (unsigned long long)(bytes >> 10));
   }
   return bytes;
}

#include "air_metal_allocation.inc"''')
    change(air / 'air_metal_allocation.inc', '   } else if (!import) {\n      const struct pipe_resource *r = texture->res;',
           '''   } else if (!import) {
      dodge_note_texture_size(texture);
      const struct pipe_resource *r = texture->res;''')
    purge = air / 'air_metal_purgeable.inc'
    change(purge, '         texture_start_zeroed(texture->device, texture);',
           '         texture_start_zeroed(texture->device, texture);\n         dodge_note_texture_size(texture);')
    change(purge, '   texture->dodge_needs_zero = false;',
           '   dodge_note_texture_size(texture);\n   texture->dodge_needs_zero = false;')


def patch_driver(driver: Path, change):
    bridge = driver / 'annibalemetal_mesa.inc'
    change(bridge, 'const char *(*device_name)(struct rwa_device *);',
           '''const char *(*device_name)(struct rwa_device *);
\tuint64_t (*dodge_allocated)(struct rwa_device *, const struct rwa_texture *);''')
    change(bridge, '\t*(void **)&mesa.device_name = dlsym(mesa.handle, "rwa_device_name");',
           '''\t*(void **)&mesa.device_name = dlsym(mesa.handle, "rwa_device_name");
\t*(void **)&mesa.dodge_allocated = dlsym(mesa.handle, "rwa_dodge_allocated");''')
    # The direct GEM fallback uses a different IOKit connection. It runs only
    # without the AIR device, and the owner must outlive the last close.
    change(driver / 'annibalemetal.m', '\tchar _targetName[96];               /* the bytes _target.name points at, inside the object */',
           '''\tchar _targetName[96];               /* the bytes _target.name points at, inside the object */
@package
\tuint64_t _dodgeDirectBytes;''')
    change(driver / 'annibalemetal_device_caps.inc',
           '''/* Nothing here tracks allocation yet, and two of these are read by applications deciding how
 * much to allocate, so they answer a figure that is plausible for this phone rather than 0,
 * which would read as "allocate nothing". That they are not measured is the point of this
 * comment. */''',
           '''/* Report live backing separately from the policy limit. The latter
 * remains the fixed baseline until measured on the phone. */''')
    change(driver / 'annibalemetal_device_caps.inc',
           '- (uint64_t)currentAllocatedSize         { return 0; }',
           '''- (uint64_t)currentAllocatedSize
{
\tif (_mesa && mesa.dodge_allocated) return mesa.dodge_allocated(_mesa, NULL);
\treturn __atomic_load_n(&_dodgeDirectBytes, __ATOMIC_RELAXED);
}''')
    change(driver / 'annibalemetal_texture.inc',
           '- (NSUInteger)allocatedSize        { return 0; }   /* not accounted for yet, and says so */',
           '''- (NSUInteger)allocatedSize
{
\treturn _texture && mesa.dodge_allocated ? mesa.dodge_allocated(NULL, _texture) : 0;
}''')
    buffer = driver / 'annibalemetal_buffer_pipeline.inc'
    change(buffer, '\t_owner = device;\n\t_gpu = gpu;\n\t_handle = request.handle;',
           '''\t_owner = [device retain];
\t__atomic_fetch_add(&_owner->_dodgeDirectBytes, (uint64_t)length, __ATOMIC_RELAXED);
\t_gpu = gpu;
\t_handle = request.handle;''')
    change(buffer, '\t\tIOConnectCallStructMethod(_gpu, kDrmGemClose, &request, sizeof(request), &request,\n\t\t\t\t\t  &size);',
           '''\t\tIOConnectCallStructMethod(_gpu, kDrmGemClose, &request, sizeof(request), &request,
\t\t\t\t\t  &size);
\t\t__atomic_fetch_sub(&_owner->_dodgeDirectBytes, (uint64_t)_length, __ATOMIC_RELAXED);
\t\t[_owner release];''')
