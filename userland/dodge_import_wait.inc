/* A Darwin import can win the table lock after the last unref but before
 * close. The handle is not safe to revive. Let its owner remove it before
 * retrying the full import, instead of calling the kernel with the same
 * request while the closer competes for table_lock. No BO is retained.
 *
 * The list and notified bit are protected by the existing table lock.
 * Each importing thread can have at most one stack record here. */
struct dodge_import_wait {
   struct dodge_import_wait *next;
   struct fd_device *dev;
   uint32_t handle;
   bool notified;
   struct util_queue_fence closed;
};
static struct dodge_import_wait *dodge_waiters;

static void
dodge_import_closed(struct fd_device *dev, uint32_t handle)
{
   simple_mtx_assert_locked(&table_lock);
   for (struct dodge_import_wait *w = dodge_waiters; w; w = w->next) {
      if (w->dev == dev && w->handle == handle && !w->notified) {
         w->notified = true;
         util_queue_fence_signal(&w->closed);
      }
   }
}

/* Enter and return with table_lock held. A timeout merely returns to
 * Mesa's existing restart; it never means that the handle is available. */
static void
dodge_wait_for_close(struct fd_device *dev, uint32_t handle)
{
   simple_mtx_assert_locked(&table_lock);
   struct dodge_import_wait w = { .next = dodge_waiters, .dev = dev, .handle = handle };
   util_queue_fence_init(&w.closed);
   util_queue_fence_reset(&w.closed);
   dodge_waiters = &w;
   simple_mtx_unlock(&table_lock);
   (void)util_queue_fence_wait_timeout(&w.closed, os_time_get_nano() + 1000000);
   simple_mtx_lock(&table_lock);
   struct dodge_import_wait **at = &dodge_waiters;
   while (*at != &w) at = &(*at)->next;
   *at = w.next;
   /* The timeout and signal may race. Acquiring table_lock again ensures
    * the notifier is finished before the stack record can disappear. */
   if (!w.notified) util_queue_fence_signal(&w.closed);
   util_queue_fence_destroy(&w.closed);
}
