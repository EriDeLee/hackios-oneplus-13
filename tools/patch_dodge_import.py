"""Retain the kernel's size response while looking up a Darwin IOSurface BO."""
from pathlib import Path


def patch(fd: Path, change):
    src = fd.parents[2]
    shim = src / "annibale-drm"
    bo = src / "freedreno/drm/freedreno_bo.c"
    wait = Path(__file__).resolve().parents[1] / "userland/dodge_import_wait.inc"
    change(bo, "static struct fd_bo zombie;",
           'static struct fd_bo zombie;\n\n#ifdef __APPLE__\n#include "util/u_queue.h"\n' +
           wait.read_text("utf-8") + "\n#endif\n")
    change(shim / "xf86drm.h", "int annibale_drm_surface(int fd, struct annibale_drm_surface *surface);",
           """int annibale_drm_surface(int fd, struct annibale_drm_surface *surface);
int dodge_drm_import(int fd, struct annibale_drm_surface *surface);""")
    change(shim / "annibale_drm.c", """int
drmPrimeFDToHandle(int fd, int surface, uint32_t *handle)
{
\tstruct annibale_drm_surface request = { .surface = (uint32_t)surface };
\tint error = call(ANNIBALE_GPU_SURFACE, &request, sizeof(request));

\t(void)fd;
\tif (error != 0) {
\t\terrno = error;
\t\treturn -1;
\t}
\t*handle = request.handle;""", """/* The import reply carries the handle and the complete layout
 * together. The description-only API above still acquires no handle. */
int
dodge_drm_import(int fd, struct annibale_drm_surface *surface)
{
\t(void)fd;
\tsurface->handle = 0;
\tint error = call(ANNIBALE_GPU_SURFACE, surface, sizeof(*surface));
\tif (error != 0) {
\t\terrno = error;
\t\treturn -1;
\t}
\treturn 0;
}

int
drmPrimeFDToHandle(int fd, int surface, uint32_t *handle)
{
\tstruct annibale_drm_surface request = { .surface = (uint32_t)surface };
\tif (dodge_drm_import(fd, &request)) return -1;
\t*handle = request.handle;""")
    # Repeat the whole acquisition after a close race. Never keep an
    # unowned ID, handle or geometry across attempts, callers or devices.
    change(bo, """restart:
   simple_mtx_lock(&table_lock);
   handle = dev->funcs->handle_from_dmabuf(dev, fd);""",
           """restart:
   simple_mtx_lock(&table_lock);
#ifdef __APPLE__
   struct annibale_drm_surface surface = { .surface = (uint32_t)fd };
   if (dev->funcs->handle_from_dmabuf == fd_handle_from_dmabuf_drm)
      handle = dodge_drm_import(dev->fd, &surface) ? 0 : surface.handle;
   else
#endif
      handle = dev->funcs->handle_from_dmabuf(dev, fd);""")
    change(bo, """   /* (what comes in here is an IOSurface, and the "file descriptor" its ID) */
   struct annibale_drm_surface surface = { .surface = fd };
   size = annibale_drm_surface(dev->fd, &surface) ? 0 : surface.size;""",
           r"""   /* Miss in the live table: the newly acquired handle belongs
    * to this import. Older shims and other handle callbacks may supply
    * no size. Keep the old query as a fallback only in that case. */
   if (surface.surface != (uint32_t)fd || !surface.size || surface.size > INT32_MAX) {
      surface = (struct annibale_drm_surface){ .surface = (uint32_t)fd };
      if (annibale_drm_surface(dev->fd, &surface) || surface.surface != (uint32_t)fd ||
          !surface.size || surface.size > INT32_MAX) {
         struct drm_gem_close close = { .handle = handle };
         drmIoctl(dev->fd, DRM_IOCTL_GEM_CLOSE, &close);
         simple_mtx_unlock(&table_lock);
         errno = EIO;
         return NULL;
      }
   }
   size = (int)surface.size;""")
    # Both imports and the final removal use the same handle table. A
    # borrowed lookup never escapes the locked region on a zero refcount.
    change(bo, """out_unlock:
   simple_mtx_unlock(&table_lock);

   if (bo == &zombie)
      goto restart;

   return bo;
}

struct fd_bo *
fd_bo_from_dmabuf(""", r"""out_unlock:
#ifdef __APPLE__
   if (bo == &zombie && surface.handle == handle)
      dodge_wait_for_close(dev, handle);
#endif
   simple_mtx_unlock(&table_lock);

   if (bo == &zombie) {
#ifdef __APPLE__
      static unsigned retries;
      unsigned n = __atomic_add_fetch(&retries, 1, __ATOMIC_RELAXED);
      if (n && !(n & (n - 1))) {
         const char *trace = getenv("ANNIBALE_PASS_TIMES");
         if (trace && trace[0] == '1' && !trace[1])
            printf("dodge: surface close retries %u\n", n);
      }
#endif
      goto restart;
   }

   return bo;
}

struct fd_bo *
fd_bo_from_dmabuf(""")
    change(bo, "      _mesa_hash_table_remove_key(dev->handle_table, &handle);",
           """      _mesa_hash_table_remove_key(dev->handle_table, &handle);
#ifdef __APPLE__
      if (dodge_waiters) dodge_import_closed(dev, handle);
#endif""")
