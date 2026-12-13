/*
 * PJZ110 / Sun, .402 qcom,handoff-smrs = <0x800 2>. Use only an exclusive,
 * nonsecure display context. Never edit EFI tables. Preserve a translating
 * handoff, or temporarily enable R21's empty CB3 during one-shot transfers.
 * Shadow mappings: identity splash plus three read-only IOSurface windows.
 * Neither an IOVA nor a high DDR address is a loader screenshot address.
 */
extern "C" void annibale_apps_smmu_lock(void);
extern "C" void annibale_apps_smmu_unlock(void);
extern "C" uint64_t kvtophys(vm_offset_t);
extern "C" void FlushPoC_DcacheRegion(vm_offset_t, size_t);
static TUNABLE(uint32_t, gDodgeDirect, "dodge_direct", 0);

enum {
	DD_PAGE = 4096, DD_SPAN = 2 << 20, DD_SLOT = 9 * DD_SPAN,
	DD_SLOTS = 3, DD_BASE = 0x40000000, DD_SPLASH = 22,
	DD_TABLES = 3 + DD_SPLASH + DD_SLOTS * 9
};
static_assert(DD_SLOT >= 5888 * 3168 + DD_PAGE, "one guard page per slot");
static_assert(FLIP_SPLASH_SIZE == 43ul << 20, "AA569 splash");
static struct {
	vm_offset_t regs;
	uint32_t cb, route, smr, s2cr, attr, nc, next;
	uint64_t boot, root;
	IOBufferMemoryDescriptor *tables, *memory[DD_SLOTS];
	uint64_t *page[DD_TABLES];
	uint32_t size[DD_SLOTS];
	bool armed, switched, failed, onscreen, pending, stalled, cold;
	unsigned slot;
	uint32_t stride, before, swap;
	MiniIOSurface *source;
	DodgeFrameStamp stamp;
	uint64_t began, cost;
	uint64_t submitted, entered, ready;
	uint32_t confirmed, misses, cached, bound, repeats, failed_tx;
	uint32_t last_sid, last_seed, last_fence;
} dodge_scan;

static uint32_t
dd_read(uint32_t off)
{
	uint32_t v = *(volatile uint32_t *)(dodge_scan.regs + off);
	__builtin_arm_dsb(0xf);
	return v;
}

static uint64_t
dd_ttbr(void)
{
	return *(volatile uint64_t *)(dodge_scan.regs + dodge_scan.cb + 0x20);
}

static bool
dd_invalidate(void)
{
	vm_offset_t b = dodge_scan.regs + dodge_scan.cb;
	__builtin_arm_dsb(0xf);
	*(volatile uint32_t *)(b + 0x610) = (uint32_t)(dodge_scan.root >> 48);
	__builtin_arm_dsb(0xf);
	*(volatile uint32_t *)(b + 0x7f0) = 0;
	__builtin_arm_dsb(0xf);
	for (unsigned i = 0; i < 500; i++) {
		if (!(dd_read(dodge_scan.cb + 0x7f4) & 1)) return true;
		IODelay(2);
	}
	dodge_scan.stalled = true;
	return false;
}

static bool
dd_fault(void)
{
	/* Sun reports bit 10 even on the empty EFI bank. The architected
	 * SMMUv2 fault fields are MULTI, SS, and bits 8:1. Never clear them. */
	return (dd_read(dodge_scan.cb + 0x58) & 0xc00001feu) != 0;
}

static bool
dd_route(void)
{
	return dd_read(0x800 + dodge_scan.route) == dodge_scan.smr &&
	    dd_read(0xc00 + dodge_scan.route) == dodge_scan.s2cr;
}

