#!/usr/bin/env python3
"""Add instrumentation only to the separate memprobe build of the pinned trees."""
import argparse
import shutil
from pathlib import Path


HEADER = Path(__file__).with_name("DodgeProbe.h")


def edit(path, replacements):
    with path.open(encoding="utf-8", newline="") as stream:
        original = stream.read()
    text = original.replace("\r\n", "\n")
    for old, new in replacements:
        if text.count(old) != 1:
            raise ValueError(f"{path}: expected one anchor: {old[:65]!r}")
        text = text.replace(old, new)
    with path.open("w", encoding="utf-8", newline="\r\n" if "\r\n" in original else "\n") as stream:
        stream.write(text)


def before(anchor, code):
    return anchor, code + "\n" + anchor


def after(anchor, code):
    return anchor, anchor + "\n" + code


def firmware(mu, screen=False):
    core = mu / "Mu_Basecore"
    pkg = mu / "Silicon/Silicium/SiliciumPkg"
    if screen:
        # Without UFS, OplusProject calls GetBootLU on a missing card interface.
        # Dropping just the forced start still permits normal DXE dispatch.
        include = mu / "Platforms/OnePlus/dodgePkg/Include"
        entry = "  INF Binaries/dodge/QcomPkg/Drivers/OcdtDxe/OplusProject.inf\n"
        for name in ("APRIORI.inc", "DXE.inc"):
            edit(include / name, [(entry, "")])
    shutil.copyfile(HEADER, core / "MdePkg/Include/Library/DodgeProbe.h")
    memory = mu / "Platforms/OnePlus/dodgePkg/Library/MemoryMapLib/MemoryMapLib.c"
    edit(memory, [before("  // Other Memory Regions",
                         '  {"RR_Ramoops", 0x880000000ULL, 0x00040000, AddMem, '
                         'MEM_RES, WRITE_COMBINEABLE, Reserv, UNCACHED_UNBUFFERED},\n'
                         '  {"RR_Pmsg", 0x880040000ULL, 0x00200000, HobOnlyNoCacheSetting, '
                         'MEM_RES, WRITE_COMBINEABLE, Reserv, UNCACHED_UNBUFFERED},\n')])
    include = "#include <Library/DodgeProbe.h>"
    types = "#define DP_UINTN UINTN\n#define DP_UINT32 UINT32\n"
    edk = types + "#define DP_GET_MAP(n,b,k,s,v) gBS->GetMemoryMap((n),(EFI_MEMORY_DESCRIPTOR *)(b),(k),(s),(v))\n" + include
    dxe = types + "#define DP_GET_MAP(n,b,k,s,v) CoreGetMemoryMap((n),(EFI_MEMORY_DESCRIPTOR *)(b),(k),(s),(v))\n" + include
    edit(core / "MdeModulePkg/Core/Dxe/DxeMain/DxeMain.c", [
        before("  CoreDispatcher ();", "  dp_record (1, 0, 0, 0);"),
        after("  CoreDispatcher ();", "  dp_record (5, 0, 0, 0);"),
        after('#include "DxeMain.h"', dxe),
    ])
    ram = pkg / "Drivers/RamManagerDxe/RamManager.c"
    screen_output = (
        '#define DP_SHOW_MAP(status, base, bytes) DEBUG ((EFI_D_WARN, '
        '"DODGE EFI BEFORE USB: status=%u base/detail=0x%Lx bytes=0x%Lx\\n", '
        '(UINT32)(status), (UINT64)(base), (UINT64)(bytes)))\n'
        if screen else ""
    )
    edit(ram, [
        after("#include <Library/SortLib.h>", "#define DODGE_PROBE_MAP 1\n" + screen_output + edk),
        before("  // Get EFI Memory Map\n  Status = GetEfiMemoryMap ();", "  dp_record (2, 0, 0, 0);"),
        after("    FreePool (MemoryRange);\n  }", """
  dp_record (3, EFI_ERROR (Status) ? 1 : 0, (dp_u64)Status, 0);
  if (!EFI_ERROR (Status)) {
    dp_snapshot (4);
  }"""),
    ])
    bds = pkg / "Library/BootManagerLib"
    edit(bds / "BootManager.c", [
        after('#include "XnuLoader.h"', edk),
        before("  // Setup Secure Boot", "  dp_record (6, 0, 0, 0);"),
        before("  XnuLogInit ();", "  dp_record (7, 0, 0, 0);"),
        before('  XnuLog ("bds: AfterConsole\\n");', "  dp_record (8, 0, 0, 0);"),
    ])
    edit(bds / "XnuLoader.c", [
        after('#include "XnuLoader.h"', edk),
        before("  (VOID)XnuLogInit ();", "  dp_record (9, 0, 0, 0);"),
        before("        Status = gBS->StartImage (Handle, NULL, NULL);", "        dp_record (10, 0, 0, 0);"),
    ])


def loader(kernel):
    xnu = kernel / "xnuloader"
    shutil.copyfile(HEADER, xnu / "DodgeProbe.h")
    edit(xnu / "loader.c", [before('#include "loader_05_layout_run_kernel.inc"', """
#ifndef DODGE_ZERO_WRITE
#error The dodge memory probe requires the zero-write loader
#endif
#define DODGE_PROBE_MAP 1
#define DP_UINTN uint64_t
#define DP_UINT32 uint32_t
#define DP_GET_MAP(n, b, k, s, v) BS->get_memory_map((n), (b), (k), (s), (v))
#include "DodgeProbe.h"
""".strip())])
    entry = xnu / "loader_06_usb_entry.inc"
    edit(entry, [
        before("\tBS->set_watchdog_timer(0, 0, 0, NULL);", "\tdp_record(11, 0, 0, 0);"),
        before('\tprint("dodge: starting USB\\n");', "\tdp_snapshot(12);\n\tdp_record(13, 0, 0, 0);"),
        before('\t\tprint("dodge: USB unavailable; restarting\\n");', "\t\tdp_record(18, 1, 0, 0);"),
        before("\tscreen_quiet = 1;\n\tint menu_choice = MENU_CHOICE_FASTBOOT;",
               "\tdp_record(14, 0, 0, 0);\n\tdp_snapshot(15);"),
        before("\t\tdodge_host_replied = 1;", """\t\tif (!dodge_host_replied) {
\t\t\tdp_record(16, 0, 0, 0);
\t\t\tdp_snapshot(17);
\t\t}"""),
        before("\tmenu_host_command(cmd);", """\t/* This image can only report diagnostics and return to Android. */
\tif (!starts_with(cmd, "getvar:") && !str_eq(cmd, "oem memmap") &&
\t    !str_eq(cmd, "oem log") && !str_eq(cmd, "upload") && !str_eq(cmd, "reboot")) {
\t\tfb_reply("FAIL", "memory probe only");
\t\treturn;
\t}"""),
    ])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("part", choices=["firmware", "loader"])
    parser.add_argument("tree", type=Path)
    parser.add_argument("--screen", action="store_true", help="print the measured pre-USB range on DEBUG firmware")
    args = parser.parse_args()
    if args.part == "firmware":
        firmware(args.tree, screen=args.screen)
    elif args.screen:
        parser.error("--screen applies to firmware only")
    else:
        loader(args.tree)
