#!/usr/bin/env python3
"""Patch upstream xnuloader for OnePlus 13 (dodge) RAM boot over USB.

The upstream platform_annibale is the Redmi K90, not an alias for dodge.
Keep DODGE_ZERO_WRITE as the explicit storage protection switch.
Changes in the upstream xnuloader/ tree:
1. platform_private.h: adds `platform_dodge` (SM8750 / OnePlus 13, 1440x3168 GOP,
   fb_base 0xFC800000, explicit `dodge` device_type) and selects it when built
   with `-DDIRECT_DODGE_PLAT`.
2. loader_01_base_log_dt.inc:
   - `write_logs()` becomes memory-only (no `find_log_partition`, no `write_blocks`).
   - `probe_boot_a()` / `probe_one()` are neutralized (zero block writes).
3. loader_03_ufs_block_watch.inc:
   - `BLOCK_OP_WRITE` is unconditionally refused (`EFI_ACCESS_DENIED`), and
     `block_start()` is a no-op under `DODGE_ZERO_WRITE`.
4. loader_04_fault_payload_nvram.inc:
   - `nvram_fastboot_set()` / `nvram_fastboot_consume()` become no-ops.
   - Arm the existing SM8750 watchdog on dodge before starting USB.
5. loader_05_layout_run_kernel.inc:
   - Never passes `ufs_shared_pa=` or starts UFS block service under `DODGE_ZERO_WRITE`.
   - Logs ranges of 1 MiB or more and totals by type. Shows the largest free
     descriptor on the firmware console before USB starts.
6. loader_06_usb_entry.inc:
   - Selects `platform_dodge` (1440x3168) under `DIRECT_DODGE_PLAT`.
   - Enters USB fastboot loop directly in `DODGE_ZERO_WRITE` mode (skips
     `block_start()`, `inspect_storage()`, `slot_detect()`, `slot_maintain_current()`,
     and boot menu GPT/NVRAM touches).
   - Refuses `flash:boot_a`, `flash:boot_b`, `oem flash_boot`, `oem android`,
     `oem logwrite`, `oem probe`, and `reboot-fastboot` in RAM-boot mode.
   - Uses PSCI `SYSTEM_RESET` on `reboot` (just like `platform_annibale`).
   - Reset if USB cannot start or no host command receives a reply before
     the existing host-silence deadline. An established session stays resident.
7. build.sh:
   - Keeps output name `loader.efi` for `-DDIRECT_DODGE_PLAT`.
8. ui_font_private.h: size the first boot mark for the 1440x3168 panel.
9. Optional native UI scale: change /chosen/display-scale, keeping the V57 artwork and panel geometry.
10. Accept exactly one larger RAM layout: 16 GiB with a matching kernel, panel and resident md0.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path


def replace_once(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"{path}: expected 1 match for snippet, found {count}:\n{old[:200]}")
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def patch_resident_window(xdir: Path) -> None:
    """Leave the old ceiling in place except for the measured 24 GiB board layout."""
    base = xdir / "loader_01_base_log_dt.inc"
    limit = "#define MAX_MEM_SIZE_LIMIT  0x380000000ULL        /* 14 GB */"
    replace_once(base, limit, limit + """
