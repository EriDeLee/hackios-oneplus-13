/* The identity belongs to one generation of a private, single-level
 * colour target, never to an address. Only the diagnostic compositor
 * has a plan. Counting ends independently of the BO's retirement. */
static void
dodge_new_generation(struct rwa_texture *t)
{
   struct dodge_access *p = t->device->dodge_access;
   uint64_t bytes = __atomic_load_n(&t->dodge_allocated, __ATOMIC_RELAXED);
   t->dodge_generation = p && bytes >= (8ull << 20) ?
      __atomic_add_fetch(&p->generations, 1, __ATOMIC_RELAXED) : 0;
}

static void
dodge_release_generation(const struct rwa_texture *t)
{
   if (!t->dodge_generation) return;
   uint64_t bytes = __atomic_load_n(&t->dodge_allocated, __ATOMIC_RELAXED);
   if (!bytes) return;
   struct dodge_access *p = t->device->dodge_access;
   dodge_ended(p, t->dodge_generation);
   __atomic_fetch_add(t->dodge_needs_zero ? &p->still_zero : &p->initialized,
                      bytes, __ATOMIC_RELAXED);
}

/* Called with rwa_lock held. Never retain a pointer from the binding
 * table in the plan: an argument encoder may replace that slot. */
static uint64_t
dodge_texture_use(struct dodge_access *p, const struct rwa_texture *t, unsigned access)
{
   if (!t || !access) return 0;
   const struct rwa_texture *root = t->storage_owner ? t->storage_owner : t;
   const struct pipe_resource *r = root->res;
   if (!root->dodge_generation) return 0;
   if (!r || t->device != root->device || root->device->dodge_access != p || t->res != r || t->chroma) {
      p->incomplete = true;
      return 0;
   }
   if (root != t || __atomic_load_n(&root->references, __ATOMIC_RELAXED) != 1)
      access |= DODGE_ALIAS;
   dodge_use(p, root->dodge_generation, (struct dodge_shape){
      __atomic_load_n(&root->dodge_allocated, __ATOMIC_RELAXED),
       r->width0, r->height0, r->format, r->bind }, access);
   return root->dodge_generation;
}

/* Count shader-declared attachment slots separately from unique storage
 * roots per operation. Even small/imported slots contribute to coverage,
 * never to the history of an unrelated private texture. */
static void
dodge_color_use(struct dodge_access *p, const struct rwa_texture *t, unsigned access,
                bool fetch, unsigned colors, unsigned samples, bool narrowed)
{
   uint64_t generation = dodge_texture_use(p, t, access);
   if (!fetch || p->incomplete) return;
   if (!t || !colors || !samples || !(access & DODGE_READ)) {
      p->incomplete = true;
      return;
   }
   p->window.fetch_slots++;
   p->window.fetch_physical_one += (narrowed || colors == 1) && samples == 1;
   if (!generation) {
      p->window.fetch_untracked++;
      return;
   }
   p->window.fetch_views += t->storage_owner != NULL;
   dodge_fetch_mark(p, generation, colors == 1, samples == 1);
}

static void
dodge_cpu_access(const struct rwa_texture *t)
{
   if (!t) return;
   const struct rwa_texture *root = t->storage_owner ? t->storage_owner : t;
   if (root->dodge_generation) root->device->dodge_access->incomplete = true;
}

/* These are 64 explicit AIR flushes, not frames or retirements. Never
 * print storage identities or add the same root twice in one window. */
static void dodge_fp16_report(struct rwa_device *, unsigned);
static void
dodge_flush_access(struct rwa_device *device)
{
   struct dodge_access *p = device->dodge_access;
   dodge_close_window(p);
   struct dodge_counts *t = &p->total;
   if (t->windows != 64) return;
   uint64_t initialized = __atomic_exchange_n(&p->initialized, 0, __ATOMIC_RELAXED);
   uint64_t pending = __atomic_exchange_n(&p->still_zero, 0, __ATOMIC_RELAXED);
   uint64_t now = device_us();
   dodge_fp16_report(device, ++p->serial);
   printf("dodge: AIR access v1 %u %llu %llu %u %u %u %u %u %u %u %u %u %u %llu %llu %llu %llu\n",
          p->serial, (unsigned long long)p->since, (unsigned long long)now,
          t->windows, t->incomplete, t->operations,
          t->roots, t->reads, t->writes, t->raw, t->war, t->waw, t->pairs,
          (unsigned long long)(t->bytes >> 10), (unsigned long long)(t->paired_bytes >> 10),
          (unsigned long long)(initialized >> 10), (unsigned long long)(pending >> 10));
   printf("dodge: AIR fetch v2 %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u\n",
          p->serial, t->fetch_draws, t->fetch_single_color, t->fetch_single_sample,
          t->fetch_first_load, t->fetch_after_clear, t->fetch_same_op, t->fetch_after_write,
          t->incomplete, t->fetch_slots, t->fetch_untracked, t->fetch_views,
          t->fetch_physical_one, t->fetch_first_single, t->fetch_clear_in_op);
   if (t->pairs) {
      const struct dodge_follow *f = &p->follow;
      printf("dodge: AIR follow v1 %u %u %u %u %u %u %u %u %u %llu %llu\n",
             p->serial, t->pairs, f->read, f->clear, f->write, f->released, f->unknown,
             f->overflow, f->pending, (unsigned long long)(f->read_bytes >> 10),
             (unsigned long long)(f->released_bytes >> 10));
   }
   /* Do not charge the outcome of a candidate in one reported group
    * to an unrelated action in the next. Pending remains unknown. */
   p->follow = (struct dodge_follow){0};
   p->since = now;
   *t = (struct dodge_counts){0};
}
