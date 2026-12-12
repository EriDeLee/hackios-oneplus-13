"""PJZ110 / OxygenOS .402: Peach v2 RC0, Ganges 2.0 on SE14."""
from pathlib import Path
import shutil
import sys


def change(file: Path, old: str, new: str):
    text = file.read_text(encoding="utf-8")
    if text.count(old) != 1:
        raise RuntimeError(f"unexpected {file.name} context: {old[:65]!r}")
    file.write_text(text.replace(old, new), encoding="utf-8")


def power(file: Path):
    # Do not select K90's extra antenna rail, S1D or its PDC messages.
    src = file.read_text(encoding="utf-8")
    for start, end, replacement in [
        ('\t{ "ldok6", "card', '\n};', '''\t{ "smpd4", "Peach AON / BT DIG", 876, 876000, 1036000, false },
\t{ "smpf5", "Peach DIG / BT AON", 876, 876000, 1000000, false },
\t{ "smpg3", "Peach RFA1", 1860, 1860000, 2000000, false },
\t{ "smpi7", "Peach RFA2", 1312, 1312000, 1340000, false },'''),
        ('\t"{class: wlan_pdc, ss: rf, res: s3g.v, upval: 1856}', '\n};', '''\t"{class: wlan_pdc, ss: rf, res: s5f.m, enable: 1}",
\t"{class: wlan_pdc, ss: rf, res: s5f.v, enable: 1}",
\t"{class: wlan_pdc, ss: rf, res: s5f.v, upval: 876}",
\t"{class: wlan_pdc, ss: rf, res: s5f.v, dwnval: 876}",'''),
    ]:
        a = src.index(start)
        b = src.index(end, a)
        src = src[:a] + replacement + src[b:]
    file.write_text(src, encoding="utf-8")
    change(file, "wr(d + 0x04, rd(d + 0x04) | 0x107);", "wr(d + 0x04, 2);")
    change(file, "static void\naop_pdc(void)", "static bool\naop_pdc(void)")
    change(file, "\t    (unsigned)(sizeof(pdc_messages) / sizeof(pdc_messages[0])));",
           "\t    (unsigned)(sizeof(pdc_messages) / sizeof(pdc_messages[0])));\n\treturn taken == 4;")
    change(file, "\t\t\taop_pdc();", "\t\t\tif (!aop_pdc()) return false;")
    change(file, "\t\t\twr(aoss + box, 0);\n\t\t\tbreak;", "\t\t\tbreak;")
    change(file, "\t\tif ((rd(core + 0x2000 + 4 * channel) >> 8 & 0xfff) == pin->ppid) {",
           """\t\tif ((rd(core + 0x2000 + 4 * channel) >> 8 & 0xfff) == pin->ppid &&
\t\t    !(rd(cnfg + 4 * channel) & 7)) {""")
    src = file.read_text(encoding="utf-8")
    a = src.index("static void\npmic_gpio(")
    b = src.index("/* ---- B, H, J:", a)
    body = src[a:b].replace("static void", "static bool").replace("return;", "return false;")
    body = body.replace('\tpmic_gpio_read(pin, obsrv + 0x20UL * channel, channel, "as set");',
                        '''\tvm_offset_t ch = obsrv + 0x20UL * channel;
\tannibale_spmi_lock();
\twr(ch, 1u << 27 | 0x40u << 4 | 7);
\tstatus = spmi_wait(ch);
\tuint32_t lo = rd(ch + 0x18), hi = rd(ch + 0x1c);
\tannibale_spmi_unlock();
\treturn (status & 15) == 1 && (lo & 3) == 1 && (hi & 0x8000ff) == (0x800000u | pin->writes[4][1]);''')
    file.write_text(src[:a] + body + src[b:], encoding="utf-8")
    change(file, 'pmic_gpio(&sleep_clock_pin, strcmp(source, "board") == 0);',
           'if (strcmp(source, "board") || !pmic_gpio(&sleep_clock_pin, true)) return false;')
    for pin in ["bt_en_pin_low", "bt_en_pin"]:
        change(file, f"pmic_gpio(&{pin}, true);", f"if (!pmic_gpio(&{pin}, true)) return false;")


