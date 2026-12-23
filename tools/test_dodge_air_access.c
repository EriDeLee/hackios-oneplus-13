/* Exercise the AIR-side owner and coverage checks, not just the plan. */
#include <stdio.h>
#include "../userland/dodge_access.h"

struct pipe_resource { unsigned width0, height0, format, bind; };
struct rwa_device { struct dodge_access *dodge_access; };
struct rwa_texture {
   struct rwa_device *device;
   struct rwa_texture *storage_owner, *chroma;
   struct pipe_resource *res;
   uint64_t dodge_allocated, dodge_generation;
   bool dodge_needs_zero;
   unsigned references;
};
static uint64_t device_us(void) { return 9000; }
static void dodge_fp16_report(struct rwa_device *d, unsigned serial) { (void)d; (void)serial; }
#include "../userland/dodge_air_access.inc"

#define CHECK(expr) do { if (!(expr)) return __LINE__; } while (0)

int main(void)
{
   struct dodge_access p = { .since = 1000 };
   struct rwa_device d = { &p };
   struct pipe_resource image = {1440, 3168, 115, 5};
   struct rwa_texture root = {.device = &d, .references = 2, .res = &image, .dodge_allocated = 36 << 20};
   struct rwa_texture view = {.device = &d, .storage_owner = &root, .res = &image};
   struct rwa_texture small = {.device = &d, .res = &image, .dodge_allocated = 65536};
   dodge_new_generation(&root);
   dodge_new_generation(&small);
   dodge_begin(&p);
   dodge_color_use(&p, &view, DODGE_READ, true, 1, 1, false);
   dodge_end(&p);
   CHECK(p.used == 1 && p.rows[0].alias && !view.dodge_generation);
   dodge_begin(&p);
   dodge_texture_use(&p, &root, DODGE_WRITE | DODGE_CLEAR);
   dodge_color_use(&p, &view, DODGE_READ, true, 2, 1, false);
   dodge_color_use(&p, &root, DODGE_READ, true, 2, 1, false);
   dodge_end(&p);
   dodge_begin(&p);
   dodge_color_use(&p, &small, DODGE_READ, true, 2, 1, true);
   dodge_end(&p);
   dodge_flush_access(&d);
   CHECK(p.total.fetch_slots == 4 && p.total.fetch_draws == 2 && p.total.fetch_untracked == 1);
   CHECK(p.total.fetch_views == 2 && p.total.fetch_physical_one == 2);
   CHECK(p.total.fetch_first_single == 1 && p.total.fetch_clear_in_op == 1);
   CHECK(p.total.fetch_same_op == 1 && !p.total.fetch_after_clear);
   dodge_begin(&p);
   dodge_color_use(&p, NULL, DODGE_READ, true, 1, 1, false);
   dodge_end(&p);
   dodge_flush_access(&d);
   dodge_cpu_access(&view);
   dodge_flush_access(&d);
   CHECK(p.total.incomplete == 2 && p.total.fetch_slots == 4);
   dodge_release_generation(&root);
   for (unsigned i = 3; i < 64; ++i) dodge_flush_access(&d);
   CHECK(p.serial == 1 && !p.total.fetch_slots && !p.total.incomplete);
   return 0;
}
