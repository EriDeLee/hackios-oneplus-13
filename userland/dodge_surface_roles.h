/* Diagnostic evidence carried by software submissions only. A role is a
 * binding, not a pixel change. A merged command may have several roles
 * for one surface. Only IDs corroborated by the final BO list survive. */
#ifndef DODGE_SURFACE_ROLES_H
#define DODGE_SURFACE_ROLES_H

#include <stdbool.h>
#include <stdint.h>

enum {
   DODGE_SAMPLED = 1, DODGE_STORE = 2, DODGE_CLEARED = 4,
   DODGE_RESTORE = 8, DODGE_SYSMEM = 16, DODGE_ROLE_LIMIT = 4
};

struct dodge_surface_roles {
   uint32_t sid[DODGE_ROLE_LIMIT], handle[DODGE_ROLE_LIMIT], flags[DODGE_ROLE_LIMIT];
   unsigned count;
   bool incomplete;
};

static inline void
dodge_role_add(struct dodge_surface_roles *r, uint32_t sid, uint32_t handle, unsigned flags)
{
   if (!sid || !handle || !flags || r->incomplete) return;
   for (unsigned i = 0; i < r->count; i++) {
      if (r->sid[i] != sid && r->handle[i] != handle) continue;
      if (r->sid[i] != sid || r->handle[i] != handle)
         r->incomplete = true;
      else
         r->flags[i] |= flags;
      return;
   }
   if (r->count == DODGE_ROLE_LIMIT) {
      r->incomplete = true;
      return;
   }
   unsigned i = r->count++;
   r->sid[i] = sid;
   r->handle[i] = handle;
   r->flags[i] = flags;
}

static inline void
dodge_role_merge(struct dodge_surface_roles *out, const struct dodge_surface_roles *part)
{
   if (part->incomplete) out->incomplete = true;
   for (unsigned i = 0; i < part->count; i++)
      dodge_role_add(out, part->sid[i], part->handle[i], part->flags[i]);
}

static inline unsigned
dodge_role_match(const struct dodge_surface_roles *r, uint32_t sid, uint32_t handle)
{
   for (unsigned i = 0; i < r->count; i++)
      if (r->sid[i] == sid && r->handle[i] == handle) return 1u << i;
   return 0;
}
#endif