static bool
dd_identify(void)
{
	uint32_t id0 = dd_read(0x20), id1 = dd_read(0x24), id2 = dd_read(0x28);
	uint32_t nr = id0 & 255, banks = id1 & 255, pages = 2u << ((id1 >> 28) & 7);
	IOLog("dodge: display SMMU id %#x/%#x/%#x control %#x streams %u banks %u pages %u\n",
	    id0, id1, id2, dd_read(0), nr, banks, pages);
	/* R20: Apps SMMU 4c017e84/60000053 has 132 stream slots and 83
	 * banks. Each 1 KiB global register array has room for 256 slots. */
	if (!nr || nr > 0x400u / sizeof(uint32_t) || !banks || banks > 128 || (id1 >> 31) || pages + banks > 256 ||
	    (id0 & 0x48000000u) != 0x48000000u || !(id2 & 0x1000) || (dd_read(0) & 9)) return false;
	uint32_t bank = banks;
	for (unsigned i = 0; i < nr; i++) {
		uint32_t smr = dd_read(0x800 + 4 * i), route = dd_read(0xc00 + 4 * i);
		if (smr == UINT32_MAX || route == UINT32_MAX) return false;
		if (!(smr >> 31) || ((smr ^ 0x800u) & 0x7fffu & ~((smr >> 16) | 2u))) continue;
		IOLog("dodge: display stream %u match %#x route %#x\n", i, smr, route);
		if ((smr != 0x80020800u && smr != 0x80000800u) || bank != banks ||
		    (route & 0x30000u) || (route & 255) >= banks) return false;
		bank = route & 255;
		dodge_scan.route = 4 * i;
		dodge_scan.smr = smr;
		dodge_scan.s2cr = route;
	}
	if (bank >= banks || bank < ((id1 >> 16) & 255)) {
		IOLog("dodge: no dedicated SDE context in handoff\n");
		return false;
	}
	for (unsigned i = 0; i < nr; i++) {
		if (4 * i != dodge_scan.route && (dd_read(0x800 + 4 * i) >> 31) &&
		    (dd_read(0xc00 + 4 * i) & 0x300ffu) == bank) {
			IOLog("dodge: display shared CB%u slot %u match %#x\n", bank, i, dd_read(0x800 + 4 * i));
			return false;
		}
	}
	IOLog("dodge: display CB%u attributes %#x/%#x\n", bank,
	    dd_read(0x1000 + bank * 4), dd_read(0x1800 + bank * 4));
	if ((dd_read(0x1000 + bank * 4) & 0x30000) != 0x10000 ||
	    (dd_read(0x1800 + bank * 4) & 0xffff) != 1) return false;
	uint32_t cb = dodge_scan.cb = (pages + bank) * DD_PAGE;
	uint32_t ctl = dd_read(cb), tcr = dd_read(cb + 0x30), tcr2 = dd_read(cb + 0x10);
	uint32_t mair = dd_read(cb + 0x38);
	IOLog("dodge: display domain CB%u ctl %#x tcr %#x/%#x mair %#x\n", bank, ctl, tcr, tcr2, mair);
	dodge_scan.boot = dd_ttbr();
	if (!(ctl & 1)) {
		/* An exclusive S1 domain exists but EFI left translation off.
		 * Do not borrow an initialized context, even a disabled one. */
		if (id0 != 0x4c017e84 || id1 != 0x60000053 || id2 != 0x5111 || bank != 3 ||
		    dodge_scan.smr != 0x80020800 || dodge_scan.s2cr != 3 ||
		    dd_read(0x1000 + bank * 4) != 0x1f000 || ctl != 0xe0 || tcr || tcr2 != 0x60 || mair ||
		    dodge_scan.boot || dd_read(cb + 0x28) || dd_read(cb + 0x2c) || dd_read(cb + 0x3c) ||
		    dd_fault() || !dd_route()) {
			IOLog("dodge: display inactive domain occupied root %u second %u upper %#x fault %#x\n",
			    (unsigned)!!dodge_scan.boot, (unsigned)!!(dd_read(cb + 0x28) | dd_read(cb + 0x2c)),
			    dd_read(cb + 0x3c), dd_read(cb + 0x58));
			return false;
		}
		dodge_scan.cold = true;
		dodge_scan.attr = 4;
		dodge_scan.nc = 0;
		return true;
	}
	/* AArch64 L1 root, 32..39 bit input, 36..48 bit output, ASID from TTBR0.
	 * Both mappings are below 4 GB. Keep the secure stream (0x801) separate. */
	if (!(ctl & 1) || (tcr & 0x40c080) || (tcr & 63) < 25 || (tcr & 63) > 32 ||
	    !(tcr2 & 7) || (tcr2 & 7) > 5 || dd_fault() || !dd_route()) return false;
	unsigned cached = 8, normal = 8;
	for (unsigned i = 0; i < 8; i++) {
		uint32_t attr = (dd_read(cb + 0x38 + 4 * (i / 4)) >> (8 * (i % 4))) & 255;
		if (attr == 255) cached = i;
		if (attr == 68) normal = i;
	}
	if (cached == 8 || normal == 8) return false;
	dodge_scan.attr = cached << 2;
	dodge_scan.nc = normal << 2;
	return (dodge_scan.boot & 0x0000fffffffff000ull) && !(dodge_scan.boot & 1);
}

