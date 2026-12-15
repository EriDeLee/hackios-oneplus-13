/* Exercise the actual loader handoff with delayed visibility and PSCI failures. */
#include <stdint.h>
#include <string.h>

struct payload_header { uint32_t magic, size; };
struct payload_entry { char name[16]; uint32_t size, reserved; };
#define PAYLOAD_MAGIC 0x50554e58u
#define PSCI_AFFINITY_INFO 0xc4000004u
#define PSCI_AFFINITY_OFF 1
static unsigned platform_dodge, *PLAT = &platform_dodge;
static int wdt_armed = 1, initial, final;
static unsigned ticks, ack_at, off_at, calls, cleaned, refreshed;
static uint32_t mailbox[65];
#define READ_SYSREG(reg) read_##reg()
static unsigned read_CNTFRQ_EL0(void) { return 32; }
static unsigned read_CNTVCT_EL0(void) { return ticks++; }
static void flush_dcache(uint64_t lo, uint64_t hi)
{
	if (lo != (uintptr_t)mailbox || hi != lo + (refreshed ? 4 : 260)) __builtin_trap();
	refreshed++;
	if (cleaned && ticks >= ack_at) mailbox[0] = 0x4f46;
}
static void clean_dcache(uint64_t lo, uint64_t hi)
{
	if (lo != (uintptr_t)&mailbox[64] || hi != lo + 4 || mailbox[64] != 0x4341 || cleaned++) __builtin_trap();
}
static int64_t psci_call(uint64_t op, uint64_t cpu, uint64_t level, uint64_t arg)
{
	if (op != PSCI_AFFINITY_INFO || cpu != 0x500 || level || arg) __builtin_trap();
	if (!calls++) return initial;
	if (!cleaned || mailbox[0] != 0x4f46) __builtin_trap();
	return ticks >= off_at ? final : 0;
}
#include "../uefi/loader/dodge_dxe_deadline.inc"

int main(void)
{
	struct {
		struct payload_header h;
		struct payload_entry e;
	} payload = { {PAYLOAD_MAGIC, 1024}, {"loader.efi", 0, 0} };
	if (!dodge_deadline_handoff(&payload.h, NULL) || calls || cleaned || refreshed || dodge_helper_off) return 1;
	memcpy(payload.e.name, "dodge-dxe-v1", 13);
	for (ack_at = 1; ack_at <= 34; ++ack_at)
	for (off_at = 1; off_at <= 34; ++off_at)
	for (initial = -1; initial <= 2; ++initial)
	for (final = -1; final <= 2; ++final) {
		dodge_helper_off = ticks = calls = cleaned = refreshed = 0;
		mailbox[0] = 0x5244;
		mailbox[64] = 0;
		int result = dodge_deadline_handoff(&payload.h, mailbox);
		int success = initial == 0 && final == 1 && ack_at <= 32 && off_at <= 32;
		if (result != success || dodge_helper_off != success || cleaned != (initial == 0)) return 2;
		if (ticks > 33) return 3;
	}
	for (int error = 0; error < 6; ++error) {
		dodge_helper_off = ticks = calls = cleaned = refreshed = 0;
		initial = 0;
		payload.h.size = error == 0 ? 0x200000 : 1024;
		payload.e.reserved = error == 1;
		payload.e.size = error == 2;
		mailbox[0] = error == 3 ? 0x4f46 : 0x5244;
		mailbox[64] = error == 4 ? 0x4341 : 0;
		wdt_armed = error != 5;
		if (dodge_deadline_handoff(&payload.h, mailbox) || cleaned || calls || dodge_helper_off) return 4;
	}
	return 0;
}
