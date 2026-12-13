"""PJZ110 / OxygenOS .402: Peach v2 RC0, Ganges 2.0 on SE14."""
from pathlib import Path
import shutil
import sys
from patch_dodge_wifi import patch_dwell, patch_peach, patch_station


def change(file: Path, old: str, new: str):
    text = file.read_text(encoding="utf-8")
    if text.count(old) != 1:
        raise RuntimeError(f"unexpected {file.name} context: {old[:65]!r}")
    file.write_text(text.replace(old, new), encoding="utf-8")


def preserve_boot_votes(file: Path):
    # PJZ110 handoff: TCS0 carries two active ARC votes, not K90's DDR
    # batch. Never assign that slot, never clear it, never touch those
    # two resources. Permit only independent VRM requests in TCS1/2.
    change(file, "\t\t\t\tbool foreign = (control & TCS_TRIGGER) != 0 || enabled != 0;",
           """\t\t\t\tbool foreign = (control & TCS_TRIGGER) != 0 || enabled != 0;
\t\t\t\tif (i == 0 && foreign && identity == 0x30800u && status == 1 &&
\t\t\t\t    control == (TCS_TRIGGER | TCS_ACTIVE_MODE) && enabled == 3 &&
\t\t\t\t    rpmh_rd(rsc_va + base + layout.wait) == 0 &&
\t\t\t\t    !(rpmh_rd(rsc_va + RSC_IRQ_STATUS) & 1u) &&
\t\t\t\t    rpmh_rd(rsc_va + base + layout.command) == MSGID_WRITE_WAITED &&
\t\t\t\t    rpmh_rd(rsc_va + base + layout.command + 4) == 0x30010 &&
\t\t\t\t    rpmh_rd(rsc_va + base + layout.command + 8) == 5 &&
\t\t\t\t    rpmh_rd(rsc_va + base + layout.command + layout.stride) == MSGID_WRITE_WAITED &&
\t\t\t\t    rpmh_rd(rsc_va + base + layout.command + layout.stride + 4) == 0x30000 &&
\t\t\t\t    rpmh_rd(rsc_va + base + layout.command + layout.stride + 8) == 5) {
\t\t\t\t\tbool independent = true;
\t\t\t\t\tfor (unsigned k = 0; k < count; k++)
\t\t\t\t\t\tif ((addrs[k] >> 16) != 4) independent = false;
\t\t\t\t\tif (independent) {
\t\t\t\t\t\tstatic bool said;
\t\t\t\t\t\tif (!said) printf("dodge: isolated inherited MX/CX on TCS0\\n");
\t\t\t\t\t\tsaid = true;
\t\t\t\t\t\tcontinue;
\t\t\t\t\t}
\t\t\t\t}""")
    change(file, "\tif (slot == RSC_ACTIVE_SLOTS) {\n\t\tlck_mtx_unlock(&annibale_rpmh_lock);",
           """\tif (slot == RSC_ACTIVE_SLOTS) {
\t\tprintf("dodge: no independent TCS for %#x ctl %#x/%#x/%#x en %#x/%#x/%#x irq %#x\\n",
\t\t    addrs[0], rpmh_rd(rsc_va + RSC_TCS(0) + layout.control), rpmh_rd(rsc_va + RSC_TCS(1) + layout.control),
\t\t    rpmh_rd(rsc_va + RSC_TCS(2) + layout.control), rpmh_rd(rsc_va + RSC_TCS(0) + layout.enable),
\t\t    rpmh_rd(rsc_va + RSC_TCS(1) + layout.enable), rpmh_rd(rsc_va + RSC_TCS(2) + layout.enable),
\t\t    rpmh_rd(rsc_va + RSC_IRQ_STATUS));
\t\tlck_mtx_unlock(&annibale_rpmh_lock);""")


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
    for address in ("address, data, s->ldo || smps_hpm ? 3 : 2", "&address, &data, 1"):
        change(file, f"annibale_rpmh_tcs_send_fixed(2u, {address}, false)",
               f"annibale_rpmh_tcs_send_fixed(2u, {address}, true)")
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
    # Ganges has a second UART consumer. Wake it and update its line
    # speed before changing the HCI or host rate. UART writes drain TX.
    change(file, "\tuint32_t soc = chip.soc;", """\tstatic const uint8_t wake[] = {0xfd};
\tstatic const uint8_t peripheral[] = {0x31, 0, 0xf1, 0xff, 2, 2, QCA_BAUDRATE_3000000};
\tif (annibale_bt_uart_get_baud() != BT_BAUD || !annibale_bt_uart_write(wake, sizeof(wake))) return false;
\tms(10);
\tif (!annibale_bt_uart_write(peripheral, sizeof(peripheral))) return false;
\tms(100);
\t(void)annibale_bt_uart_poll();
\tdiscard_startup_rx();
\tbt_say("dodge: Ganges peripheral rate sent before HCI\\n");
\tuint32_t soc = chip.soc;""")
    change(file, "\tif (!switched || !rom_version(\"at download rate\") || soc != chip.soc || rom != chip.rom) {",
           """\tif (switched) {
\t\tms(100);
\t\t(void)annibale_bt_uart_poll();
\t\tdiscard_startup_rx();
\t}
\tif (!switched || !rom_version("at download rate") || chip.product != 0x21 || soc != chip.soc || rom != chip.rom) {""")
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