static uint64_t
dd_leaf(uint64_t pa, uint32_t attr)
{
	/* PXN, UXN, nG, AF, inner shareable, read-only for either privilege. */
	return pa | (3ull << 53) | 0xfc3ull | attr;
}

static bool
dd_build(void)
{
	size_t bytes = DD_TABLES * DD_PAGE;
	IOBufferMemoryDescriptor *mem = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task, kIODirectionInOut, bytes, PAGE_SIZE);
	if (!mem) return false;
	dodge_scan.tables = mem;
	uint64_t *base = (uint64_t *)mem->getBytesNoCopy();
	if (!base) return false;
	bzero(base, bytes);
	uint64_t **table = dodge_scan.page;
	for (unsigned n = 0; n < DD_TABLES; n++) {
		table[n] = base + n * (DD_PAGE / sizeof(*base));
		uint64_t pa = kvtophys((vm_offset_t)table[n]);
		if (!pa || pa >= (1ull << 36) || (pa & 4095) || !pmap_valid_address(pa)) return false;
		if (!n) dodge_scan.root = pa | (dodge_scan.cold ? (3ull << 48) : (dodge_scan.boot & 0xffff000000000000ull));
		else if (n <= 2) table[0][n == 1 ? 3 : 1] = pa | 3;
		else if (n < 3 + DD_SPLASH) table[1][((FLIP_SPLASH_PHYS >> 21) & 511) + n - 3] = pa | 3;
		else table[2][n - 3 - DD_SPLASH] = pa | 3;
	}
	for (unsigned n = 0; n < FLIP_SPLASH_SIZE / DD_PAGE; n++)
		table[3 + n / 512][n % 512] = dd_leaf(FLIP_SPLASH_PHYS + n * DD_PAGE, dodge_scan.nc);
	FlushPoC_DcacheRegion((vm_offset_t)base, bytes);
	return true;
}

static bool
dd_quiet(void)
{
	return dodge_refresh.triggered && flip.needStart && dodge_tx_idle() &&
	    !(flip_rd(dodge_auto_reg) & FLIP_AUTOREFRESH_ENABLE) &&
	    !flip_rd(FLIP_CTL(flip.ctl) + FLIP_CTL_FLUSH);
}

static bool
dd_cold_switch(bool enable)
{
	const uint32_t cb = dodge_scan.cb;
	const vm_offset_t b = dodge_scan.regs + cb;
	auto write = [b](uint32_t off, uint32_t value) {
		*(volatile uint32_t *)(b + off) = value;
		__builtin_arm_dsb(0xf);
	};
	if (enable) {
		if (dd_read(cb) != 0xe0 || dd_read(cb + 0x10) != 0x60 || dd_read(cb + 0x30) ||
		    dd_read(cb + 0x38) || dd_fault() || dd_read(cb + 0x28) ||
		    dd_read(cb + 0x2c) || dd_read(cb + 0x3c)) return false;
		/* AArch64, 36-bit input and output, 4 KiB L1, TTBR1 disabled. */
		write(0x10, 0x38071);
		write(0x30, 0x80351c);
		write(0x38, 0xf404ff44);
		*(volatile uint64_t *)(b + 0x20) = dodge_scan.root;
		__builtin_arm_dsb(0xf);
		if (dd_ttbr() == dodge_scan.root && (dd_read(cb + 0x10) & 0x17) == 0x11 &&
		    dd_read(cb + 0x30) == 0x80351c && dd_read(cb + 0x38) == 0xf404ff44 &&
		    dd_invalidate() && dd_route() && dd_quiet()) {
			write(0, 0x1127);
			dodge_scan.switched = (dd_read(cb) & 1) != 0;
			if (dodge_scan.switched) return !dd_fault();
		}
		IOLog("dodge: display cold setup rejected ctl %#x tcr %#x/%#x mair %#x root %u\n",
		    dd_read(cb), dd_read(cb + 0x30), dd_read(cb + 0x10), dd_read(cb + 0x38),
		    (unsigned)(dd_ttbr() == dodge_scan.root));
	} else {
		write(0, 0xe0);
		if (dd_read(cb) & 1) return false;
		dodge_scan.switched = false;
		if (!dd_invalidate()) return false;
	}
	*(volatile uint64_t *)(b + 0x20) = 0;
	write(0x38, 0);
	write(0x30, 0);
	write(0x10, 0x60);
	if (dd_ttbr() || dd_read(cb) != 0xe0 || dd_read(cb + 0x30) || dd_read(cb + 0x38) ||
	    dd_read(cb + 0x10) != 0x60) dodge_scan.stalled = true;
	return !enable && !dodge_scan.stalled;
}