def bluetooth(file: Path):
    change(file, "static void\nboard_id(void)", "static bool\nboard_id(void)")
    change(file, '\t\tbt_say("bt: board: id %#x\\n", chip.board);',
           '\t\tbt_say("bt: board: id %#x\\n", chip.board);\n\t\treturn true;')
    change(file, '\t\tbt_say("bt: board: no id (%u bytes); the default NVM goes\\n", n);',
           '\t\tbt_say("dodge: Ganges missing board ID (%u bytes), stopping\\n", n);')
    change(file, "\n}\n\nstruct edit {", "\n\treturn false;\n}\n\nstruct edit {")
    change(file, "\t\tif (data[0] != 1) {", """\t\tif (size64 != 228848 || memcmp(data, "\\177ELF\\1\\1\\1", 7)) {""")
    change(file, "\t\tmode = data[14];", "\t\tmode = 3; /* Ganges ELF: only the last segment is acknowledged. */")
    change(file, "bool answer = nvm || mode == 0;", "bool answer = nvm || mode == 0 || sent + piece == size;")
    text = file.read_text(encoding="utf-8")
    start = text.index("\tif (!nvm && mode != 0) {")
    end = text.index('\tbt_say("bt: %s: taken, %u pieces', start)
    file.write_text(text[:start] + text[end:], encoding="utf-8")
    change(file, """\t\t\tbreak;
\t\t}
\t\tif (id == NVM_TAG_HCI""", """\t\t\treturn false;
\t\t}
\t\tif (id == NVM_TAG_HCI""")
    change(file, "\treturn hci;\n}", "\treturn hci && i == length && at + length == size;\n}")
    change(file, """\tif (!select_download_rate()) {""", """\tif (chip.product != 0x21 || chip.soc != 0x40210200 || chip.rom != 0x0200) {
\t\tbt_say("dodge: Ganges ROM mismatch, no download\\n");
\t\treturn;
\t}
\tbt_say("dodge: Ganges 2.0 verified on SE14\\n");
\tif (!select_download_rate()) {""")
    change(file, '"hmtbtfw%02x.tlv", chip.rom_ver);', '"gngbtfw%02x.mbn", chip.rom_ver);')
    change(file, '"hmtbtfw%02x.ver", chip.rom_ver);', '"gngbtfw%02x.ver", chip.rom_ver);')
    change(file, "\tboard_id();\n\tif (!nvm(nvm_used, sizeof(nvm_used))) {",
           "\tif (!board_id() || !nvm(nvm_used, sizeof(nvm_used))) {")
    change(file, 'snprintf(names[count++], sizeof(names[0]), "hmtnv%02x.bin", chip.rom_ver);',
           'if (!chip.board) snprintf(names[count++], sizeof(names[0]), "gngbtnv%02x.bin", chip.rom_ver);')
    for suffix in ("x", "02x", "04x"):
        change(file, f'"hmtnv%02x.b%{suffix}"', f'"gngbtnv%02x.b%{suffix}"')
    change(file, "\t\tannibale_bt_ios_serve(addr);", """\t\tif (manufacturer != 0x1d || !(addr[0] | addr[1] | addr[2] | addr[3] | addr[4] | addr[5])) {
\t\t\tbt_say("dodge: Ganges incomplete HCI identity\\n");
\t\t\treturn;
\t\t}
\t\tannibale_bt_ios_serve(addr);""")


