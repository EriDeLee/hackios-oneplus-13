/* Inclusive A830 screen scissors, as programmed by fd6's build_scissor().
 * Use a conservative bounding box, never a guess from the position data. */
#ifndef DODGE_TILE_COVER_H
#define DODGE_TILE_COVER_H

struct dodge_tile_cover {
   unsigned left, top, right, bottom, draws;
   bool veto;
};

static inline void
dodge_cover_add(struct dodge_tile_cover *c, unsigned w, unsigned h,
                unsigned x0, unsigned y0, unsigned x1, unsigned y1)
{
   if (c->veto) return;
   if (x0 > x1 || y0 > y1 || x1 >= w || y1 >= h || c->draws >= 65535) {
      c->veto = true;
      return;
   }
   if (!c->draws || x0 < c->left) c->left = x0;
   if (!c->draws || y0 < c->top) c->top = y0;
   if (!c->draws || x1 > c->right) c->right = x1;
   if (!c->draws || y1 > c->bottom) c->bottom = y1;
   c->draws++;
   if (!c->left && !c->top && c->right == w - 1 && c->bottom == h - 1)
      c->veto = true;
}

static inline bool
dodge_tile_outside(const struct dodge_tile_cover *c, unsigned draws,
                   unsigned x, unsigned y, unsigned width, unsigned height)
{
   if (!draws || c->veto || c->draws != draws || !width || !height) return false;
   return x > c->right || y > c->bottom ||
          (x <= c->left && width <= c->left - x) ||
          (y <= c->top && height <= c->top - y);
}
#endif
