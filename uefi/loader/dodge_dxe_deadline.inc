/* The #17 screen firmware reserves this RAM. Core 5 uses it uncached until
 * the USB loader takes over. Never give it to a download or start XNU until
 * both the helper and PSCI have confirmed that the core is no longer live. */
#define DODGE_HELPER_MAILBOX 0xf0201000ULL
#define DODGE_HELPER_MPIDR   0x500U

static int dodge_helper_off;

static int
dodge_deadline_handoff(const struct payload_header *header, volatile uint32_t *mailbox)
{
	static const char name[16] = "dodge-dxe-v1";
	const struct payload_entry *first = (const struct payload_entry *)(header + 1);
	uint64_t hz, began;
	if (header->magic != PAYLOAD_MAGIC || header->size < sizeof(*first) ||
	    memcmp(first->name, name, sizeof(name))) {
		return 1;   /* unguarded image: no mailbox accesses */
	}
	if (header->size > 0x200000 - sizeof(*header) || first->size || first->reserved ||
	    PLAT != &platform_dodge || !wdt_armed || !(hz = READ_SYSREG(CNTFRQ_EL0))) {
		return 0;
	}
	uint64_t pa = (uintptr_t)mailbox;
	flush_dcache(pa, pa + 260);
	if (mailbox[0] != 0x5244 || mailbox[64] != 0 ||
	    psci_call(PSCI_AFFINITY_INFO, DODGE_HELPER_MPIDR, 0, 0) != 0) {
		return 0;
	}
	began = READ_SYSREG(CNTVCT_EL0);
	mailbox[64] = 0x4341;
	clean_dcache(pa + 256, pa + 260);
	while (READ_SYSREG(CNTVCT_EL0) - began < hz) {
		flush_dcache(pa, pa + 4);
		uint32_t state = mailbox[0];
		if (state == 0x4f46) {
			int64_t affinity = psci_call(PSCI_AFFINITY_INFO, DODGE_HELPER_MPIDR, 0, 0);
			if (affinity == PSCI_AFFINITY_OFF) {
				dodge_helper_off = 1;
				return 1;
			}
			if (affinity != 0) return 0;
		} else if (state != 0x5244) {
			return 0;
		}
	}
	return 0;
}