def patch_radio(kdir: Path, repo: Path):
    dev = kdir / "xnu/files/bsd/dev"
    mhi = dev / "mhi"
    ann = dev / "annibale"
    power(mhi / "mhi_pcie_power.c")
    bluetooth(ann / "annibale_bt_hci.c")
    pci = mhi / "mhi_pcie.c"
    fw = mhi / "mhi_pcie_fw.c"
    shutil.copy2(repo / "kernel/files/bsd/dev/dodge/dodge_radio_dma.inc", mhi)
    change(pci, "void mhi_pcie_msi_init(uint64_t msi_phys);",
           "void mhi_pcie_msi_init(uint64_t msi_phys);\nextern void annibale_bt_ios_ended(void);")
    bt = kdir / "xnu/files/iokit/Kernel/AnnibaleBT.cpp"
    change(bt, "static void\nbt_default_address(uint8_t out[6])\n{",
           """extern "C" bool annibale_wifi_radio_address(uint8_t *);
static void
bt_default_address(uint8_t out[6])
{
\tif (annibale_wifi_radio_address(out)) {
\t\tout[5] ^= 1;
\t\treturn;
\t}""")
    change(pci, "#define WCN7850_DEVICE            0x1107", "#define WCN7850_DEVICE            0x110e")
    change(pci, "static uint32_t ep_vendor, ep_device, ep_bar0, ep_bar1;",
           "static uint32_t ep_vendor, ep_device, ep_bar0, ep_bar1;\nstatic bool peach_v2, bar0_ok;")
    change(pci, "\tsize = ~mask + 1u;", "\tsize = ~mask + 1u;\n\tbar0_ok = size == 0x200000 && !io && type == 2;")
    change(pci, "ep_alive = ep_vendor == WCN_VENDOR;",
           "ep_alive = ep_vendor == WCN_VENDOR && ep_device == WCN7850_DEVICE && !(ep_conf(4) & 7);")
    change(pci, "\t\tshow_bars();", "\t\tif (ep_alive) show_bars();")
    change(pci, "if (power && ep_alive && (ep_bar0", "if (power && ep_alive && bar0_ok && !ep_bar1 && (ep_bar0")
    change(pci, "\t\t\tenable_ep_msi();", "\t\t\tif (peach_v2) enable_ep_msi();")
    change(pci, "wr(conf + 0x04, cmd | 0x0406u);", "wr(conf + 0x04, (cmd & 0xffffu) | 0x0402u);")
    change(pci, "\twr(conf + 0x04, rd(conf + 0x04) | 0x6);               /* memory space, bus master */",
           """\t/* BAR2 only reports the correct size AFTER BAR0 assignment.
\t * Do not enable mastering before the isolated DMA domain is ready. */
\tif ((ep_conf(0x10) & ~15u) != base || ep_conf(0x14)) return;
\tuint32_t orig = ep_conf(0x18);
\tif ((orig & ~8u) != 4 || ep_conf(0x1c)) return;
\twr(conf + 0x18, ~0u);
\twr(conf + 0x1c, ~0u);
\tuint32_t mask = ep_conf(0x18) & ~15u, upper = ep_conf(0x1c);
\twr(conf + 0x1c, 0);
\twr(conf + 0x18, orig);
\tif (mask != 0xffff8000 || upper != ~0u || ep_conf(0x18) != orig || ep_conf(0x1c)) {
\t\tprintf("dodge: unsupported Peach BAR2 mask %#x, no firmware\\n", mask);
\t\treturn;
\t}
\twr(conf + 0x18, 0x40300000 | orig);
\tif ((ep_conf(0x18) & ~15u) != 0x40300000) return;
\twr(conf + 0x04, 2);
\tif ((ep_conf(4) & 7) != 2) return;
\tpeach_v2 = true;
\tbase = 0x40300000;
\tprintf("dodge: Peach v2 17cb:110e BAR2 32 KiB\\n");""")
    for name in ("LBAR", "LTAR"):
        change(pci, f"wr(iatu + IATU_{name}(1), where);", f"wr(iatu + IATU_{name}(1), 0x40300000u);")
    change(pci, "if (steps < 4 || !link_up)", "if (steps < 4 || !link_up || !peach_v2)")
    change(pci, '\t} else if (strcmp(last, "m3.bin") == 0) {', '''\t} else if (!strcmp(last, "tmel_peach_20.elf")) {
\t\tfile = "tmel_peach_20.elf";
\t} else if (!strcmp(last, "aux_ucode.bin")) {
\t\tfile = "aux_ucode20.elf";
\t} else if (strcmp(last, "m3.bin") == 0) {''')
    change(pci, "\tif (!readable && power) {", """\tif (readable && power) {
\t\tprintf("dodge: RC0 already running, refusing a second owner\\n");
\t\treadable = false;
\t\tgoto out;
\t}
\tif (!readable && power) {""")
    change(pci, "\t\tmsi_sink = PCIE_MSI_PHYS;", """\t\tif (steps >= 7) goto out;
\t\tmsi_sink = PCIE_MSI_PHYS;""")
    change(pci, "\t\tannibale_bt_start();\n\t}\n\tprintf(\"pcie: the survey",
           "\t\tannibale_bt_start();\n\t} else { annibale_bt_ios_ended(); }\n\tprintf(\"pcie: the survey")
    change(pci, '\tPE_parse_boot_argn("pcie_pause",', '''\tuint32_t requested = 0;
\tif (!platform_is_dodge() || !PE_parse_boot_argn("dodge_radio", &requested, sizeof(requested)) ||
\t    requested != 1 || steps != 10) return;
\tPE_parse_boot_argn("pcie_pause",''')
    change(fw, "\t    mb < 32 || low == 0 || low + (mb << 20) > 0x100000000ULL) {",
           "\t    mb != 128 || low < 0x98000000ull || low > 0xa8000000ull || (low & 0x1fffff)) {")
    change(fw, "\tif (image == NULL || disk_size == 0 || disk_size > MAX_SEGMENTS * SEGMENT) {",
           "\tif (which != 2 || image == NULL || disk_size != 6840384 || memcmp(image, \"\\177ELF\", 4)) {")
    change(fw, "\tsid_table(card->parf);", "\tif ((rd(card->dm_core + 4) & 7) != 2 || (rd(conf + 4) & 7) != 2) return false;")
    change(fw, "\t\tstreams_ready = smmu_pass(0x1400) && smmu_pass(0x1401);",
           "\t\tstreams_ready = dodge_radio_map(card->parf);")
    change(fw, "\tcard_link_setup(sink_pa);", """\tcard_link_setup(sink_pa);
\twr(card->dm_core + 4, 6);
\twr(conf + 4, 6);
\tif ((rd(card->dm_core + 4) & 7) != 6 || (rd(conf + 4) & 7) != 6) return false;""")
    src = fw.read_text(encoding="utf-8")
    start = src.index("/* STREAM to the last bank")
    end = src.index("/* ---- the card ", start)
    # Do not read a bank that has not been assigned to the host.
    start = src.index('\tprintf("pcie: step 7: %u of %u matches', 0, start)
    src = src[:start] + '''\tprintf("pcie: %u/%u stream slots in use\\n", used, smmu_streams);
\treturn true;
}

#include "dodge_radio_dma.inc"

''' + src[end:]
    fw.write_text(src, encoding="utf-8")
    change(fw, 'static uint32_t smmu_streams, smmu_bank, smmu_cb;', 'static uint32_t smmu_streams;')
    change(fw, '\tsmmu_bank = banks - 1;\n\tsmmu_cb = (pages + smmu_bank) * 0x1000;\n', '')


