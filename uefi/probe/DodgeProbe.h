/* OnePlus 13 RAM-boot diagnostics. No allocator, console, USB, or storage calls.
 * Only fills matching, pre-armed Android kernel-console messages. The Linux
 * ring header, its write position, and all other messages are left alone.
 * SPDX-License-Identifier: BSD-2-Clause-Patent */
#ifndef DODGE_PROBE_H
#define DODGE_PROBE_H

#define DP_CONSOLE_BASE  0x880000000ULL
#define DP_CONSOLE_BYTES 0x40000U
#define DP_ZONE_BYTES    0x240000U
#define DP_PAYLOAD_BASE  0xf0000000ULL
#define DP_ALIGNMENT     0x02000000ULL
#define DP_COPIES        7

/* DGP1:<32 hex trial>:<2 hex stage>:<lane>:<42 bytes>:E<two hex lane complement> */
#define DP_BODY 43
#define DP_BODY_BYTES 42
#define DP_FRAME_BYTES (DP_BODY + DP_BODY_BYTES + 4)

typedef unsigned char dp_byte;
typedef unsigned long long dp_u64;

static inline unsigned int
dp_le32(const volatile dp_byte *p)
{
    return (unsigned int)p[0] | (unsigned int)p[1] << 8 |
           (unsigned int)p[2] << 16 | (unsigned int)p[3] << 24;
}

static inline dp_u64
dp_le64(const dp_byte *p)
{
    return dp_le32(p) | ((dp_u64)dp_le32(p + 4) << 32);
}

static inline int
dp_dimensions(dp_u64 bytes, dp_u64 stride, unsigned int version)
{
    return version == 1 && bytes && bytes <= 65536 && stride >= 40 && bytes % stride == 0;
}

/* EFI may split or merge reservations. Require complete type-0 coverage,
 * independently of the translation check, and reject any overlapping other type. */
static inline int
dp_reserved(const dp_byte *map, dp_u64 bytes, dp_u64 stride, unsigned int version)
{
    if (!dp_dimensions(bytes, stride, version)) return 0;
    dp_u64 cursor = DP_CONSOLE_BASE, end = cursor + DP_ZONE_BYTES;
    while (cursor < end) {
        dp_u64 next = cursor;
        for (dp_u64 off = 0; off < bytes; off += stride) {
            const dp_byte *d = map + off;
            dp_u64 lo = dp_le64(d + 8), pages = dp_le64(d + 24);
            if ((lo & 4095) || !pages || pages > (~0ULL - lo) / 4096) return 0;
            dp_u64 hi = lo + pages * 4096;
            if (lo < end && hi > DP_CONSOLE_BASE && dp_le32(d) != 0) return 0;
            if (lo <= cursor && hi > next) next = hi;
        }
        if (next == cursor) return 0;
        cursor = next;
    }
    return 1;
}

static inline int
dp_equal(const volatile dp_byte *a, const dp_byte *b, unsigned int n)
{
    for (unsigned int i = 0; i < n; ++i)
        if (a[i] != b[i]) return 0;
    return 1;
}

static inline unsigned int
dp_bit_errors(dp_byte a, dp_byte b)
{
    unsigned int bits = a ^ b, errors = 0;
    while (bits) {
        bits &= bits - 1;
        ++errors;
    }
    return errors;
}

/* RR's calibration lost three individual bits. Require two intact 8-hex
 * fragments AND proximity to the complete random 128-bit trial ID. */
static inline int
dp_same_trial(const volatile dp_byte *p, const dp_byte *trial)
{
    unsigned int errors = 0, intact = 0;
    for (unsigned int part = 0; part < 4; ++part) {
        unsigned int previous = errors;
        for (unsigned int i = part * 8; i < part * 8 + 8; ++i)
            errors += dp_bit_errors(p[i], trial[i]);
        intact += errors == previous;
        if (errors > 8) return 0;
    }
    return intact >= 2;
}

static inline void
dp_hex(dp_byte *out, dp_u64 value, unsigned int digits)
{
    static const char hex[] = "0123456789abcdef";
    while (digits) {
        out[--digits] = (dp_byte)hex[value & 15];
        value >>= 4;
    }
}

static inline unsigned int
dp_crc(unsigned int crc, const dp_byte *p, unsigned int n)
{
    while (n--) {
        crc ^= *p++;
        for (unsigned int bit = 0; bit < 8; ++bit)
            crc = (crc >> 1) ^ ((0U - (crc & 1U)) & 0xedb88320U);
    }
    return crc;
}

/* The template contains all zeroes. A prepared image has a fresh nonzero
 * trial ID in its first XNUP entry, never an address supplied by the host. */
