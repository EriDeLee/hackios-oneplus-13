"""Import just the pinned PJZ110 PMIC GLINK transport, with the K90 XNU ABI."""
from pathlib import Path
import hashlib

from patch_dodge_radio import change


POWER_INPUTS = {
    "hakios.battery_adsp.c": "4b85a4b63463f077680ae1c903dd5a82bea813c40aa9db2b930529a6c796bdd6",
    "hakios.battery_dsp.c": "b828de236a32d3df263fcaf9ee256b28d416fb2ad7e1c3a45d7b754619efd332",
    "hakios.battery_dsp.h": "dd9fc42b281e040aa19e63c199120342bd8cea7041e3cd8693c7bc9d239f4376",
    "hakios.battery_wire.h": "464e44befbc978bb0887a24ae8ccc0eb39fb2e324848ff8744e068f3f9332da1",
}


def patch_power(kdir: Path, source: Path) -> None:
    """Use the .402 ADSP carveouts on a cold boot. Only request battery readings."""
    xfiles = kdir / "xnu/files"
    dst = xfiles / "bsd/dev/dodge"
    for name, digest in POWER_INPUTS.items():
        raw = (source / name).read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError(f"unexpected a13be6f battery transport: {name}")
        text = raw.decode().replace("hakios.battery_", "dodge_battery_")
        (dst / name.replace("hakios.", "dodge_")).write_text(text, encoding="utf8", newline="\n")

    files = kdir / "xnu26/patches/04-bsd%conf%files.patch"
    change(files, "@@ -108,6 +108,74 @@ bsd/dev/munge.c", "@@ -108,6 +108,76 @@ bsd/dev/munge.c")
    change(files, "+bsd/dev/dodge/dodge_synaptics.c\tstandard\n",
           "+bsd/dev/dodge/dodge_synaptics.c\tstandard\n"
           "+bsd/dev/dodge/dodge_battery_dsp.c\tstandard\n+bsd/dev/dodge/dodge_battery_adsp.c\tstandard\n")
    driver = dst / "dodge_battery_adsp.c"
    change(driver, "#include <sys/hakios.input.h>", "#include <sys/annibale_input.h>")
    change(driver, "struct hakios_battery_state b", "struct annibale_battery_state b")
    change(driver, "hakios_battery_report(&b);", "annibale_battery_report(&b);")
    valid = "good = good && op13_bc_sample_valid(capacity, present, status, volt, (int32_t)curr, (int32_t)temp, usb);"
    change(driver, valid, valid + """
\t\textern void dodge_haptic_supply(bool ready);
\t\textern void dodge_camera_supply(bool ready);
\t\tbool supply_ready = good && usb && capacity >= 4200 && volt >= 3400000 &&
\t\t    (int32_t)temp > 0 && (int32_t)temp < 4000;
\t\tdodge_haptic_supply(supply_ready);
\t\tdodge_camera_supply(supply_ready);""")
    change(driver, " if (offset + size > SMEM_SIZE) {",
           " if (!smem || offset > SMEM_SIZE || size > SMEM_SIZE - offset) {")
    change(driver, " need(&aoss);\n need(&ipcc);",
           " need(&aoss);\n need(&ipcc);\n if (!aoss.base || !ipcc.base) return false;")
    change(driver, " need(&smem_lock);", """ need(&smem_lock);
 if (!smem_lock.base) { lck_mtx_unlock(&batt_dsp_smem_alloc_lock); return false; }""")
    change(driver, "box + size > aoss.size", "size > aoss.size || box > aoss.size - size")
    change(driver, " if (ipcc.base) {\n  wr(ipcc.base + IPCC_DISABLE,",
           " if (image_on && ipcc.base) {\n  wr(ipcc.base + IPCC_DISABLE,")
    change(driver, " while (!stopping && !glink.broken && glink.channel[CHANNEL_PMIC].open) sleep_ms(50);",
           " while (!stopping && !link_failed && !glink.broken && glink.channel[CHANNEL_PMIC].open) sleep_ms(50);")
    change(driver, "round = 0; battmgr.wanted && glink.up &&",
           "round = 0; battmgr.wanted && !link_failed && glink.up &&")
    # R159/R163: 100 interrupted returns could exhaust the outer retry
    # loop before the main DSP start call finished. .402 qcom_scm-smc.c
    # continues that call with A6 intact, separate from busy retries.
    # Bound continuations independently; do not start PAS a second time.
    change(driver, ' for (int i = 0; i < 100; i++) {\n  register uint64_t x0',
           ''' bool main_start = function == (SCM_64 | SCM_SIP | SCM_PAS_AUTH_AND_RESET) && first == 1;
 unsigned interrupted = 0;
 uint64_t start_us = now_us();
 for (int i = 0; i < 100; i++) {
  register uint64_t x0''')
    change(driver, '  if (x0 == SCM_INTERRUPTED) { resume = true; continue; }',
           r'''  if (x0 == SCM_INTERRUPTED) {
   if (main_start) {
    if (++interrupted >= 2048 || now_us() - start_us >= 2000000) break;
    --i; /* continuation of the same SMC, not an EBUSY retry */
   }
   resume = true;
   continue;
  }''')
    change(driver, '   *answer = x1;\n   return (int32_t)x0;',
           r'''   if (main_start) printf("dodge: PMIC start v2 %u %llu %d\n", interrupted,
       (unsigned long long)(now_us() - start_us), (int32_t)x0);
   *answer = x1;
   return (int32_t)x0;''')
    change(driver, ' printf("adsp: %u: TrustZone keeps saying the call was interrupted',
           r''' if (main_start) printf("dodge: PMIC incomplete v2 %u %llu\n", interrupted,
     (unsigned long long)(now_us() - start_us));
 printf("adsp: %u: TrustZone keeps saying the call was interrupted''')
    # In Phase 1 only the immutable, verified md0 directory is a source.
    # Never take a same-named file in a writable filesystem or another partition.
    text = driver.read_text(encoding="utf8")
    start = text.index("static const uint8_t *\nroot_file(")
    end = text.index("#define SCM_64", start)
    text = text[:start] + """extern const uint8_t *annibale_image_file(const char *, const char *, uint64_t *, int *);
static const bool from_root = false;
static const uint8_t *
image_file(const char *name, uint64_t *size)
{
 int disk = -1;
 const uint8_t *file = annibale_image_file("fw", name, size, &disk);
 return disk == 0 ? file : NULL;
}
static void file_free(const uint8_t *data __unused, uint64_t size __unused, bool owned __unused) {}
""" + text[end:]
    # The R19 Wi-Fi AOP handoff must be complete first. An inherited DSP
    # is not ours to shut down; leave its channel and shared memory intact.
    start = text.index(" step = 3;\n if (!step_mailbox())")
    end = text.index(" if (!step_our_item())", start)
    text = text[:start] + r''' struct smp2p old;
 if (dsp_words(&old)) {
  printf("dodge: inherited DSP state, leaving PMIC link alone\n");
  goto out;
 }
 step = 3;
 if (!step_mailbox()) { goto fail; }
 step = 4;
''' + text[end:]
    # The loader can retain the kernel's memory after return and retrieve
    # the final log. Cold reset is performed by the host after that read.
    start = text.index("void\nbatt_dsp_adsp_stop(void)")
    text = text[:start] + r'''bool dodge_dsp_retained(void);
bool
dodge_dsp_retained(void)
{
 return op13_probe_retained;
}

extern bool AnnibaleBatteryStart(void);
extern bool AnnibaleSMCStart(void);
#include "../adreno8/dodge_perf.h"
void
batt_dsp_adsp_init(void)
{
 uint32_t requested = 0, cpu = 0, count = 0;
 thread_t th;
 if (!platform_is_dodge() || !PE_parse_boot_argn("batt_dsp", &requested, sizeof(requested)) ||
     requested != 4 || mode != 0 || option("battery") || option("ufs") || option("adsp") ||
     !PE_parse_boot_argn("bootcpu", &cpu, sizeof(cpu)) || cpu != 5 ||
     !PE_parse_boot_argn("cpus", &count, sizeof(count)) ||
     (count != 4 && !(count == 7 && dodge_perf_trial() == DODGE_SEVEN)) ||
     option("adreno8") != 23 || option("adreno8_keep") != 1 || option("adreno8_return") ||
     option("metal") != 1 || option("batt_dsp_wait") < 10 || option("batt_dsp_wait") > 60) return;
 uint64_t n = 0;
 if (!image_file("adsp.mdt", &n) || n != 8204 || !image_file("adsp_dtb.mdt", &n) || n != 4044) {
  printf("dodge: missing .402 ADSP metadata on md0\n");
  return;
 }
 if (!AnnibaleSMCStart() || !AnnibaleBatteryStart()) return;
 mode = 4;
 new_from = ~0u;
 op13_probe_retained = boot_runs = true;
 if (kernel_thread_start(adsp_thread, NULL, &th) != KERN_SUCCESS) {
  op13_probe_retained = boot_runs = false;
  mode = 0;
  return;
 }
 thread_deallocate(th);
 printf("dodge: .402 ADSP PMIC reader started\n");
 if (count == 7) printf("dodge: seven-core PMIC reader v1\n");
}
'''
    driver.write_text(text, encoding="utf8", newline="\n")
    change(xfiles / "bsd/dev/annibale/annibale_audio.c", "\t\tmhi_pcie_init();\n\t\treturn;",
           """\t\tmhi_pcie_init();
\t\textern void batt_dsp_adsp_init(void);
\t\tbatt_dsp_adsp_init();
\t\treturn;""")
    loader = xfiles / "osfmk/arm64/loader_return.c"
    change(loader, "extern void annibale_wifi_quiesce(void);",
           "extern void annibale_wifi_quiesce(void);\nextern bool dodge_dsp_retained(void);")
    change(loader, "!display_quiesced ? 12 : !ufs_quiesced ? 13 : 0;",
           "!display_quiesced ? 12 : !ufs_quiesced ? 13 : dodge_dsp_retained() ? 14 : 0;")