#define DODGE_RAM16         0x400000000ULL
#define DODGE_RAM16_BASE    0x8c0000000ULL
#define DODGE_RAM16_DISK(n) ((n) >= (10ULL << 30) && (n) <= (11ULL << 30))""")
    # The stock parser rounds down before validating. Do not round a
    # 16 GiB + remainder request into the one supported extended layout.
    replace_once(
        xdir / "loader_04_fault_payload_nvram.inc",
        "\t\t\tif (pi->max_mem > MAX_MEM_SIZE_LIMIT) {",
        """\t\t\tif (pi->max_mem > MAX_MEM_SIZE_LIMIT &&
\t\t\t    (pi->max_mem != DODGE_RAM16 || !str_eq(text, "400000000"))) {""",
    )
    replace_once(
        xdir / "loader_ramdisk.inc",
        "\t    window > MAX_MEM_SIZE_LIMIT || (window & (BASE_ALIGN - 1)) ||",
        """\t    (window > MAX_MEM_SIZE_LIMIT && (window != DODGE_RAM16 ||
\t    PLAT != &platform_dodge || !DODGE_RAM16_DISK(total))) ||
\t    (window & (BASE_ALIGN - 1)) ||""",
    )
    layout = xdir / "loader_05_layout_run_kernel.inc"
    replace_once(
        layout,
        "\tfor (uint64_t off = 0; off < map_size; off += desc_size) {\n\t\tefi_memory_descriptor *d = (efi_memory_descriptor *)(map_buf + off);\n\t\tif (d->type != EfiConventionalMemory) {",
        """\tif (desc_size < sizeof(efi_memory_descriptor) || map_size > sizeof(map_buf) ||
\t    map_size % desc_size != 0) return 0;
\tfor (uint64_t off = 0; off < map_size; off += desc_size) {
\t\tefi_memory_descriptor *d = (efi_memory_descriptor *)(map_buf + off);
\t\tif (d->pages > ((~0ULL - d->phys_start) >> 12) || d->phys_start > ~0ULL - BASE_ALIGN) return 0;
\t\tif (d->type != EfiConventionalMemory) {""",
    )
    replace_once(
        layout,
        "\tif (pi->forced_base != 0) {",
        """\tif (max_mem > MAX_MEM_SIZE_LIMIT && (PLAT != &platform_dodge || max_mem != DODGE_RAM16 ||
\t    pi->forced_base || best_base != DODGE_RAM16_BASE || best_size < DODGE_RAM16)) {
\t\tprint("dodge: no matching 16 GiB EFI range\\n");
\t\treturn 0;
\t}
\tif (pi->forced_base != 0) {""",
    )
    # The disk is uploaded before the kernel. Reject an older kernel even
    # when it tries to reuse the already allocated larger window.
    replace_once(
        layout,
        "static int\nrun_kernel(int have_checkpoint, uint64_t checkpoint)",
        """static int ui_mem_find(const char *, uint32_t, const char *);

static int
dodge_window_matches(const struct payload_info *pi)
{
\tif (pi->max_mem <= MAX_MEM_SIZE_LIMIT && win_size <= MAX_MEM_SIZE_LIMIT) return 1;
\tif (win_base != DODGE_RAM16_BASE || win_size != DODGE_RAM16 || pi->max_mem != win_size ||
\t    !DODGE_RAM16_DISK(resident_rd_size) || pi->resident_source || pi->forced_base ||
\t    !pi->ramdisk_size || !pi->identity || dodge_display_scale(pi->identity, pi->cmdline) != 4 ||
\t    !ui_mem_find((const char *)pi->kernel, (uint32_t)pi->kernel_size,
\t    "dodge: resident 16 GiB, zone VA 10 GiB")) return 0;
\tunsigned kmem = 0;
\tconst char *c = pi->cmdline;
\tfor (; *c; c++) {
\t\tif (c - pi->cmdline >= BOOT_LINE_LENGTH - 128) return 0;
\t\tif ((c == pi->cmdline || c[-1] == ' ') && starts_with(c, "dodge_kmem=")) {
\t\t\tif (c[11] != '1' || (c[12] && c[12] != ' ')) return 0;
\t\t\tkmem++;
\t\t}
\t}
\treturn kmem == 1;
}

static int
run_kernel(int have_checkpoint, uint64_t checkpoint)""",
    )
    replace_once(
        layout,
        '\tif (checkpoint != CHECKPOINT_SELFTEST) ui_boot_progress(8, "Allocating 12 GB physical memory window...", log_buf, log_len);',
        """\tif (!dodge_window_matches(&pi)) {
\t\tprint("dodge: mismatched 16 GiB kernel, disk or window\\n");
\t\treturn 0;
\t}
\tif (checkpoint != CHECKPOINT_SELFTEST) ui_boot_progress(8, "Checking physical memory window...", log_buf, log_len);""",
    )


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: patch_dodge_ram_loader.py <upstream-kernel-dir>", file=sys.stderr)
        return 2
    kdir = Path(sys.argv[1])
    xdir = kdir / "xnuloader"

    # This progress screen precedes the iOS compositor and ignores fbwidth/fbheight.
    icon = Path(__file__).resolve().parents[1] / "uefi" / "loader" / "dodge_boot_icon.h"
    shutil.copyfile(icon, xdir / icon.name)
    shutil.copyfile(icon.with_name("dodge_dxe_deadline.inc"), xdir / "dodge_dxe_deadline.inc")
    replace_once(
        xdir / "ui_font_private.h",
        "static void\nui_boot_progress(int pct,",
        '#include "dodge_boot_icon.h"\n\nstatic void\nui_boot_progress(int pct,',
    )
    replace_once(
        xdir / "ui_font_private.h",
        "\t\tui_draw_icon24(((int)SCREEN.width - 96) / 2, 460, ui_icon_apple, 4, UI_WHITE, UI_BG);",
        """\t\tif (SCREEN.width == 1440 && SCREEN.height == 3168) {
\t\t\tdodge_draw_boot_icon(by);
\t\t} else {
\t\t\tui_draw_icon24(((int)SCREEN.width - 96) / 2, 460, ui_icon_apple, 4, UI_WHITE, UI_BG);
\t\t}""",
    )

    # 1. platform_private.h: add platform_dodge
    plat_h = xdir / "platform_private.h"
    replace_once(
        plat_h,
        "static const struct platform *const platforms[] = {\n\t&platform_annibale,\n};",
        """/*
 * dodge (OnePlus 13 / PJZ110, SM8750): GICv3 distributor 0x16000000, redistributor
 * 0x16080000 (stride 0x40000), PSCI via SMC, splash at 0xFC800000 (1440x3168).
 * Selected explicitly by -DDIRECT_DODGE_PLAT (not by fb_base, which collides with K90).
 */
static const struct platform platform_dodge = {
\t.name = "dodge", .io_base = 0x00400000, .io_size = 0x3FC00000,
\t.gic_dist = 0x16000000, .gic_redist = 0x16080000,
\t.gic_redist_size = 0x200000, .gic_redist_stride = 0x40000,
\t.uart = 0, .log_other_cpu = 1,
\t.cores = 8, .core_mpidr = {0, 0x100, 0x200, 0x300, 0x400, 0x500, 0x10000, 0x10100},
\t.small_cores = 0x3f,
\t.fb_base = 0xFC800000,
};

static const struct platform *const platforms[] = {
#ifdef DIRECT_DODGE_PLAT
\t&platform_dodge,
#else
\t&platform_annibale,
#endif
};""",
    )

    # 2. loader_01_base_log_dt.inc: neutralize write_logs and probe_boot_a under DODGE_ZERO_WRITE
    inc01 = xdir / "loader_01_base_log_dt.inc"
    replace_once(
        inc01,
        "if (ST->con_out != NULL && !screen_quiet) {",
        "if (!screen_quiet && ST->con_out != NULL && ST->con_out->output_string != NULL) {",
    )
    replace_once(
        inc01,
        """static void
write_logs(const char *klog, uint64_t klog_len)
{
\tefi_block_io *bio;

\tcompose_logs(klog, klog_len);""",
        """static void
write_logs(const char *klog, uint64_t klog_len)
{
\tefi_block_io *bio;

\tcompose_logs(klog, klog_len);
#ifdef DODGE_ZERO_WRITE
\t(void)bio;
\treturn;
#endif""",
    )
    replace_once(
        inc01,
        """static void
probe_boot_a(void)
{
\tfor (unsigned i = 0; i < sizeof(probe_targets) / sizeof(probe_targets[0]); i++) {
\t\tprobe_one(probe_targets[i].name, probe_targets[i].len, probe_targets[i].tag);
\t}
}""",
        """static void
probe_boot_a(void)
{
#ifdef DODGE_ZERO_WRITE
\tprint("probe: disabled in zero-write mode\\n");
\treturn;
#else
\tfor (unsigned i = 0; i < sizeof(probe_targets) / sizeof(probe_targets[0]); i++) {
\t\tprobe_one(probe_targets[i].name, probe_targets[i].len, probe_targets[i].tag);
\t}
#endif
}""",
    )

    # 3. loader_02_platform_cpu_ufs_survey.inc: PSCI reboot for platform_dodge
    inc02 = xdir / "loader_02_platform_cpu_ufs_survey.inc"
    replace_once(
        inc02,
        "if (PLAT == &platform_annibale || kernel_resources_held || firmware_fault || !hc_take_back(\"before the reset\")) {",
        "if (PLAT == &platform_annibale || PLAT == &platform_dodge || kernel_resources_held || firmware_fault || !hc_take_back(\"before the reset\")) {",
    )

    # 4. loader_03_ufs_block_watch.inc: refuse all writes + skip charger/block in zero-write
    inc03 = xdir / "loader_03_ufs_block_watch.inc"
    replace_once(
        inc03,
        """\t\t} else if (op == BLOCK_OP_WRITE) {
\t\t\tif (bio == NULL || ((block_darwin_var_part < 0 || part != (uint32_t)block_darwin_var_part) &&""",
        """\t\t} else if (op == BLOCK_OP_WRITE) {
#ifdef DODGE_ZERO_WRITE
\t\t\tblock_writes_refused++;
\t\t\ts = 0x800000000000000FULL; /* EFI_ACCESS_DENIED */
\t\t\tbytes = 0;
#else
\t\t\tif (bio == NULL || ((block_darwin_var_part < 0 || part != (uint32_t)block_darwin_var_part) &&""",
    )
    replace_once(
        inc03,
        """\t\t\t\tif (!EFI_ERROR(s)) {
\t\t\t\t\tblock_writes++;
\t\t\t\t\tblock_write_bytes += bytes;
\t\t\t\t}
\t\t\t}
\t\t} else if (op == BLOCK_OP_READ) {""",
        """\t\t\t\tif (!EFI_ERROR(s)) {
\t\t\t\t\tblock_writes++;
\t\t\t\t\tblock_write_bytes += bytes;
\t\t\t\t}
\t\t\t}
#endif
\t\t} else if (op == BLOCK_OP_READ) {""",
    )
    replace_once(
        inc03,
        "if (charger_enabled || PLAT == &platform_annibale) {",
        "if (charger_enabled || PLAT == &platform_annibale || PLAT == &platform_dodge) {",
    )

    # 5. loader_04_fault_payload_nvram.inc: disable NVRAM writes + exception USB serve for dodge
    inc04 = xdir / "loader_04_fault_payload_nvram.inc"
    replace_once(
        inc04,
        "if (PLAT != &platform_annibale) {",
        "if (PLAT != &platform_annibale && PLAT != &platform_dodge) {",
    )
    replace_once(
        inc04,
        "if (PLAT == &platform_annibale && screen_quiet) {",
        "if ((PLAT == &platform_annibale || PLAT == &platform_dodge) && screen_quiet) {",
    )
    replace_once(
        inc04,
        """static int
nvram_fastboot_set(void)
{
\tint part = block_darwin_nvram_part;""",
        """static int
nvram_fastboot_set(void)
{
#ifdef DODGE_ZERO_WRITE
\treturn 0;
#endif
\tint part = block_darwin_nvram_part;""",
    )
    replace_once(
        inc04,
        """static int
nvram_fastboot_consume(void)
{
\tint part = block_darwin_nvram_part;""",
        """static int
nvram_fastboot_consume(void)
{
#ifdef DODGE_ZERO_WRITE
\treturn 0;
#endif
\tint part = block_darwin_nvram_part;""",
    )

    # 6. loader_05_layout_run_kernel.inc: publish UI density independently of
    # GOP geometry. Recompute per payload; leave the V57 asset catalog at 3x.
    inc05 = xdir / "loader_05_layout_run_kernel.inc"
    replace_once(
        inc05,
        "static int\nrun_kernel(int have_checkpoint, uint64_t checkpoint)",
        """static int
dodge_native_panel(void)
{
\treturn PLAT == &platform_dodge && SCREEN.width == 1440 && SCREEN.height == 3168;
}

static uint32_t
dodge_display_scale(const char *identity, const char *cmdline)
{
\tstatic const char request[] = "dodge_ui_scale=4";
\tuint32_t scale = 3;
\tif (!dodge_native_panel() || !str_eq(identity, "v57")) return scale;
\tfor (const char *c = cmdline; *c; c++) {
\t\tif (c != cmdline && c[-1] != ' ') continue;
\t\tif (starts_with(c, "fbwidth=") || starts_with(c, "fbheight=") ||
\t\t    starts_with(c, "fbpitch=") || starts_with(c, "fbscale=")) return 3;
\t\tif (starts_with(c, "dodge_ui_scale=")) {
\t\t\tif (scale != 3 || !starts_with(c, request)) return 3;
\t\t\tchar end = c[sizeof(request) - 1];
\t\t\tif (end != 0 && end != ' ') return 3;
\t\t\tscale = 4;
\t\t}
\t}
\treturn scale;
}

static int
run_kernel(int have_checkpoint, uint64_t checkpoint)""",
    )
    replace_once(
        inc05,
        """\t/* what MobileGestalt answers "main screen scale" from: 3 device pixels per point */
\tdt_prop_u32(&w, "display-scale", 3);""",
        """\tuint32_t ui_scale = dodge_display_scale(id->name, pi.cmdline);
\tdt_prop_u32(&w, "display-scale", ui_scale);
\tif (ui_scale == 4) {
\t\tprint("dodge: native 1440x3168, requested UI scale 4, V57 artwork 3\\n");
\t}""",
    )
    replace_once(
        inc05,
        "static void\nprint_memory_map(void)\n{",
        "static efi_memory_descriptor\nprint_memory_map(void)\n{\n\tefi_memory_descriptor largest = { 0 };",
    )
    replace_once(
        inc05,
        """\t\tprint("GetMemoryMap failed\\n");
\t\treturn;
\t}
\tmemset(totals,""",
        """\t\tprint("GetMemoryMap failed\\n");
\t\treturn largest;
\t}
\tif (desc_size < sizeof(efi_memory_descriptor) || map_size > sizeof(map_buf) || map_size % desc_size != 0) {
\t\tprint("invalid EFI memory map dimensions\\n");
\t\treturn largest;
\t}
\tmemset(totals,""",
    )
    replace_once(
        inc05,
        "\t\tif (d->type < 16) {",
        """\t\tif (d->type == EfiConventionalMemory && d->pages > largest.pages) {
\t\t\tlargest = *d;
\t\t}
\t\tif (d->type < 16) {""",
    )
    replace_once(
        inc05,
        "\t}\n}\n\nstatic int\nchoose_window(",
        "\t}\n\treturn largest;\n}\n\nstatic int\nchoose_window(",
    )
    replace_once(
        inc05,
        """\tif (ufs_requested >= 2 && !hc_init()) {
\t\tkernel_resources_held = 1;
\t\tprint("ufs: UEFI transfer list unconfirmed; reset before starting another payload\\n");
\t\tset_result("returned-held", 0, 0);
\t\tcompose_logs(NULL, 0);
\t\treturn 1;
\t}
\tif (ufs_requested == 1) {
\t\tufs_survey();
\t}
\tif (ufs_requested >= 2) {
\t\tblock_start();
\t}""",
        """#ifndef DODGE_ZERO_WRITE
\tif (ufs_requested >= 2 && !hc_init()) {
\t\tkernel_resources_held = 1;
\t\tprint("ufs: UEFI transfer list unconfirmed; reset before starting another payload\\n");
\t\tset_result("returned-held", 0, 0);
\t\tcompose_logs(NULL, 0);
\t\treturn 1;
\t}
\tif (ufs_requested == 1) {
\t\tufs_survey();
\t}
\tif (ufs_requested >= 2) {
\t\tblock_start();
\t}
#endif""",
    )
    replace_once(
        inc05,
        "if (block_enabled) {",
        "#ifndef DODGE_ZERO_WRITE\n\tif (block_enabled) {",
    )
    replace_once(
        inc05,
        """\t\tif (n < BOOT_LINE_LENGTH - 1) ba->commandLine[n++] = ' ';
\t}
\tif (battery_requested) {""",
        """\t\tif (n < BOOT_LINE_LENGTH - 1) ba->commandLine[n++] = ' ';
\t}
#endif
\tif (battery_requested) {""",
    )

    patch_resident_window(xdir)

    # 6b. loader_06a_screen_ui.inc: K90 dual-buffer copy overlaps 1440x3168 (>12 MiB) on dodge
    inc06a = xdir / "loader_06a_screen_ui.inc"
    replace_once(
        inc06a,
        """static void
ui_flush_splash_fb(void)
{
\tif (skip_ufs_arbitration && SCREEN.base == 0xfc800000ULL) {
\t\tuint64_t bytes = (uint64_t)SCREEN.height * SCREEN.stride;
\t\tclean_dcache(SCREEN.base, SCREEN.base + bytes);
\t\tmemcpy((void *)(uintptr_t)0xfd400000ULL, (const void *)(uintptr_t)SCREEN.base, bytes);
\t\tclean_dcache(0xfd400000ULL, 0xfd400000ULL + bytes);
\t}
}""",
        """static void
ui_flush_splash_fb(void)
{
\tif (SCREEN.base == 0xfc800000ULL) {
\t\tuint64_t bytes = (uint64_t)SCREEN.height * SCREEN.stride;
\t\tclean_dcache(SCREEN.base, SCREEN.base + bytes);
\t\tif (PLAT == &platform_annibale) {
\t\t\tmemcpy((void *)(uintptr_t)0xfd400000ULL, (const void *)(uintptr_t)SCREEN.base, bytes);
\t\t\tclean_dcache(0xfd400000ULL, 0xfd400000ULL + bytes);
\t\t}
\t}
}""",
    )

    # 7. loader_06_usb_entry.inc: zero-write entry, dodge platform, disable destructive commands
    inc06 = xdir / "loader_06_usb_entry.inc"
    replace_once(
        inc06,
        '\t\t} else if (str_eq(var, "max-download-size")) {',
        """#ifdef DODGE_ZERO_WRITE
\t\t} else if (str_eq(var, "dodge-dxe-guard")) {
\t\t\tfb_reply("OKAY", dodge_helper_off ? "helper-off-v1" : "absent");
#endif
\t\t} else if (str_eq(var, "dodge-ui-scale")) {
\t\t\tfb_reply("OKAY", dodge_native_panel() ? "4" : "3");
\t\t} else if (str_eq(var, "dodge-ram16")) {
\t\t\tfb_reply("OKAY", dodge_native_panel() ? "1" : "0");
\t\t} else if (str_eq(var, "max-download-size")) {""",
    )
    replace_once(
        inc06,
        "static int usb_connected;",
        """static int usb_connected;
#ifdef DODGE_ZERO_WRITE
#include "dodge_dxe_deadline.inc"
static int dodge_host_replied;
#endif""",
    )
    replace_once(
        inc06,
        """\tif (EFI_ERROR(BS->locate_protocol(&usb_guid, NULL, &interface))) {""",
        """\tinterface = NULL;
\tefi_status lookup = BS->locate_protocol(&usb_guid, NULL, &interface);
#ifdef DODGE_ZERO_WRITE
\t/* Signal the init event once. Never retry StartEx on a partially initialized controller. */
\tconst efi_status not_found = EFI_ERROR_BIT | 14; /* EFI_NOT_FOUND */
\tfor (unsigned waited_ms = 0; lookup == not_found && waited_ms < 10000; waited_ms += 100) {
\t\tif (EFI_ERROR(BS->stall(100000))) break;
\t\tlookup = BS->locate_protocol(&usb_guid, NULL, &interface);
\t}
#endif
\tif (EFI_ERROR(lookup) || interface == NULL) {""",
    )
    replace_once(
        inc06,
        "|| GOP->mode == NULL ||",
        "|| GOP == NULL || GOP->mode == NULL ||",
    )
    replace_once(
        inc06,
        "\tusb_tx((const uint8_t *)msg, n);",
        """#ifdef DODGE_ZERO_WRITE
\tif (usb_tx((const uint8_t *)msg, n) == (int64_t)n) {
\t\tdodge_host_replied = 1;
\t}
#else
\tusb_tx((const uint8_t *)msg, n);
#endif""",
    )
    replace_once(
        inc06,
        """usb_command_loop(void)
{
\tscreen_quiet = 1;""",
        """usb_command_loop(void)
{
#ifdef DODGE_ZERO_WRITE
\tconst uint64_t started = READ_SYSREG(CNTVCT_EL0);
\tconst uint64_t freq = READ_SYSREG(CNTFRQ_EL0);
#endif
\tscreen_quiet = 1;""",
    )
    replace_once(
        inc06,
        """\t\tif (!usb_connected || firmware_fault || usb_out_lost || usb_in_lost) {
\t\t\tramdisk_fail();""",
        """#ifdef DODGE_ZERO_WRITE
\t\tif (!dodge_host_replied &&
\t\t    (freq == 0 || READ_SYSREG(CNTVCT_EL0) - started >= HOST_SILENCE_SECONDS * freq)) {
\t\t\tprint("dodge: no fastboot handshake; restarting\\n");
\t\t\treboot();
\t\t}
#endif
\t\tif (!usb_connected || firmware_fault || usb_out_lost || usb_in_lost) {
\t\t\tramdisk_fail();""",
    )
    replace_once(
        inc06,
        """\t\t} else if (starts_with(cmd, "oem logwrite") && loader_slot != 'a') { /* it writes boot_a */
\t\t\tfb_reply("FAIL", "boot_a does not hold the loader");
\t\t} else if (starts_with(cmd, "oem logwrite")) {
\t\t\t/* Fallback that lets log land on boot_a when no logdump exists */
\t\t\tfb_reply("OKAY", "");
\t\t\tlog_fallback_boot_a_allowed = 1;
\t\t\tflush_log();
\t\t\tlog_fallback_boot_a_allowed = 0;
\t\t} else if (starts_with(cmd, "oem probe")) {
\t\t\tfb_reply("OKAY", "");
\t\t\tprobe_boot_a();
\t\t} else if (str_eq(cmd, "flash:boot_a") || str_eq(cmd, "flash:boot_b") || str_eq(cmd, "oem flash_boot")) {
\t\t\tchar slot = cmd[0] == 'f' ? cmd[11] : loader_slot; /* has to be the loader's own slot */
\t\t\tconst char *err = slot_flash_boot_image(slot, payload_bytes);
\t\t\tfb_reply(err == NULL ? "OKAY" : "FAIL", err == NULL ? "" : err);
\t\t} else if (str_eq(cmd, "oem android")) {
\t\t\tif (kernel_resources_held) {
\t\t\t\tfb_reply("FAIL", "kernel resources held: run oem stop first");
\t\t\t} else {
\t\t\t\tconst char *err = slot_set_active_other();
\t\t\t\tfb_reply(err ? "FAIL" : "OKAY", err ? err : "");
\t\t\t\tif (!err) reboot();
\t\t\t}""",
        """\t\t} else if (starts_with(cmd, "oem logwrite") || starts_with(cmd, "oem probe") ||
\t\t    str_eq(cmd, "flash:boot_a") || str_eq(cmd, "flash:boot_b") ||
\t\t    str_eq(cmd, "oem flash_boot") || str_eq(cmd, "oem android")) {
#ifdef DODGE_ZERO_WRITE
\t\t\tfb_reply("FAIL", "disabled in zero-write RAM-boot mode");
#else
\t\t\tfb_reply("FAIL", "not supported");
#endif""",
    )
    replace_once(
        inc06,
        """\t\t\tif (PLAT == &platform_annibale || kernel_resources_held || firmware_fault) {""",
        """\t\t\tif (PLAT == &platform_annibale || PLAT == &platform_dodge || kernel_resources_held || firmware_fault) {""",
    )
    replace_once(
        inc06,
        """#ifdef DIRECT_PHONE_PLAT
\t\t/* A phone build selects annibale even without GOP (splash_region 0xfc800000+0x2b00000, P11 1156x2510). */
\t\tPLAT = &platform_annibale;
\t\tSCREEN.base = platform_annibale.fb_base;
\t\tSCREEN.width = 1156;
\t\tSCREEN.height = 2510;
\t\tSCREEN.stride = 1156 * 4;
\t\tprint("display assumed at %x: LK splash region\\n", SCREEN.base);
#endif
\t} else {
\t\tSCREEN.base = GOP->mode->fb_base;
\t\tSCREEN.width = GOP->mode->info->width;
\t\tSCREEN.height = GOP->mode->info->height;
\t\tSCREEN.stride = GOP->mode->info->pixels_per_scanline * 4;
\t\tfor (unsigned i = 0; i < sizeof(platforms) / sizeof(platforms[0]); i++)
\t\t\tif (platforms[i]->fb_base == SCREEN.base)
\t\t\t\tPLAT = platforms[i];
#ifdef DIRECT_PHONE_PLAT
\t\t/* built for one phone: a framebuffer none of the known ones matches is ours */
\t\tif (PLAT == &platform_qemu_virt)
\t\t\tPLAT = &platform_annibale;
#else
\t\tif (PLAT == &platform_qemu_virt)
\t\t\tramfb_phone_screen();
#endif
\t\tprint("display %d x %d at %x\\n", (uint64_t)SCREEN.width, (uint64_t)SCREEN.height, SCREEN.base);
\t}
\tprint("platform %s\\n", PLAT->name);
\tskip_ufs_arbitration = (PLAT == &platform_annibale); /* Native UFS driver owns controller setup on K90. */
\tinstall_exception_hook();
\twdt_arm();
\tscreen_quiet = 1;
\tint have_payload = parse_payload(&pi, 0);
\tmenu_kernel_version(pi.kernel, pi.kernel_size);   /* for the menu footer: unknown without a kernel */
\tblock_start();
\tinspect_storage();
\tmenu_ios_title = menu_read_ios_title();
\tslot_detect();
\t/* Start USB peripheral before the boot menu so host tools can interrupt or attach at any time. */
\t(void)usb_start();
\tint menu_choice = nvram_fastboot_consume() ? MENU_CHOICE_FASTBOOT : ui_boot_menu();""",
        """#ifdef DIRECT_DODGE_PLAT
\t\tPLAT = &platform_dodge;
\t\tSCREEN.base = platform_dodge.fb_base;
\t\tSCREEN.width = 1440;
\t\tSCREEN.height = 3168;
\t\tSCREEN.stride = 1440 * 4;
\t\tprint("display assumed at %x: OnePlus 13 splash region\\n", SCREEN.base);
#elif defined(DIRECT_PHONE_PLAT)
\t\t/* A phone build selects annibale even without GOP (splash_region 0xfc800000+0x2b00000, P11 1156x2510). */
\t\tPLAT = &platform_annibale;
\t\tSCREEN.base = platform_annibale.fb_base;
\t\tSCREEN.width = 1156;
\t\tSCREEN.height = 2510;
\t\tSCREEN.stride = 1156 * 4;
\t\tprint("display assumed at %x: LK splash region\\n", SCREEN.base);
#endif
\t} else {
\t\tSCREEN.base = GOP->mode->fb_base;
\t\tSCREEN.width = GOP->mode->info->width;
\t\tSCREEN.height = GOP->mode->info->height;
\t\tSCREEN.stride = GOP->mode->info->pixels_per_scanline * 4;
\t\tfor (unsigned i = 0; i < sizeof(platforms) / sizeof(platforms[0]); i++)
\t\t\tif (platforms[i]->fb_base == SCREEN.base)
\t\t\t\tPLAT = platforms[i];
#ifdef DIRECT_DODGE_PLAT
\t\tif (PLAT == &platform_qemu_virt)
\t\t\tPLAT = &platform_dodge;
#elif defined(DIRECT_PHONE_PLAT)
\t\t/* built for one phone: a framebuffer none of the known ones matches is ours */
\t\tif (PLAT == &platform_qemu_virt)
\t\t\tPLAT = &platform_annibale;
#else
\t\tif (PLAT == &platform_qemu_virt)
\t\t\tramfb_phone_screen();
#endif
\t\tprint("display %d x %d at %x\\n", (uint64_t)SCREEN.width, (uint64_t)SCREEN.height, SCREEN.base);
\t}
\tprint("platform %s\\n", PLAT->name);
\tskip_ufs_arbitration = (PLAT == &platform_annibale || PLAT == &platform_dodge);
\tinstall_exception_hook();
\twdt_arm();
\tscreen_quiet = 1;
\tint have_payload = parse_payload(&pi, 0);
\tmenu_kernel_version(pi.kernel, pi.kernel_size);   /* for the menu footer: unknown without a kernel */
#ifdef DODGE_ZERO_WRITE
\tprint("zero-write RAM-boot mode: skipping UFS block_start, storage probe, GPT slot maintenance\\n");
\tefi_memory_descriptor largest = print_memory_map();
\tscreen_quiet = 0;
\tif (largest.pages != 0) {
\t\tprint("dodge: largest EFI free range before USB: base %x, %d MiB\\n", largest.phys_start, largest.pages >> 8);
\t}
\tprint("dodge: starting USB\\n");
\tif (!usb_start()) {
\t\tprint("dodge: USB unavailable; restarting\\n");
\t\treboot();
\t}
\tif (!dodge_deadline_handoff((const struct payload_header *)PAYLOAD_BASE,
\t    (volatile uint32_t *)DODGE_HELPER_MAILBOX)) {
\t\tprint("dodge: DXE deadline handoff failed; restarting\\n");
\t\treboot();
\t}
\tscreen_quiet = 1;
\tint menu_choice = MENU_CHOICE_FASTBOOT;
#else
\tblock_start();
\tinspect_storage();
\tmenu_ios_title = menu_read_ios_title();
\tslot_detect();
\t/* Start USB peripheral before the boot menu so host tools can interrupt or attach at any time. */
\t(void)usb_start();
\tint menu_choice = nvram_fastboot_consume() ? MENU_CHOICE_FASTBOOT : ui_boot_menu();
#endif""",
    )
    replace_once(
        inc06,
        """\tif (menu_choice != MENU_CHOICE_IOS) {
\t\tif (menu_choice == MENU_CHOICE_FASTBOOT) slot_maintain_current();
\t\t(void)menu_enter_fastboot();
\t\tif (USB != NULL || usb_start()) {
\t\t\tflush_log();
\t\t\tusb_command_loop();
\t\t}
\t} else {
\t\tslot_maintain_current();
\t}""",
        """\tif (menu_choice != MENU_CHOICE_IOS) {
#ifndef DODGE_ZERO_WRITE
\t\tif (menu_choice == MENU_CHOICE_FASTBOOT) slot_maintain_current();
#endif
\t\t(void)menu_enter_fastboot();
\t\tif (USB != NULL || usb_start()) {
\t\t\tflush_log();
\t\t\tusb_command_loop();
\t\t}
\t} else {
#ifndef DODGE_ZERO_WRITE
\t\tslot_maintain_current();
#endif
\t}""",
    )

    # 8. Also patch mkxnuimg.py to accept BOOT_HEADER=4 and actual FD_SIZE (like dodge)
    mkimg = kdir / "mkxnuimg.py"
    replace_once(
        mkimg,
        """    fd = open(parts['fd'], 'rb').read()
    assert len(fd) == fd_size, hex(len(fd))""",
        """    fd = open(parts['fd'], 'rb').read()
    if len(fd) != fd_size:
        raise SystemExit(f'FD length mismatch: file {len(fd):#x} != FD_SIZE {fd_size:#x}')""",
    )
    replace_once(
        mkimg,
        """        subprocess.check_call([sys.executable, parts['mkbootimg'], '--kernel', kernel, '--ramdisk', parts['ramdisk'],
                               '--header_version', '1', '-o', args.output])""",
        """        header_ver = os.environ.get('BOOT_HEADER', '1')
        subprocess.check_call([sys.executable, parts['mkbootimg'], '--kernel', kernel, '--ramdisk', parts['ramdisk'],
                               '--header_version', header_ver, '-o', args.output])""",
    )

    print("patch_dodge_ram_loader.py: OnePlus 13 RAM loader patches applied cleanly")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