static inline int
dp_ticket(const volatile dp_byte *p, dp_byte *out)
{
    static const dp_byte name[16] = "probe-id";
    unsigned int body = dp_le32(p + 4);
    if (dp_le32(p) != 0x50554e58U || body < 24 + 32 + 24 || body > 0x03700000U - 8 ||
        !dp_equal(p + 8, name, 16) || dp_le32(p + 24) != 32 || dp_le32(p + 28) != 0)
        return 0;
    int issued = 0;
    for (unsigned int i = 0; i < 32; ++i) {
        dp_byte c = p[32 + i];
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return 0;
        out[i] = c;
        issued |= c != '0';
    }
    return issued;
}

#ifndef DODGE_PROBE_HOST
/* PrePi must already have installed a writable identity mapping. Never
 * create a translation here or touch even one page on a failed check. */
static inline int
dp_identity(dp_u64 base, unsigned int length, int writing)
{
    dp_u64 el, control, par;
    __asm__ volatile("mrs %0, CurrentEL" : "=r"(el));
    if (el == 4) {
        __asm__ volatile("mrs %0, sctlr_el1" : "=r"(control));
    } else if (el == 8) {
        __asm__ volatile("mrs %0, sctlr_el2" : "=r"(control));
    } else {
        return 0;
    }
    if (!(control & 1)) return 0;
    for (dp_u64 at = base; at < base + length; at += 4096) {
        if (el == 4) {
            if (writing) __asm__ volatile("at s1e1w, %0" :: "r"(at) : "memory");
            else         __asm__ volatile("at s1e1r, %0" :: "r"(at) : "memory");
        } else {
            if (writing) __asm__ volatile("at s1e2w, %0" :: "r"(at) : "memory");
            else         __asm__ volatile("at s1e2r, %0" :: "r"(at) : "memory");
        }
        __asm__ volatile("isb; mrs %0, par_el1" : "=r"(par) :: "memory");
        if ((par & 1) || (par & 0x000ffffffffff000ULL) != at) return 0;
    }
    return 1;
}

static inline void
dp_flush(volatile dp_byte *start, unsigned int n)
{
    dp_u64 ctr;
    __asm__ volatile("mrs %0, ctr_el0" : "=r"(ctr));
    dp_u64 line = 4ULL << ((ctr >> 16) & 15);
    for (dp_u64 p = (dp_u64)start & ~(line - 1); p < (dp_u64)start + n; p += line)
        __asm__ volatile("dc cvac, %0" :: "r"(p) : "memory");
    __asm__ volatile("dsb sy" ::: "memory");
}
#else
static inline void dp_flush(volatile dp_byte *p, unsigned int n) { (void)p; (void)n; }
#endif

static inline void
dp_fill(volatile dp_byte *console, unsigned int length, const dp_byte *trial,
        unsigned int stage, unsigned int status, dp_u64 base, dp_u64 size)
{
    static const volatile dp_byte magic[] = "DGP1:";
    dp_byte row[DP_FRAME_BYTES];
    unsigned int i;
    for (i = 0; i < 5; ++i) row[i] = magic[i];
    for (i = 0; i < 32; ++i) row[5 + i] = trial[i];
    row[37] = ':';
    dp_hex(row + 38, stage, 2);
    row[40] = ':';
    row[42] = ':';
    dp_byte *body = row + DP_BODY;
    body[0] = 'X';
    dp_hex(body + 1, status, 1);
    dp_hex(body + 2, base, 16);
    dp_hex(body + 18, size, 16);
    /* Exclude the replica number; all replicas have the same checked body. */
    unsigned int crc = dp_crc(~0U, row, 41);
    dp_hex(body + 34, ~dp_crc(crc, body, 34), 8);

    if (length < DP_FRAME_BYTES) return;
    for (unsigned int pos = 0; pos <= length - DP_FRAME_BYTES; ++pos) {
        volatile dp_byte *p = console + pos;
        if (p[0] != 'D' || !dp_equal(p, row, 5) || !dp_equal(p + 37, row + 37, 4) ||
            p[41] < '0' || p[41] >= '0' + DP_COPIES || p[42] != ':')
            continue;
        dp_byte end[4] = {':', 'E', 0, 0};
        dp_hex(end + 2, 255U - (p[41] - '0'), 2);
        if (!dp_equal(p + DP_BODY + DP_BODY_BYTES, end, 4) || !dp_same_trial(p + 5, trial))
            continue;
        unsigned int errors = 0;
        for (i = 0; i < DP_BODY_BYTES && errors <= 8; ++i)
            errors += dp_bit_errors(p[DP_BODY + i], '.');
        if (errors > 8) continue;
        /* Publish X last. An interrupted write is not a completed record. */
        for (i = 1; i < DP_BODY_BYTES; ++i) p[DP_BODY + i] = body[i];
        dp_flush(p + DP_BODY + 1, DP_BODY_BYTES - 1);
        p[DP_BODY] = 'X';
        dp_flush(p + DP_BODY, 1);
        pos += DP_FRAME_BYTES - 1;
    }
}