static bool
dd_switch(bool enable)
{
	if (dodge_scan.switched == enable) return !dodge_scan.stalled;
	if (dodge_scan.stalled || !dd_quiet() || !dd_route() ||
	    dd_ttbr() != (enable ? dodge_scan.boot : dodge_scan.root)) return false;
	if (dodge_scan.cold) return dd_cold_switch(enable);
	uint64_t desired = enable ? dodge_scan.root : dodge_scan.boot;
	__builtin_arm_dsb(0xf);
	*(volatile uint64_t *)(dodge_scan.regs + dodge_scan.cb + 0x20) = desired;
	__builtin_arm_dsb(0xf);
	uint64_t now = dd_ttbr();
	dodge_scan.switched = now != dodge_scan.boot;
	if (now != desired) return false;
	return dd_invalidate();
}

static void
dodge_scan_start(void)
{
	if (gDodgeDirect != 1 || !DodgeAdaptiveRefreshRequested() || !dodge_refresh.triggered ||
	    dodge_refresh.peak != 120 || dodge_flip.use_mdp || !dd_quiet() || flip.pending ||
	    dodge_flip.pending || flip.shown || flip.pipes != 3 || flip.offset[0] || flip.offset[1]) return;
	for (unsigned p = 0; p < 2; p++) {
		uint32_t b = FLIP_MDP + flipPipe[p].base;
		if (flip_rd(b + FLIP_SSPP_SRC_FORMAT) != 0x237ff ||
		    flip_rd(b + FLIP_SSPP_YSTRIDE0) != 5760 ||
		    flip_rd(b + FLIP_SSPP_SRC_XY) != p * 720 ||
		    flip_rd(b + FLIP_SSPP_SRC_SIZE) != 0xc6002d0) return;
	}
	dodge_scan.regs = ml_io_map(0x15000000, 0x100000);
	if (!dodge_scan.regs) return;
	annibale_apps_smmu_lock();
	bool matched = dd_identify();
	annibale_apps_smmu_unlock();
	if (!matched || !dd_build()) {
		OSSafeReleaseNULL(dodge_scan.tables);
		IOLog("dodge: display domain incompatible, keeping protected copy\n");
		return;
	}
	/* Prove the same boot picture can complete on the private table, and
	 * that the original table can be restored, before taking any sources. */
	annibale_apps_smmu_lock();
	bool ok = dd_switch(true) && dodge_boot_transfer("direct splash", 0) && !dd_fault();
	bool restored = dd_switch(false);
	annibale_apps_smmu_unlock();
	dodge_scan.armed = ok && restored;
	if (!dodge_scan.switched && !dodge_scan.armed && !dodge_scan.stalled) OSSafeReleaseNULL(dodge_scan.tables);
	IOLog("dodge: direct splash check %u restore %u, three native windows %u\n",
	    (unsigned)ok, (unsigned)restored, (unsigned)dodge_scan.armed);
}

/* All rebindings happen after TX completion. Break before make; an old
 * descriptor stays wired until its translations are gone. No per-frame
 * translation work for the compositor's usual rotating set. */
static int
dd_bind(MiniIOSurface *s, uint32_t bytes)
{
	auto mem = s->memory;
	for (unsigned i = 0; i < DD_SLOTS; i++) {
		if (dodge_scan.memory[i] == mem && dodge_scan.size[i] == bytes) {
			dodge_scan.cached++;
			return (int)i;
		}
	}
	unsigned index = dodge_scan.next++ % DD_SLOTS;
	if (dodge_scan.onscreen && index == dodge_scan.slot) index = dodge_scan.next++ % DD_SLOTS;
	uint64_t *entries = dodge_scan.page[3 + DD_SPLASH + 9 * index];
	const size_t length = 9 * DD_PAGE;
	bzero(entries, length);
	if (dodge_scan.memory[index]) {
		FlushPoC_DcacheRegion((vm_offset_t)entries, length);
		if (!dd_invalidate()) return -1;
		OSSafeReleaseNULL(dodge_scan.memory[index]);
	}
	for (unsigned off = 0; off < bytes; off += DD_PAGE) {
		uint64_t pa = kvtophys((vm_offset_t)(s->kpixels + off));
		if (!pa || (pa & 4095) || pa >= (1ull << 36) || !pmap_valid_address(pa)) {
			bzero(entries, length);
			FlushPoC_DcacheRegion((vm_offset_t)entries, length);
			return -1;
		}
		entries[off / DD_PAGE] = dd_leaf(pa, dodge_scan.attr);
	}
	mem->retain();
	dodge_scan.memory[index] = mem;
	dodge_scan.size[index] = bytes;
	FlushPoC_DcacheRegion((vm_offset_t)entries, length);
	dodge_scan.bound++;
	return (int)index;
}

