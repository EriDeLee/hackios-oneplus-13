/* A830 direct triangle packets. No Mesa types, mappings or ring pointers.
 * The caller owns vertex/instance state and the batch's resource references.
 * first is in elements; offset and both lengths are in bytes. */
#ifndef DODGE_PM4_H
#define DODGE_PM4_H

#include <stdint.h>

struct dodge_index_span {
   uint64_t address;
   uint32_t storage, length, offset;
};

/* Write to scratch only after all checks pass. Type 7, opcode 0x38
 * (odd parity); payload 3 needs count parity, payload 7 does not.
 * Initiator: TRILIST, USE_VISIBILITY, DMA or AUTO_INDEX. */
static inline unsigned
dodge_pm4_triangles(uint32_t *out, unsigned capacity, uint32_t first, uint32_t count,
                    unsigned width, struct dodge_index_span index)
{
   if (!out || !count || count % 3 || capacity < (width ? 8u : 4u)) return 0;
   if (!width) {
      if (index.address || index.storage || index.length || index.offset ||
          first > UINT32_MAX - (count - 1)) return 0;
      out[0] = 0x70388003u;
      out[1] = 0x184u;
      out[2] = 1;
      out[3] = count;
      return 4;
   }
   if ((width != 2 && width != 4) || !index.address ||
       index.length > index.storage || index.offset >= index.length ||
       ((index.address | index.offset) & (width - 1)) ||
       index.address > UINT64_MAX - (index.length - 1u)) return 0;
   unsigned shift = width == 2 ? 1 : 2;
   uint32_t limit = (index.length - index.offset) >> shift;
   if (first > limit || count > limit - first) return 0;
   uint64_t base = index.address + index.offset;
   out[0] = 0x70380007u;
   out[1] = 0x104u | (shift << 10);
   out[2] = 1;
   out[3] = count;
   out[4] = first;
   out[5] = (uint32_t)base;
   out[6] = (uint32_t)(base >> 32);
   out[7] = limit;
   return 8;
}

#endif