def peach_transport(fw: Path):
    # Unlike WCN7850, Peach takes only the remainder via BHIe. The
    # first 512 KiB has already been accepted through BHI at that point.
    change(fw, "entries = mhi_bhie_table(table, 4096 / sizeof(MhiBhieEntry), seg_pa, size, SEGMENT);",
           """if (size != 6840384 || segments != 14) return false;
\tentries = mhi_bhie_table(table, 4096 / sizeof(MhiBhieEntry), seg_pa + 1, size - SEGMENT, SEGMENT);
\tif (entries != segments - 1) return false;
\tprintf("dodge: Peach bootstrap %u, BHIe %u bytes in %u vectors\\n", SEGMENT, size - SEGMENT, entries);""")
    change(fw, "#define CHANNELS                128u", "#define CHANNELS                72u")
    change(fw, "#define EVENT_RINGS             2u",
           "#define EVENT_RINGS             4u\n#define HOST_RINGS              3u")
    change(fw, "#define IPCR_ELEMENTS           16u", "#define IPCR_ELEMENTS           64u")
    change(fw, "#define CMD_ELEMENTS            8u", "#define CMD_ELEMENTS            128u")
    # Match Sun's 64-byte context alignment and size-aligned ring wrap.
    # R24 reached AMSS, then failed on its first channel command.
    change(fw, "#define HOST_RINGS              3u", """#define HOST_RINGS              3u
#define PEACH_EV_OFF            4096u
#define PEACH_CMD_OFF           (PEACH_EV_OFF + 256u)
static bool peach_mission_event, peach_transport_error;""")
    change(fw, "uint32_t ev_off = CHANNELS * CTX, cmd_off = ev_off + EVENT_RINGS * CTX,",
           "uint32_t ev_off = PEACH_EV_OFF, cmd_off = PEACH_CMD_OFF,")
    change(fw, "\t\tev_base[i] = ev_pa[i] = pa + cur;",
           """\t\tcur = (cur + ev_len[i] - 1) & ~(ev_len[i] - 1);
\t\tev_base[i] = ev_pa[i] = pa + cur;""")
    change(fw, "\tcmd_base = cmd_pa = pa + cur;", """\tcur = (cur + CMD_ELEMENTS * ELEMENT - 1) & ~(CMD_ELEMENTS * ELEMENT - 1);
\tif (cur + CMD_ELEMENTS * ELEMENT > (32u << 10)) return false;
\tcmd_base = cmd_pa = pa + cur;""")
    change(fw, "ev_len[EVENT_RINGS] = { 32 * ELEMENT, 256 * ELEMENT };",
           "ev_len[EVENT_RINGS] = { 32 * ELEMENT, 256 * ELEMENT, 32 * ELEMENT, 0 };")
    change(fw, "static void\ncontexts(uint64_t pa)", """static bool
peach_caps(void)
{
\tuint32_t at = rd(bar + 0x24), seen[32], count = 0, bw = 0, notify = 0;
\twhile (at) {
\t\tif ((at & 3) || count == 32 || !((at >= 0x1c8 && at <= 0x2f8) ||
\t\t    (at >= 0x720 && at <= 0xff8))) return false;
\t\tfor (unsigned i = 0; i < count; i++) if (seen[i] == at) return false;
\t\tseen[count++] = at;
\t\tuint32_t cap = rd(bar + at);
\t\tif (cap == UINT32_MAX) return false;
\t\tif ((cap >> 24) == 3) { if (bw) return false; bw = at + 4; }
\t\tif ((cap >> 24) == 6) { if (notify) return false; notify = at + 4; }
\t\tat = (cap >> 12) & 0xfff;
\t}
\tprintf("dodge: Peach MHI caps %u BW %#x notify %#x\\n", count, bw, notify);
\tif (bw && rd(bar + bw)) return false;
\tif (notify) wr(bar + notify, 0x8000007c);
\treturn true;
}

static bool
contexts(uint64_t pa)""")
    change(fw, "\tfor (uint32_t i = 0; i < EVENT_RINGS; i++) {",
           """\t/* IPCR is disabled until mission mode. Event 3 is offloaded:
\t * leave its entire context zero and never ring its doorbell. */
\tif (rd(bar + 0x18) != 0x300 || rd(bar + 0x20) != 0x700) return false;
\tbzero(ctx_va, 32u << 10);
\tfor (unsigned i = 20; i <= 21; i++) {
\t\tW32(i * CTX, 2u << 8);
\t\tW32(i * CTX + 4, i - 19);
\t\tW32(i * CTX + 8, 1);
\t}
\tfor (uint32_t i = 0; i < HOST_RINGS; i++) {""")
    change(fw, "W32(at, i == 0 ? 0 : 1u << 16);", "W32(at, 0);")
    change(fw, "W32(at + 8, i + 1);", "W32(at + 8, i == 1 ? 2u : 1u);")
    text = fw.read_text(encoding="utf8")
    a = text.index("\twr(bar + 0x58, (uint32_t)pa);")
    b = text.index("\n}", a)
    text = text[:a] + """\t/* Stock CNSS aperture. Only the verified EFI pages behind the
\t * private SMMU route are accessible within these address limits. */
\twr(bar + 0x5c, 0); wr(bar + 0x58, (uint32_t)pa);
\twr(bar + 0x64, 0); wr(bar + 0x60, (uint32_t)(pa + ev_off));
\twr(bar + 0x6c, 0); wr(bar + 0x68, (uint32_t)(pa + cmd_off));
\twr(bar + 0x84, 0); wr(bar + 0x80, 0x18000000);
\twr(bar + 0x8c, 0); wr(bar + 0x88, 0xb0000000);
\twr(bar + 0x9c, 0); wr(bar + 0x98, 0x18000000);
\twr(bar + 0xa4, 0); wr(bar + 0xa0, 0xb0000000);
\twr(bar + 0x10, (rd(bar + 0x10) & 0xffffu) | EVENT_RINGS << 16);
\tif (!peach_caps()) return false;
\tmhi_pcie_wake();
\terdb = rd(bar + 0x20);
\tif (erdb != 0x700) return false;
\tfor (uint32_t i = 0; i < HOST_RINGS; i++) {
\t\twr(bar + erdb + 8 * i + 4, 0);
\t\twr(bar + erdb + 8 * i, (uint32_t)(ev_base[i] + ev_len[i] - ELEMENT));
\t}
\treturn true;""" + text[b:]
    if text.count("r < EVENT_RINGS; r++") != 2:
        raise ValueError("unexpected MHI event processing")
    text = text.replace("r < EVENT_RINGS; r++", "r < HOST_RINGS; r++")
    text = text.replace("ctx_va + CHANNELS * CTX + EVENT_RINGS * CTX", "ctx_va + PEACH_CMD_OFF")
    text = text.replace("ctx_va + CHANNELS * CTX + r * CTX", "ctx_va + PEACH_EV_OFF + r * CTX")
    if "ctx_va + CHANNELS * CTX" in text:
        raise ValueError("unadjusted MHI context offset")
    fw.write_text(text, encoding="utf8")
    change(fw, "\t\tif (rp == acked[r] || rp < base || rp >= base + len) {",
           """\t\tif (base != ev_pa[r] || len != ev_len[r] || rp < base || rp >= base + len ||
\t\t    ((rp - base) & (ELEMENT - 1))) { peach_transport_error = true; break; }
\t\tif (!acked[r]) acked[r] = base;
\t\tif (rp == acked[r]) {""")
    change(fw, "\t\tacked[r] = rp;", """\t\t__builtin_arm_dsb(0xf);
\t\tfor (uint64_t pos = acked[r]; pos != rp; ) {
\t\t\tuint32_t word0, word1;
\t\t\tuint8_t *ev = ctx_va + (pos - ctx_pa);
\t\t\tmemcpy(&word0, ev + 8, 4);
\t\t\tmemcpy(&word1, ev + 12, 4);
\t\t\tuint32_t type = (word1 >> 16) & 255, code = word0 >> 24;
\t\t\tprintf("dodge: Peach event %u type %#x code %#x\\n", r, type, code);
\t\t\tif (type == 0x40 && code == MhiEeAmss) peach_mission_event = true;
\t\t\tif ((type == 0x20 && code == 255) || (type == 0x40 && code == MhiEeRddm)) peach_transport_error = true;
\t\t\tif (type == 0x50) wr(bar + 0x6f0, 0xf00u | ((word0 >> 8) & 255));
\t\t\tpos += ELEMENT;
\t\t\tif (pos == base + len) pos = base;
\t\t}
\t\tacked[r] = rp;""")
    change(fw, """\t\twr(bar + erdb + 8 * r, (uint32_t)wp);
\t\twr(bar + erdb + 8 * r + 4, (uint32_t)(wp >> 32));""", """\t\twr(bar + erdb + 8 * r + 4, (uint32_t)(wp >> 32));
\t\twr(bar + erdb + 8 * r, (uint32_t)wp);""")
    change(fw, "\t\tif (phase != MhiNeedContexts && phase != MhiDone && phase != MhiFailed) {",
           "\t\tif (ev_pa[0] && phase != MhiNeedContexts && phase != MhiFailed) {")
    change(fw, "\tif (phase == MhiDone) {\n\t\trddm_prepare(boot.bhie);",
           """\tif (phase == MhiDone) {
\t\tfor (unsigned waited = 0; waited < 1000 && !peach_transport_error; waited++) {
\t\t\t(void)events_ack();
\t\t\tif (peach_mission_event && mhi_boot_state(&boot) == 2) break;
\t\t\tms(1);
\t\t}
\t\tprintf("dodge: Peach mission event %u EE %u state %u error %#x\\n", (unsigned)peach_mission_event,
\t\t    mhi_boot_ee(&boot), mhi_boot_state(&boot), rd(bar + boot.bhi + 0x30));
\t\tif (peach_transport_error || mhi_boot_state(&boot) != 2 || mhi_boot_ee(&boot) != MhiEeAmss) return false;
\t\trddm_prepare(boot.bhie);""")
    change(fw, "\tif (type == EV_CMD_COMPLETION) {",
           """\tif (type == 0x50) {
\t\twr(bar + 0x6f0, 0xf00u | ((d0 >> 8) & 255));
\t\treturn;
\t}
\tif (type == EV_STATE_CHANGE && code == MHI_SYS_ERR) peach_transport_error = true;
\tif (type == EV_CMD_COMPLETION) {""")
    change(fw, """\t\tevents(0);
\t\tms(5);""", """\t\tevents(0);
\t\tevents(2);
\t\tif (peach_transport_error) return false;
\t\tif (uptime_ms() - start < 20) delay_for_interval(200, NSEC_PER_USEC);
\t\telse ms(1);""")
    change(fw, """\t\tms(5);
\t}
\tprintf("pcie: step 7: the end""", """\t\tif (phase == MhiDone || phase == MhiFailed) break;
\t\tif (uptime_ms() - start < 1200) delay_for_interval(200, NSEC_PER_USEC);
\t\telse ms(5);
\t}
\tprintf("pcie: step 7: the end""")
    # Give the controller its independent receive area before BHI, as
    # on the stock host. Keep it within the EFI pool until a cold reset.
    change(fw, """\tuint32_t on = 0;

\tif (!PE_parse_boot_argn("pcie_rddm", &on, sizeof(on)) || on == 0) {
\t\treturn;
\t}""", """\tif (bhie != 0x224 || rddm.va) return;
\tfor (unsigned off = BHIE_RXVECADDR_LOW; off < BHIE_RXVECSTATUS; off += 4)
\t\twr(bar + bhie + off, 0);""")
    change(fw, "\trddm_arm(0x2dd3);", "\trddm_arm(1);")
    change(fw, "\t\trddm_prepare(boot.bhie);", "\t\t/* Already armed in the primary boot loader. */")
    text = fw.read_text(encoding="utf8")
    a = text.index("/* at SYS_ERR, from step 8's thread:")
    b = text.index("bool\nmhi_pcie_firmware(", a)
    text = text[:a] + r'''/* A radio failure can precede the first IPCR completion. Record
 * controller status only. The receive area remains private to the device. */
static void
rddm_collect(void)
{
	if (!rddm.va) return;
	uint32_t status = 0;
	for (unsigned i = 0; i < 500; i++) {
		status = rd(bar + rddm.bhie + BHIE_RXVECSTATUS);
		if ((status >> 30) >= 2) break;
		ms(2);
	}
	printf("dodge: Peach RDDM status %#x seq %u, BHI error %#x\n",
	    status, rddm.seq, rd(bar + 0x130));
}

static bool peach_ipcr_buffers(void);

''' + text[b:]
    a = text.index("\tfor (unsigned i = 0; i < IPCR_ELEMENTS; i++) {", text.index("bool\nmhi_pcie_ipcr(void)"))
    b = text.index("\tif (!channel(&ul", a)
    reserve = text[a:b]
    text = text[:a] + text[b:]
    p = text.index("bool\nmhi_pcie_ipcr(void)")
    text = text[:p] + "static bool\npeach_ipcr_buffers(void)\n{\n" + reserve + "\treturn true;\n}\n\n" + text[p:]
    fw.write_text(text, encoding="utf8")
    change(fw, "\tmhi_pcie_pause(\"step 7: the boot loader through BHI\");",
           """\tif (!peach_ipcr_buffers()) return false;
\trddm_prepare(boot.bhie);
\tif (!rddm.va || rddm.entries != 15) return false;
\twr(bar + boot.bhi + 0x2c, 0);
\tmhi_pcie_pause("step 7: the boot loader through BHI");""")
    change(fw, "\tdoorbell(MHI_CRDB, cmd.wp);",
           """\tprintf("dodge: Peach channel %u first command EE %#x state %#x error %#x\\n",
\t    number, rd(bar + 0x128), rd(bar + 0x48), rd(bar + 0x130));
\tif (rd(bar + 0x128) != MhiEeAmss || (rd(bar + 0x48) & 0xff04) != 0x200) {
\t\trddm_collect();
\t\treturn false;
\t}
\tdoorbell(MHI_CRDB, cmd.wp);""")
    change(fw, "\tcontexts(ctx_pa);\n\tif (!peach_ipcr_buffers())", "\tif (!peach_ipcr_buffers())")
    change(fw, "\t\t\tcontexts(ctx_pa);", "\t\t\tif (!contexts(ctx_pa)) return false;")
    change(fw, "unsigned moved = events(0) + events(1);", "unsigned moved = events(0) + events(1) + events(2);")
    change(fw, "\t\tev_local[r] = device;", """\t\tif (device < ev_pa[r] || device >= ev_pa[r] + ev_len[r] ||
\t\t    ((device - ev_pa[r]) & (ELEMENT - 1))) return false;
\t\tev_local[r] = device;""")