def patch_wifi(kdir: Path):
    bus = kdir / "wifi/lx/ath12k/lx_pci.c"
    change(bus, "#define WCN7850_DEVICE\t\t0x1107", "#define WCN7850_DEVICE\t\t0x110e")
    change(bus, "if ((ret = ath12k_wifi7_hw_init(ab)) != 0 || (ret = ath12k_core_pre_init(ab)) != 0 ||",
           """if ((ret = ath12k_wifi7_hw_init(ab)) != 0) return (-ret);
\t/* 6d82333's ath12k supplies the shared Wi-Fi 7 transport. Override
\t * the Peach CE sizes before it allocates any rings. */
\tstatic struct ath12k_hw_params peach;
\tstatic struct ce_attr host[9];
\tstatic struct ce_pipe_config target[9];
\tpeach = *ab->hw_params;
\tif (peach.ce_count != 9 || peach.target_ce_count != 9) return (EINVAL);
\tmemcpy(host, peach.host_ce_config, sizeof(host));
\tmemcpy(target, peach.target_ce_config, sizeof(target));
\thost[2].src_sz_max = host[3].src_sz_max = 3520;
\thost[2].dest_nentries = host[4].src_nentries = 256;
\thost[5].src_sz_max = 2048;
\thost[5].dest_nentries = 0;
\ttarget[2].nbytes_max = target[3].nbytes_max = __cpu_to_le32(3520);
\ttarget[5].nentries = 0;
\tpeach.host_ce_config = host;
\tpeach.target_ce_config = target;
\tpeach.name = "OnePlus 13 Peach v2";
\tpeach.internal_sleep_clock = false;
\tpeach.fw.download_aux_ucode = true;
\tpeach.qmi_service_ins_id = 1;
\tpeach.supports_shadow_regs = false;
\tpeach.supports_aspm = false;
\tpeach.supports_suspend = false;
\tpeach.qmi_cnss_feature_bitmap = BIT(CNSS_QDSS_CFG_MISS_V01) | BIT(CNSS_AUX_UC_SUPPORT_V01);
\tab->hw_params = &peach;
\tif ((ret = ath12k_core_pre_init(ab)) != 0 ||""")


def patch_qmi(kdir: Path):
    qmi = kdir / "xnu-deps/build/ath12k/src/ath12k/qmi.c"
    hook = "static noinline_for_stack\nint ath12k_qmi_event_load_bdf("
    source = Path(__file__).resolve().parents[1] / "kernel/files/bsd/dev/dodge/dodge_peach_qmi.inc"
    change(qmi, hook, source.read_text(encoding="utf-8") + "\n" + hook)
    anchor = "\tret = ath12k_qmi_load_bdf_qmi(ab, ATH12K_QMI_BDF_TYPE_REGDB);"
    change(qmi, anchor, "\tret = dodge_peach_tme(ab);\n\tif (ret) return ret;\n" + anchor)


if __name__ == "__main__":
    kernel = Path(sys.argv[1])
    patch_wifi(kernel)
    patch_qmi(kernel)