#ifndef DODGE_PROBE_HOST
static dp_u64 dp_map[65536 / sizeof(dp_u64)];

static inline void
dp_record(unsigned int stage, unsigned int status, dp_u64 base, dp_u64 size)
{
    dp_byte trial[32];
    DP_UINTN bytes = sizeof(dp_map), key = 0, stride = 0;
    DP_UINT32 version = 0;
    if (!dp_identity(DP_PAYLOAD_BASE, 64, 0) ||
        !dp_ticket((const volatile dp_byte *)DP_PAYLOAD_BASE, trial) ||
        DP_GET_MAP(&bytes, dp_map, &key, &stride, &version) != 0 ||
        !dp_reserved((const dp_byte *)dp_map, bytes, stride, version) ||
        !dp_identity(DP_CONSOLE_BASE, DP_CONSOLE_BYTES, 1)) return;
    /* Skip the first page entirely (Linux's ring metadata). Split messages
     * at the physical wrap or the edge of the usable range are skipped. */
    dp_fill((volatile dp_byte *)(DP_CONSOLE_BASE + 4096), DP_CONSOLE_BYTES - 4096,
            trial, stage, status, base, size);
}
#endif

#if defined(DODGE_PROBE_MAP) || defined(DODGE_PROBE_HOST)
static inline void
dp_consider(dp_u64 lo, dp_u64 hi, dp_u64 *base, dp_u64 *size)
{
    if (lo > ~0ULL - (DP_ALIGNMENT - 1)) return;
    lo = (lo + DP_ALIGNMENT - 1) & ~(DP_ALIGNMENT - 1);
    hi &= ~(DP_ALIGNMENT - 1);
    if (hi > lo && hi - lo > *size) {
        *base = lo;
        *size = hi - lo;
    }
}

/* Version 1 EFI descriptors: Type@0, PhysicalStart@8, NumberOfPages@24.
 * Do not join adjacent descriptors. Exclude the loader's payload reserve. */
static inline int
dp_window(const dp_byte *map, dp_u64 bytes, dp_u64 stride, unsigned int version,
          dp_u64 *base, dp_u64 *size)
{
    *base = 0;
    *size = 0;
    if (!dp_dimensions(bytes, stride, version)) return 0;
    for (dp_u64 off = 0; off < bytes; off += stride) {
        const dp_byte *d = map + off;
        dp_u64 lo = dp_le64(d + 8), pages = dp_le64(d + 24);
        if ((lo & 4095) || !pages || pages > (~0ULL - lo) / 4096) return 0;
        if (dp_le32(d) != 7) continue;
        dp_u64 hi = lo + pages * 4096;
        const dp_u64 end_payload = DP_PAYLOAD_BASE + 0x03800000ULL;
        if (lo < end_payload && hi > DP_PAYLOAD_BASE) {
            if (lo < DP_PAYLOAD_BASE) dp_consider(lo, DP_PAYLOAD_BASE, base, size);
            if (hi > end_payload) dp_consider(end_payload, hi, base, size);
        } else {
            dp_consider(lo, hi, base, size);
        }
    }
    return 1;
}
#endif

#ifdef DODGE_PROBE_MAP
/* The caller supplies its own EFI typedefs and GetMemoryMap interface. */
static inline void
dp_snapshot(unsigned int stage)
{
    DP_UINTN bytes = sizeof(dp_map), key = 0, stride = 0;
    DP_UINT32 version = 0;
    dp_u64 base = 0, size = 0;
    dp_u64 s = DP_GET_MAP(&bytes, dp_map, &key, &stride, &version);
    unsigned int status = 0;
    if (s != 0) {
        status = 1;
        base = s;
    } else if (!dp_window((const dp_byte *)dp_map, bytes, stride, version, &base, &size)) {
        status = 2;
        base = size = 0;
    }
#ifdef DP_SHOW_MAP
    /* The live display works even when RR supplied no slots or rejects its old log. */
    DP_SHOW_MAP(status, base, size);
#endif
    dp_record(stage, status, base, size);
}
#endif
#endif