def patch_radio(kdir: Path, repo: Path):
    patch_station(kdir, repo, change)
    dev = kdir / "xnu/files/bsd/dev"
    mhi = dev / "mhi"
    ann = dev / "annibale"
    preserve_boot_votes(ann / "annibale_rpmh.c")
    change(ann / "annibale_qmi.c", "\tmessage = (uint16_t)(header[3] | header[4] << 8);\n\tif (type == QMI_RESPONSE) {",
           """\tmessage = (uint16_t)(header[3] | header[4] << 8);
\tif (type == QMI_INDICATION && node == 7 && port == 1) {
\t\tstatic unsigned notices;
\t\tif (notices < 16) {
\t\t\tnotices++;
\t\t\tos_log("dodge: Peach WLFW indication %#x length %zu\\n", (unsigned)message, length);
\t\t}
\t}
\tif (type == QMI_RESPONSE) {""")
    change(ann / "annibale_apps_smmu_private.h", "#define ANNIBALE_APPS_SMMU_MAX_SMRS 128u",
           "#define ANNIBALE_APPS_SMMU_MAX_SMRS 256u")
    power(mhi / "mhi_pcie_power.c")
    bluetooth(ann / "annibale_bt_hci.c")
    pci = mhi / "mhi_pcie.c"
    fw = mhi / "mhi_pcie_fw.c"
    shutil.copy2(repo / "kernel/files/bsd/dev/dodge/dodge_radio_dma.inc", mhi)
    change(pci, "void mhi_pcie_msi_init(uint64_t msi_phys);",
           "void mhi_pcie_msi_init(uint64_t msi_phys);\nextern void annibale_bt_ios_ended(void);")
    bt = kdir / "xnu/files/iokit/Kernel/AnnibaleBT.cpp"
    change(bt, 'if (bt_publish(bt, platform, "bluetooth") == NULL)',
           'if (bt_publish(bt, platform, "marconi-bt") == NULL)')
    change(bt, "published IOKit service 'bluetooth'", "published IOKit service 'marconi-bt'")
    platform = bt.with_name("GenericARMPE.cpp")
    change(platform, "static void\npublishWifiAddress(void)",
           'extern "C" bool annibale_wifi_radio_address(uint8_t *);\nstatic void\npublishWifiAddress(void)')
    change(platform, "\tstatic const uint8_t address[6] = { 0x02, 0x72, 0x77, 0x00, 0x00, 0x01 };",
           "\tuint8_t address[6] = { 0x02, 0x72, 0x77, 0x00, 0x00, 0x01 };")
    change(platform, '\tif (chosen != NULL && chosen->getProperty("mac-address-wifi0") == NULL) {',
           """\tif (chosen && annibale_wifi_radio_address(address)) {
\t\tuint8_t bt[6];
\t\tmemcpy(bt, address, sizeof(bt));
\t\tbt[5] ^= 1;
\t\tchosen->setProperty("mac-address-bluetooth0", bt, sizeof(bt));
\t\tchosen->setProperty("mac-address-wifi0", address, sizeof(address));
\t\tIOLog("dodge: published Peach and Ganges addresses in /chosen\\n");
\t}
\tif (chosen != NULL && chosen->getProperty("mac-address-wifi0") == NULL) {""")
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
\t} else if (!strcmp(last, "qdss_trace_config_v2.cfg")) {
\t\tfile = "qdss_trace_config_v2.cfg";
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
    change(pci, "\tmhi_pcie_wake();\n\treturn 0;",
           """\tmhi_pcie_wake();
\t/* Never run both firmware loaders against the combo chip at once.
\t * The survey's out path also starts Ganges if WLAN failed. */
\tannibale_bt_start();
\t/* The firmware and IPCR are live. Publish the radio's down link
\t * before wifid's first interface lookup. Only the station can raise it. */
\tannibale_lx_net_early();
\treturn 0;""")
    change(pci, '\tPE_parse_boot_argn("pcie_pause",', '''\tuint32_t requested = 0;
\tif (!platform_is_dodge() || !PE_parse_boot_argn("dodge_radio", &requested, sizeof(requested)) ||
\t    requested != 1 || steps != 10) return;
\tPE_parse_boot_argn("pcie_pause",''')
    change(fw, "/* the loader's memory, mapped once */",
           "static uint64_t dodge_radio_physical;\n\n/* the loader's memory, mapped once */")
    change(fw, "\t    mb < 32 || low == 0 || low + (mb << 20) > 0x100000000ULL) {",
           "\t    mb != 128 || low < 0xb90c0000ull || low > 0xcc0af000ull || (low & 4095u)) {")
    change(fw, """\tdma.pa = low;
\tdma.size = mb << 20;""", """\t/* R15: EFI owns a 4K-aligned extent at 0xcc0af000. Exclude
\t * both partial 16K CPU pages; the card uses its DT IOVA, not PA. */
\tdodge_radio_physical = (low + 16383) & ~16383ull;
\tdma.size = ((low + (mb << 20)) & ~16383ull) - dodge_radio_physical;
\tdma.pa = 0x18000000ull;
\tprintf("dodge: Peach physical %#llx IOVA %#llx length %#llx\\n",
\t    dodge_radio_physical, dma.pa, dma.size);""")
    change(fw, "io_map((vm_map_offset_t)dma.pa, (vm_size_t)dma.size, VM_WIMG_DEFAULT,",
           "io_map((vm_map_offset_t)dodge_radio_physical, (vm_size_t)dma.size, VM_WIMG_WCOMB,")
    change(fw, "\tif (image == NULL || disk_size == 0 || disk_size > MAX_SEGMENTS * SEGMENT) {",
           "\tif (which != 2 || image == NULL || disk_size != 6840384 || memcmp(image, \"\\177ELF\", 4)) {")
    change(fw, "#define WINDOW_REG                0x310c", "#define WINDOW_REG                0x3278")
    change(fw, """\twr(parf + PARF_BDF_TO_SID_CFG, before & ~1u);
\twr(parf + PARF_BDF_TO_SID_TABLE + 4 * CARD_SID_SLOT, 0x100u << 16 | 1u << 8);""",
           """\twr(parf + PARF_BDF_TO_SID_TABLE + 4 * CARD_SID_SLOT, 0x01000100u);
\tfor (uint32_t i = 0; i < 256; i++) {
\t\tif (rd(parf + PARF_BDF_TO_SID_TABLE + 4 * i) != (i == CARD_SID_SLOT ? 0x01000100u : 0u)) return;
\t}
\twr(parf + PARF_BDF_TO_SID_CFG, before & ~1u);""")
    change(fw, "\tsoc_version = card_rd(TCSR_SOC_HW_VERSION);",
           """\t/* HMT's version window is not available on a cold Peach.
\t * Bind the live MHI identity to the already sized v2 BARs. */
\tif (rd(conf) != 0x110e17cbu || rd(bar) != 0x100 ||
\t    rd(bar + 0x28) != 0x100 || rd(bar + 0x2c) != 0x224) return false;
\tsoc_version = rd(bar);""")
    change(fw, 'printf("pcie: step 7: SoC version %#llx (major %llu minor %llu): %s, %llu bytes from md%d\\n", soc_version,\n\t    (soc_version >> 8) & 0xf, (soc_version >> 4) & 0xf, names[which], disk_size, disk);',
           'printf("dodge: Peach MHI length %#llx firmware %s, %llu bytes from md%d\\n", soc_version, names[which], disk_size, disk);')
    change(fw, "\tsid_table(card->parf);", "\tif ((rd(card->dm_core + 4) & 7) != 2 || (rd(conf + 4) & 7) != 2) return false;")
    change(fw, "\t\tstreams_ready = smmu_pass(0x1400) && smmu_pass(0x1401);",
           "\t\tstreams_ready = dodge_radio_map(card->parf);")
    change(fw, "\tcard_power_up();\n\tcard_link_setup(sink_pa);", """\t/* The cold Peach endpoint starts in PBL. No Kiwi-specific
\t * reset or warm entry writes on a different chip. */
\tif (rd(bar + 0x28) != 0x100 || rd(bar + 0x128) || rd(bar + 0x130)) {
\t\tprintf("dodge: Peach not in cold PBL, BHI %#x EE %#x status %#x\\n",
\t\t    rd(bar + 0x28), rd(bar + 0x128), rd(bar + 0x130));
\t\treturn false;
\t}
\tcard_link_setup(sink_pa);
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
    change(fw, "static void\ncard_power_up(void)", "static void __attribute__((unused))\ncard_power_up(void)")
    peach_transport(fw)


def patch_wifi(kdir: Path):
    patch_peach(kdir, change)
    bus = kdir / "wifi/lx/ath12k/lx_pci.c"
    change(bus, "#define WCN7850_WINDOW_REG\t0x310c", "#define WCN7850_WINDOW_REG\t0x3278")
    change(bus, "iowrite32(WINDOW_ENABLE_BIT | window, bus.mem + WCN7850_WINDOW_REG);",
           """u32 previous = ioread32(bus.mem + WCN7850_WINDOW_REG);
\t\tiowrite32((previous & ~0x3fu) | WINDOW_ENABLE_BIT | window, bus.mem + WCN7850_WINDOW_REG);""")
    text = bus.read_text(encoding="utf-8")
    start = text.index("\tversion = bus_read32(ab, TCSR_SOC_HW_VERSION);")
    end = text.index("\tunsigned msi_probe =", start)
    bus.write_text(text[:start] + """\tversion = bus_read32(ab, 0x28);
\tif (physical != 0x40400000 || size != 0x200000 || version != 0x100 ||
\t    bus_read32(ab, 0x2c) != 0x224 || bus_read32(ab, 0x128) != 0) return (ENODEV);
\tlx_tell("dodge: Peach v2 cold MHI, QCC2072 window 0x3278\\n");
\tab->hw_rev = ATH12K_HW_QCC2072_HW10;
""" + text[end:], encoding="utf-8")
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
\tpeach.rfkill_pin = 0;
\tpeach.rfkill_cfg = 0;
\tpeach.rfkill_on_level = 0;
\tpeach.otp_board_id_register = 0;
\tpeach.fw.download_aux_ucode = true;
\tpeach.qmi_service_ins_id = 1;
\tpeach.supports_shadow_regs = false;
\tpeach.supports_aspm = false;
\tpeach.supports_suspend = false;
\tpeach.qmi_cnss_feature_bitmap = BIT(CNSS_AUX_UC_SUPPORT_V01);
\tab->hw_params = &peach;
\tif ((ret = ath12k_core_pre_init(ab)) != 0 ||""")
    # Stock Peach vote after unified-ready (hakios.mhi_wake.h at
    # a13be6f). Serialize each access with the polling driver, never
    # hold the window spin lock across a sleep.
    change(bus, "int\nlx_start(void)\n{", """static bool
peach_awake(struct ath12k_base *ab)
{
\tif (bus_read32(ab, 0x128) != 2 || (bus_read32(ab, 0x48) & 0xff04) != 0x200) return false;
\tbus_write32(ab, 0x3004, 1);
\tu32 state = ~0u;
\tfor (unsigned attempt = 0; attempt <= 10; attempt++) {
\t\tstate = ~0u;
\t\tspin_lock_bh(&bus.window_lock);
\t\tu32 saved = ioread32(bus.mem + WCN7850_WINDOW_REG);
\t\tif (saved != ~0u) {
\t\t\tu32 target = (saved & ~0x3fu) | WINDOW_ENABLE_BIT | 0x3cu;
\t\t\tiowrite32(target, bus.mem + WCN7850_WINDOW_REG);
\t\t\tif (ioread32(bus.mem + WCN7850_WINDOW_REG) == target)
\t\t\t\tstate = ioread32(bus.mem + 0x84040);
\t\t\tiowrite32(saved, bus.mem + WCN7850_WINDOW_REG);
\t\t\tif (ioread32(bus.mem + WCN7850_WINDOW_REG) != saved) state = ~0u;
\t\t\tbus.window = ~0u;
\t\t}
\t\tspin_unlock_bh(&bus.window_lock);
\t\tif (state == 2) {
\t\t\tlx_tell("dodge: Peach UMAC awake in %u ms\\n", attempt * 5u);
\t\t\treturn true;
\t\t}
\t\tif (state == ~0u || attempt == 10) break;
\t\tlx_pause_ms(5);
\t}
\tbus_write32(ab, 0x3004, 0);
\tlx_tell("dodge: Peach UMAC vote released, state %#x\\n", state);
\treturn false;
}

int
lx_start(void)
{""")
    change(bus, "\tlx_pause_ms(1000);\t\t\t/* (for what the firmware says unasked once it is ready) */",
           """\t(void)peach_awake(ab);
\tlx_pause_ms(1000);
\tif (bus_read32(ab, 0x128) != 2) return EIO;""")


def patch_qmi(kdir: Path):
    qmi = kdir / "xnu-deps/build/ath12k/src/ath12k/qmi.c"
    # Linux does not populate the optional range, so its original table
    # omits the member description. Enabling TLV 1f without it made the
    # XNU encoder return EINVAL before a single byte reached WLFW (R26).
    anchor = "static const struct qmi_elem_info qmi_wlanfw_host_cap_req_msg_v01_ei[] = {"
    change(qmi, anchor, """static const struct qmi_elem_info dodge_host_range_ei[] = {
\t{ .data_type = QMI_UNSIGNED_8_BYTE, .elem_len = 1, .elem_size = sizeof(u64),
\t  .array_type = NO_ARRAY, .offset = offsetof(struct qmi_wlanfw_host_ddr_range, start) },
\t{ .data_type = QMI_UNSIGNED_8_BYTE, .elem_len = 1, .elem_size = sizeof(u64),
\t  .array_type = NO_ARRAY, .offset = offsetof(struct qmi_wlanfw_host_ddr_range, size) },
\t{ .data_type = QMI_EOTI, .array_type = NO_ARRAY, .tlv_type = QMI_COMMON_TLV_TYPE },
};

""" + anchor)
    change(qmi, "ddr_range),\n\t},", "ddr_range),\n\t\t.ei_array = dodge_host_range_ei,\n\t},")
    change(qmi, "\tret = ath12k_host_cap_parse_mlo(ab, &req);\n\tif (ret < 0)\n\t\tgoto out;",
           """\tret = ath12k_host_cap_parse_mlo(ab, &req);
\tif (ret < 0)
\t\tgoto out;
\t/* Sun CNSS host capability. The aperture includes IPA's 64 KiB;
\t * access remains limited to the pages owned by the card's CB. */
\treq.mem_cfg_mode_valid = 0;
\treq.ddr_range_valid = 1;
\treq.ddr_range[0].start = 0x18000000;
\treq.ddr_range[0].size = 0x98010000;
\treq.host_build_type_valid = 1;
\treq.host_build_type = QMI_WLANFW_HOST_BUILD_TYPE_SECONDARY_V01;
\treq.mlo_capable_valid = req.mlo_capable = 1;
\treq.mlo_chip_id_valid = req.mlo_group_id_valid = 1;
\treq.mlo_chip_id = req.mlo_group_id = 0;
\treq.max_mlo_peer_valid = 1;
\treq.max_mlo_peer = 32;
\treq.mlo_num_chips_valid = req.mlo_num_chips = 1;
\treq.mlo_chip_info_valid = 1;
\tmemset(req.mlo_chip_info, 0, sizeof(req.mlo_chip_info));
\treq.mlo_chip_info[0].num_local_links = 2;
\treq.mlo_chip_info[0].hw_link_id[1] = 1;
\treq.mlo_chip_info[0].valid_mlo_link_id[0] = req.mlo_chip_info[0].valid_mlo_link_id[1] = 1;""")
    hook = "static noinline_for_stack\nint ath12k_qmi_event_load_bdf("
    source = Path(__file__).resolve().parents[1] / "kernel/files/bsd/dev/dodge/dodge_peach_qmi.inc"
    change(qmi, hook, source.read_text(encoding="utf-8") + "\n" + hook)
    anchor = "\tret = ath12k_qmi_load_bdf_qmi(ab, ATH12K_QMI_BDF_TYPE_REGDB);"
    change(qmi, anchor, "\tret = dodge_peach_tme(ab);\n\tif (ret) return ret;\n" + anchor)
    load_aux = "\t\tret = ath12k_qmi_wlanfw_aux_uc_info_send(ab);"
    change(qmi, load_aux, load_aux + """
\t\tif (ret >= 0)
\t\t\treturn dodge_peach_config(ab);""")
    change(qmi, "\t\t\tret = ath12k_core_qmi_firmware_ready(ab);",
           """\t\t\tath12k_info(ab, "dodge: Peach WLFW initialized\\n");
\t\t\tret = ath12k_core_qmi_firmware_ready(ab);
\t\t\tath12k_info(ab, "dodge: Peach station initialization result %d\\n", ret);""")


if __name__ == "__main__":
    kernel = Path(sys.argv[1])
    patch_wifi(kernel)
    patch_dwell(kernel, change)
    patch_qmi(kernel)
