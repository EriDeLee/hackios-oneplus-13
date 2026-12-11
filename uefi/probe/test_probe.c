/* Host checks for the actual freestanding producer; no physical addresses are accessed. */
#include <assert.h>
#include <stdio.h>
#include <string.h>

#define DODGE_PROBE_HOST 1
#define DODGE_PROBE_MAP 1
#define DP_UINTN unsigned long long
#define DP_UINT32 unsigned int
#define DP_GET_MAP test_get_map
#define DP_SHOW_MAP test_screen

static DP_UINTN dp_map[65536 / sizeof(DP_UINTN)];
static DP_UINTN firmware_status;
static DP_UINT32 descriptor_version = 1;
static DP_UINTN reported_base, reported_size;
static unsigned int screen_calls, reported_status;
static DP_UINTN test_get_map(DP_UINTN *, void *, DP_UINTN *, DP_UINTN *, DP_UINT32 *);

static void test_screen(unsigned int status, DP_UINTN base, DP_UINTN size)
{
    ++screen_calls;
    reported_status = status;
    reported_base = base;
    reported_size = size;
}

/* No Android ring in this fixture. The display must already have the result. */
static void dp_record(unsigned int stage, unsigned int status, DP_UINTN base, DP_UINTN size)
{
    assert(stage == 4 && screen_calls == 1);
    assert(status == reported_status && base == reported_base && size == reported_size);
}

#include "DodgeProbe.h"

static void put64(dp_byte *p, dp_u64 v)
{
    for (unsigned i = 0; i < 8; i++) { p[i] = (dp_byte)v; v >>= 8; }
}

static void descriptor(dp_byte *p, unsigned type, dp_u64 start, dp_u64 length)
{
    p[0] = (dp_byte)type;
    put64(p + 8, start);
    put64(p + 24, length >> 12);
}

static DP_UINTN test_get_map(DP_UINTN *bytes, void *buf, DP_UINTN *key, DP_UINTN *stride, DP_UINT32 *version)
{
    assert(*bytes >= 48);
    *key = 0;
    *bytes = *stride = 48;
    *version = descriptor_version;
    memset(buf, 0, 48);
    descriptor(buf, 7, 0xa00001000ULL, (13ULL << 30) + 0x01fff000);
    return firmware_status;
}

int main(void)
{
    dp_snapshot(4);
    assert(reported_status == 0 && reported_base == 0xa02000000ULL && reported_size == (13ULL << 30));
    screen_calls = 0;
    descriptor_version = 2;
    dp_snapshot(4);
    assert(reported_status == 2 && !reported_base && !reported_size);
    screen_calls = 0;
    firmware_status = 0x8000000000000005ULL;
    dp_snapshot(4);
    assert(reported_status == 1 && reported_base == firmware_status && !reported_size);

    const dp_byte trial[] = "ab9e1c0d7f460285bc3172a846ee5d90";
    dp_byte payload[96] = "XNUP";
    dp_byte copied[32];
    payload[4] = 80;
    memcpy(payload + 8, "probe-id", 8);
    payload[24] = 32;
    memset(payload + 32, '0', 32);
    assert(!dp_ticket(payload, copied));
    memcpy(payload + 32, trial, 32);
    assert(dp_ticket(payload, copied) && !memcmp(trial, copied, 32));
    payload[28] = 1;
    assert(!dp_ticket(payload, copied));

    dp_byte map[3 * 48] = {0};
    dp_u64 base, size;
    descriptor(map, 0, DP_CONSOLE_BASE + DP_CONSOLE_BYTES, DP_ZONE_BYTES - DP_CONSOLE_BYTES);
    descriptor(map + 48, 7, 0xa00001000ULL, 0x37ffff000ULL);
    descriptor(map + 96, 0, DP_CONSOLE_BASE, DP_CONSOLE_BYTES);
    assert(dp_reserved(map, sizeof(map), 48, 1));
    assert(dp_window(map, sizeof(map), 48, 1, &base, &size));
    assert(base == 0xa02000000ULL && size == 0x37e000000ULL);
    map[96] = 7;
    assert(!dp_reserved(map, sizeof(map), 48, 1));
    map[96] = 0;
    put64(map + 96 + 24, 1);
    assert(!dp_reserved(map, sizeof(map), 48, 1));
    assert(!dp_window(map, sizeof(map), 0, 1, &base, &size));
    assert(!dp_window(map, sizeof(map), 48, 2, &base, &size));
    put64(map + 48 + 24, ~0ULL);
    assert(!dp_window(map, sizeof(map), 48, 1, &base, &size));
    descriptor(map, 7, 0x80000000, 0x74000000);
    assert(dp_window(map, 48, 48, 1, &base, &size) && base == 0x80000000 && size == 0x70000000);
    descriptor(map, 7, 0xa00000000ULL, 7ULL << 30);
    descriptor(map + 48, 7, 0xbc0000000ULL, 6ULL << 30);
    assert(dp_window(map, 96, 48, 1, &base, &size) && size == (7ULL << 30));

    dp_byte line[DP_FRAME_BYTES + 1], guarded[DP_FRAME_BYTES + 3];
    for (unsigned lane = 0; lane < DP_COPIES; ++lane) {
        int n = snprintf((char *)line, sizeof(line), "DGP1:%s:0f:%u:%.*s:E%02x", (const char *)trial,
                         lane, DP_BODY_BYTES, "..........................................", 255U - lane);
        assert(n == DP_FRAME_BYTES);
        memset(guarded, 0x55, sizeof(guarded));
        memcpy(guarded + 1, line, DP_FRAME_BYTES);
        guarded[1 + 5] ^= 1;       /* one damaged nonce byte */
        guarded[1 + DP_BODY + 5] ^= 4;
        dp_fill(guarded + 1, DP_FRAME_BYTES, trial, 14, 0, 0, 0);
        assert(guarded[1 + DP_BODY] == '.');  /* other stage stays untouched */
        dp_fill(guarded + 1, DP_FRAME_BYTES, trial, 15, 0, 0xa02000000ULL, 0x37e000000ULL);
        assert(guarded[0] == 0x55 && guarded[1 + DP_FRAME_BYTES] == 0x55);
        assert(guarded[1 + DP_BODY] == 'X' && guarded[1 + 5] == (trial[0] ^ 1));
        memcpy(line, guarded + 1, DP_FRAME_BYTES);
        dp_fill(guarded + 1, DP_FRAME_BYTES, trial, 15, 2, 0, 0);
        assert(!memcmp(guarded + 1, line, DP_FRAME_BYTES)); /* committed once */
        fwrite(line, 1, DP_FRAME_BYTES, stdout);
        putchar('\n');
    }
    return 0;
}
