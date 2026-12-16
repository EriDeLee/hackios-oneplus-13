/* One diagnostic window per allocating thread, even across migration.
 * Only its owner can read or modify counters. No allocation, task or
 * thread references, logging, or lock acquisition inside vm_page_wait. */
#include "dodge_wire.h"
#define DODGE_WIRE_SLOTS 8u
static struct dodge_watcher {
	uint64_t tid, waited;
	uint32_t calls;
} dodge_watchers[DODGE_WIRE_SLOTS];
static uint32_t dodge_watching;

unsigned
dodge_wire_enter(struct dodge_paging *p)
{
	uint64_t tid = thread_tid(current_thread());
	if (!tid) return 0;
	for (unsigned i = 0; i < DODGE_WIRE_SLOTS; i++) {
		if (__atomic_load_n(&dodge_watchers[i].tid, __ATOMIC_RELAXED) == tid) return 0;
	}
	for (unsigned i = 0; i < DODGE_WIRE_SLOTS; i++) {
		struct dodge_watcher *w = &dodge_watchers[i];
		uint64_t none = 0;
		if (!__atomic_compare_exchange_n(&w->tid, &none, tid, false,
		    __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) continue;
		w->waited = 0;
		w->calls = 0;
		p->reserved = __atomic_load_n(&vm_page_free_reserved, __ATOMIC_RELAXED);
		p->minimum = __atomic_load_n(&vm_page_free_min, __ATOMIC_RELAXED);
		p->target = __atomic_load_n(&vm_page_free_target, __ATOMIC_RELAXED);
		p->before = __atomic_load_n(&vm_page_free_count, __ATOMIC_RELAXED);
		__atomic_fetch_add(&dodge_watching, 1u, __ATOMIC_RELEASE);
		return i + 1;
	}
	return 0;
}

void
dodge_wire_leave(unsigned slot, struct dodge_paging *p)
{
	if (!slot || slot > DODGE_WIRE_SLOTS) return;
	struct dodge_watcher *w = &dodge_watchers[slot - 1];
	if (__atomic_load_n(&w->tid, __ATOMIC_RELAXED) != thread_tid(current_thread())) return;
	p->after = __atomic_load_n(&vm_page_free_count, __ATOMIC_RELAXED);
	p->calls = w->calls;
	p->waited = w->waited;
	__atomic_fetch_sub(&dodge_watching, 1u, __ATOMIC_RELEASE);
	__atomic_store_n(&w->tid, 0, __ATOMIC_RELEASE);
}

static inline struct dodge_watcher *
dodge_wire_waiter(thread_t thread)
{
	if (!__atomic_load_n(&dodge_watching, __ATOMIC_ACQUIRE)) return NULL;
	uint64_t tid = thread_tid(thread);
	if (!tid) return NULL;
	for (unsigned i = 0; i < DODGE_WIRE_SLOTS; i++) {
		if (__atomic_load_n(&dodge_watchers[i].tid, __ATOMIC_RELAXED) == tid)
			return &dodge_watchers[i];
	}
	return NULL;
}