static void
dd_point(uint32_t addr, uint32_t stride)
{
	__builtin_arm_dsb(0xf);
	for (unsigned p = 0; p < 2; p++) {
		uint32_t base = FLIP_MDP + flipPipe[p].base;
		flip_wr(base + FLIP_SSPP_YSTRIDE0, stride);
		flip_wr(base + FLIP_SSPP_SRC0_ADDR, addr);
	}
	flip_wr(FLIP_CTL(flip.ctl) + FLIP_CTL_FLUSH, flip.flush);
	dodge_scan.before = dodge_counter(1);
	flip_wr(FLIP_CTL(flip.ctl) + FLIP_CTL_START, 1);
}

static bool
dd_complete(uint32_t addr, uint32_t stride, bool sleep)
{
	for (unsigned i = 0, slept = 0; i < 1200; i++) {
		uint32_t delta = dodge_counter(1) - dodge_scan.before;
		if (delta > 1 || (addr < FLIP_SPLASH_PHYS && dd_fault())) return false;
		if (delta == 1 && dd_quiet()) {
			/* INTF can count the start. Exclude a transient idle read
			 * between consuming CTL_FLUSH and setting DSI_MDP_BUSY. */
			IODelay(25);
			if (!dd_quiet() || dodge_counter(1) - dodge_scan.before != 1) continue;
			for (unsigned p = 0; p < 2; p++) {
				uint32_t b = FLIP_MDP + flipPipe[p].base;
				if (flip_rd(b + FLIP_SSPP_SRC0_ADDR) != addr ||
				    flip_rd(b + FLIP_SSPP_YSTRIDE0) != stride) return false;
			}
			return dd_route() && dd_ttbr() == dodge_scan.root;
		}
		uint32_t line = flip_rd(dodge_write_line);
		/* R23: the final 1 ms wake often landed after the 8.33 ms
		 * boundary. Sleep during the bulk transfer, poll just its tail.
		 * Keep the longer timeout for a delayed start after LTPO idle. */
		uint64_t elapsed = sleep ? micros(mach_absolute_time() - dodge_scan.began) : 0;
		if (sleep && slept < 18 && (elapsed < 6200 || elapsed > 9600) &&
		    (!line || line < 2350 || line == flip.rows)) {
			/* No qualified AA569 transfer can finish in the first
			 * 4 ms. Avoid repeated wakeups and MMIO reads during it. */
			unsigned ms = elapsed < 1000 && !slept ? 4u : 1u;
			IOSleep(ms);
			slept += ms;
		} else IODelay(25);
	}
	return false;
}

/* Only for an idle snapshot, legacy composition handoff, or return. */
static void
dd_mirror(void)
{
	uint8_t *dst = flip.va[flip.shown];
	const uint8_t *src = (const uint8_t *)dodge_scan.memory[dodge_scan.slot]->getBytesNoCopy() + PAGE_SIZE;
	for (unsigned y = 0; y < 3168; y++) memcpy(dst + y * 5760, src + y * dodge_scan.stride, 5760);
	__builtin_arm_dsb(0xf);
	loader_set_scanout_pa(flip.pa[flip.shown]);
}

/* Also used at loader return with the other CPUs stopped. Never detach
 * a context while it can still fetch a row. */
static bool
dd_restore(void)
{
	if (!dodge_scan.switched) return !dodge_scan.stalled;
	if (dodge_scan.pending && !dd_complete(DD_BASE + DD_SLOT * dodge_scan.slot, dodge_scan.stride, false))
		return false;
	if (!dd_quiet() || !dd_route() || dd_ttbr() != dodge_scan.root) return false;
	if (dodge_scan.onscreen) {
		dd_mirror();
		dd_point((uint32_t)flip.pa[flip.shown], 5760);
		if (!dd_complete((uint32_t)flip.pa[flip.shown], 5760, false)) return false;
		dodge_scan.onscreen = false;
	}
	return dd_switch(false);
}
