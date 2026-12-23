# iOS 26.6.2 on OnePlus 13

`dodge` is the OnePlus 13 (`PJZ110`, Qualcomm SM8750). This port runs
iOS 26.6.2 (`23G90`) from RAM at 1440×3168 with a 4× interface.

On PJZ110 we have tested the display, Adreno 830, Synaptics S3910 touch,
buttons and live battery readings. Settings lists nearby Wi-Fi networks
and Bluetooth devices. Four independent 1984×1488 RAW10 captures passed
buffer and shutdown checks. The images were dark. App switcher haptics
worked intermittently. Continuous capture, camera preview, Internet
access and Bluetooth headphone playback still need device verification.

In a [timing-only comparison on PJZ110](docs/a830-performance-plan.zh-CN.md#r190-至-r219-真机复测),
verified compositor functions cut the first Control Center release gap
from 414.83 to 8.34 ms. Indexed #142 helpers now enable replay by default
on the timed native profile. First response and sustained delivery still
miss the target: R219 averaged 116.27 FPS on a 40-second drag, with a
51.48 FPS 1% low and 110 presentations in the worst rolling second.

[Replaying the captured interactions](docs/a830-performance-plan.zh-CN.md#r219r233-交互复算)
separates going to the second Home page (R229: 97.01 FPS) from entering
App Library (39.86 FPS). R231 was the owner's preferred hands-on build.
It has no scored run. The profiling captures R232 and R233 do not establish
a performance ranking between graphics builds #148 and #142.

## Build names and outputs

In [Actions](.github/workflows/build.yml), choose `native-ramboot` to build
the USB RAM loader, XNU and graphics for use with verified screen firmware.
`build-dodge-ramboot` runs on Ubuntu. `build-dodge-ios` runs the kernel and
graphics jobs on macOS. Download names include the run number and attempt,
for example `dodge-ram-loader-run24-1`.

Pushes to `main` that change the AIR access instrumentation or its C
tests automatically build `userland-graphics` on Xcode 27.

| Target | Download prefix | Contents |
| --- | --- | --- |
| `loader-only` | `dodge-ram-loader-` | USB loader (`loader.efi`, `usb-payload.bin`) and hashes |
| `kernel-only` | `dodge-kernel-` | XNU `dodge-xnu-12377.bin` and build records |
| `display-audio-only` | `dodge-display-audio-` | Status-bar library and signed audio HAL for an existing graphics build |
| `macos-only` | `dodge-kernel-`, `dodge-userland-graphics-` | XNU, arm64e userland, Metal and AIR |
| `kernel-loader` | `dodge-kernel-`, `dodge-ram-loader-` | XNU and the USB loader |
| `native-ramboot` | All three component prefixes above | Loader, XNU and graphics |
| `boot-only` | `dodge-ramboot-` | Standalone firmware and loader image (`boot-dodge-ramboot.img`) |
| `all` | `dodge-ramboot-`, `dodge-kernel-`, `dodge-userland-graphics-` | Standalone image, XNU and graphics |
| `memprobe-only` | `dodge-memory-probe-template-` | Diagnostic template for `tools/memprobe.py` |
| `screen-firmware-only` | `dodge-screen-firmware-` | Screen firmware for the diagnostic template |

The patchers are `tools/patch_dodge_ram_loader.py` and `tools/patch_dodge_kernel.py`.
The assembler accepts both `dodge-ram-N` and the earlier `dodge-zw-N` loader
versions. For example, the verified #23 loader still reports `dodge-zw-23`.
Use the original build ID and hashes for that archive.

### Upstream compatibility

The XNU `12377.121.6` and userland baseline comes from the Redmi K90
(`annibale`, SM8750) port `v0.2.8`. Board detection distinguishes `dodge`
from `annibale`. The OnePlus touch driver lives in
[`bsd/dev/dodge/dodge_synaptics.c`](kernel/files/bsd/dev/dodge/dodge_synaptics.c).

Some upstream names are runtime interfaces. The first boot program mounts
the helper at `/annibale`; the Metal plugin loads `/annibale/lib/libannibaleair.dylib`.
The matching libraries, service names, `/dev/annibale-*` devices, `kern.annibale.*`
controls and upstream patch anchors retain those exact spellings.
`DODGE_ZERO_WRITE` and `ZERO_WRITE` control the loader and firmware storage
protections.

## Repository boundary

- No Apple IPSWs, decrypted caches, vendor firmware blobs, or per-device calibration data are committed or published here.
- Host-specific or ROM-specific dual-boot/cold-boot layouts stay local under `local/` (ignored by Git) and are intentionally excluded from this public tree.

## EFI memory probe (PJZ110, 24 GiB)

Select `memprobe-only` in Actions. Extract its `dodge-memory-probe-template-*` artifact and run
`python tools/memprobe.py prepare BUNDLE local/trial.img` on the host. This verifies the
manifest, embedded loader and firmware, then issues a fresh trial ID and prints the final
boot image SHA-256. The CI template itself has no active trial ID.

`inspect --serial SERIAL` checks RR's live ramoops allocation. When ready for an approved
trial, `arm --serial SERIAL local/trial.img` puts seven copies of each empty slot in the
Android kernel console. Use `--adb PATH` on either command if needed. Neither reboots the
phone. Only boot the prepared image after `arm` succeeds; for another attempt prepare a
new image. The probe only fills matching slots, with the console pages identity-mapped
and the full ramoops area reserved in EFI. Its fastboot interface allows queries, the
memory map, log retrieval and a normal reboot.

After RR returns, `collect --serial SERIAL local/trial.img` checks the trial record and
reads matching slots from the previous console or its Android `SYSTEM_LAST_KMSG` archive.
Each map describes the largest **single** free EFI descriptor after 32 MiB alignment and
payload exclusion. The pre-USB and post-USB results are labeled separately. Two matching
CRC-checked replicas or a CRC-checked majority from distinct replicas are required for
a memory result. A missing record does not identify a stall, and a reported span is not
an allocation. `decode local/trial.img CONSOLE_FILE` also works offline.

If RR discards the previous console, `screen-firmware-only` builds Mu's **DEBUG**
firmware for the same diagnostic loader. Its first `Project Silicium` banner is
after platform setup and before memory initialization. `DODGE EFI BEFORE USB`
reports the largest aligned single descriptor after RAM registration (`status=0`,
`base/detail` and `bytes` in hex). This is a pre-USB snapshot, not a reservation.
The DEBUG build also changes assertions and timing; a screen that stays on the
previous logo does not locate a stall.

The screen build omits `OplusProject` from the firmware volume and early
driver list. It queries the UFS boot slot even when the diskless build has
no UFS driver. Use USB for this comparison: firmware key input and charging
information may be unavailable without the OnePlus project protocol.

Extract `dodge-screen-firmware-*` separately. Use the **FD** SHA-256 printed by
the CI verification step and the extracted memory probe template directory:

```text
python tools/memprobe.py prepare BUNDLE local/screen-trial.img --screen-firmware SCREEN/SILICIUM_UEFI.fd --screen-sha256 FD_SHA256
```

The packer keeps the original BootShim, device tree, Android ramdisk and
`loader.efi`, issues a new trial ID and prints the final boot-image hash.
Screen output requires no `arm`. For an approved boot, record the phone screen
from before handoff; if `xnuloader` connects, query `oem memmap` for the
post-USB map.

## iOS 26 desktop experiments (PJZ110, 24 GiB)

Build the helper disk from the extracted graphics package and the pinned
`hackios-xnu-userland` checkout. `root26.apfs` is the small helper disk;
`system26.apfs` is the iOS system disk uploaded separately. Use `--target both`
for the first image build. To update only the helper and build a payload offline:

```text
python tools/build_images.py --target helper --ipsw-dir IPSW_DIR --userland-dist GRAPHICS_DIR --xnu-userland SOURCE_DIR --gpu-firmware GPU_DIR --out-dir local/images
python tools/ramboot.py build-payload --kernel KERNEL --helper-apfs local/images/root26.apfs --profile desktop --ram-gib 14 --out local/desktop.bin
```

### USB streaming on Windows

Once the phone is in the OnePlus USB RAM loader, `run` opens its WinUSB
interface directly. It reads the images once, builds the XNUP payload in
memory, and sends both through the same connection. It creates no temporary
files. Use `build-payload --out` separately to save a payload.

```text
python -B tools/ramboot.py run --system-apfs SYSTEM --kernel KERNEL --helper-apfs HELPER --profile adaptive-display --ram-gib 16 --display-buffering double --adaptive-refresh --gpu-max-mhz 1100 --manifest COMPONENTS.json --no-run
```

`--no-run` stops after staging. The loader acknowledges each protocol block
(default 256 MiB) and reports its cumulative byte count. WinUSB sends data
in 1 MiB writes to match the loader's receive buffer.

With `--manifest`, the `transfer_inputs` object must match the boot arguments,
payload SHA-256, RAM window, system size, block size, and block and system
SHA-256 hashes. Two reusable buffers let the host verify the next block while
sending the current one (up to 512 MiB total). The last block is held until the
full image hash matches. Without a manifest the uploader reuses a single 1 MiB
buffer and checks lengths and acknowledgments only. `--skip-system-upload`
checks the size and window of a ready disk; the loader cannot hash its contents.

### Desktop profiles

| Profile | What it tests |
| --- | --- |
| Omitted | Original clock and memory settings with the 4× UI: 13 GiB by default, 160 MHz GPU, 2 GiB compressor pool. The original desktop run panicked while decompressing a WKdm page. |
| `desktop` | LZ4-only memory compression, coherent GPU buffers, no register tracing or 20-second GPU observation loop. Keeps the 160 MHz GPU vote. |
| `adaptive` | Adds load- and touch-based clock changes with CPU and GPU ceilings of 2500 MHz and 607 MHz. Requires a new `kernel-only` Actions build. |
| `adaptive-kmem` | Adds `dodge_kmem=1` to `adaptive`. Requires a kernel with the resident memory patch. |
| `adaptive-recover` | Starts from `adaptive-kmem`, uses explicit GPU cache synchronization and enables Adreno recovery. |
| `adaptive-display` | Direct GPU imports and recovery with native double buffering. Requires 14 GiB (R9) or the optional 16 GiB layout (R10), V57 and native 4×. |

`--ram-gib 13` selects the original RAM window. `--ram-gib 14` and
`--ram-gib 16` halve the compressor backing pool
to 1 GiB to leave room for kernel mappings. The input-page multiplier doubles
to keep roughly the same page limit. Use the same window for the RAM upload
and payload. A 14 GiB `adaptive` run reached the desktop and 607 MHz on
touch, then lost database writes and GPU page tables and panicked.

For `adaptive`, look for `cpufreq: dodge idle tick ready` and check the
`AnnibaleGPU: GPU at` speed-change counter during swipes. The driver falls
back to the lowest GPU vote if the idle tick or temperature readings are
unavailable. Compare the memory-pressure messages and frame intervals
during the same gesture, since idle frames also enter the display averages.

### Kernel data allocation experiment

On that run the private kernel data range was only 842 MiB. RAM-backed
file pages and GPU page tables both use it. On `dodge` with a 13 or 14 GiB
window and at most 4 GiB left after the static mappings, `adaptive-kmem`
reduces the zone **virtual address reservation** from 16 to 12 GiB. The
physical zone budget still follows XNU's normal calculation. The expected
gain is about 1.33 GiB for each of the three kernel allocation ranges.
The 14 GiB run with kernel #19 reported 2253 MiB of private data VA.
It reached the desktop with complete app icons but stopped presenting
frames at swap 522. The first GPU error had already left the live log.

Compare `adaptive` and `adaptive-kmem` on the same patched kernel and
window. Look for `dodge: zone VA 12 GiB for resident md0`, the measured
`kmem_data_private_range`, and any file-page or page-table errors
(`kr=3`: no suitable address range; `kr=6`: resource shortage). On either
profile a failed signature-buffer allocation on `dodge` now returns a
load error to the caller. Check for `dodge: no memory for signature blob`
even if the kernel keeps running.

### Display size and GPU recovery

```text
python tools/ramboot.py build-payload --kernel KERNEL --helper-apfs HELPER --profile adaptive-display --ram-gib 14 --display-buffering double --out local/native-4x.bin
```

`build-payload` and `run` default to **1440×3168 at 4×** (360×792 points).
Use `--display` with a named profile to compare sizes. A custom `--cmdline`
is used verbatim. In both native modes the compositor and panel use the same
pixel dimensions. Touch coordinates are normalized.

| Display | Render size | Logical width | Panel scaling |
| --- | --- | ---: | ---: |
| `native-4x` (default) | 1440×3168 | 360 pt at 4× | 1:1 |
| `native` | 1440×3168 | 480 pt at 3× | 1:1 |
| `large` | 1200×2640 | 400 pt at 3× | 1.2× upscale |
| `larger` | 1080×2376 | 360 pt at 3× | 1.33× upscale |

With loader #20 and the V57 identity, `StartWindowServer` reported scale 4
and the BGRA swap was 1440×3168 → 1440×3168. The artwork catalog ends at 3×.
The new `libdodge-display.dylib` asks for the available logo, calendar and
clock-face artwork at 3× while preserving the 4× layout.

### Single camera hole and volume controls

R13 used the iPhone's dynamic split layout. A SpringBoard scene could
still draw a capsule over the first icon row even with the kernel mask
empty. Starting with R19, SpringBoard creates its aperture scene, then
suppresses it once the main workspace exists. The helper shifts the
portrait status row down 10 points on the 360-point layout. Check
`dodge-display:` for `system single hole`, `app single hole` and
`aperture suppressed after workspace`.

In R34 Settings, the clock started 20 points from the left edge and the
battery ended 49.75 points from the right. On R35, the battery still had
a 49.75-point margin in Settings and Bluetooth. On R36 the visible right
margin fell to 21 points on the home screen but stayed at 49.75 points
in Settings. R37 also adjusts existing constraints on reused status bars.
On R38, the visible right margin in Settings and the Wi-Fi list was
21 points. The clock started 19.25 points from the left edge.
Check `trailing region right anchor` and `reused trailing region aligned`
and measure both edges in Settings.

R35 used the compact ProgressUI class with the D5x artwork at boot.
Backboardd no longer reported `Unsupported screen class -1`. On R35 and
R36, Preferences reported the 360-point OnBoardingKit template, nonzero
header margins, centered text and both rows above the keyboard. The
tester confirmed both the title layout and the password row on R36.

R13 delivered both volume keys to backboardd but lacked the audio service
and plug-in. The new helper installs `AnnibaleAudio.driver` at the target
of the existing HAL symlink and registers `com.apple.audiomxd` on demand.
Check `annibale: audio: the speaker is with the HAL` and
`annibale-audio: the volume:` while pressing the buttons. For output on the
phone, use the [OnePlus stereo profile](#stereo-playback-trial).

With an older `--userland-dist`, extract the `display-audio-only` artifact
separately and pass `--display-audio-dir PATH` to `tools/build_images.py`
with `--target helper`. New full graphics builds already include both files.
Keep `--camera-bridge` if the previous helper used it.

### Building the graphics components

Use `native-ramboot` in Actions to build the USB loader, kernel and graphics
components without rebuilding the firmware. Rebuild `root26.apfs` with
`tools/build_images.py --target helper` and the new userland artifact. The updated
helper also enables linear surfaces in the widget renderer and restores the
widget service's registration notifications and 120-second fallback wake.
The Metal plugin and dylib allow up to 20 MiB on the caller-memory path:
the previous 16 MiB cutoff rejected an 18,251,776-byte full-screen request.
Look for `dodge: native Metal buffer accepted` in the log.

Only the GPU page-table walker advertises `dma-coherent` in the PJZ110
device tree. The recovery profile asks the driver to flush graphics data
explicitly. The #20 run froze after a GPU write permission fault. For updates
of up to 64 pages, the old address-cache invalidation discarded the high
address bits: e.g. `0x14cdcd000` became `0x4cdcd000`. The patch preserves
the full page address. Whether this caused the freeze is still unverified.

The driver can recover from a failed health check before allocating or
releasing buffers. A failed unmap still retains the backing pages. The
returned log reserves separate space for the first errors, page type,
nearby buffer owners, outstanding submissions and recovery outcome under
`dodge GPU and display records`. Collect the returned log before requesting a live
log, which replaces the staged result.

### Display buffering and desktop restarts

R8 used `gpu_coherent=1 gpu_recover=1` on the #21 kernel. Direct imports
eliminated the repeated buffer copies, but the desktop still stalled, tore
and restarted. Seven sampled render stalls were in a loader symbol lookup
for a private diagnostic counter, once per 256 draws. The new AIR patch
removes the lookups. The frame log now includes the total and longest
gaps of at least 90 ms, including idle time.

With `--profile adaptive-display` select `--display-buffering` to compare:

| Mode | Behavior |
| --- | --- |
| `single` | Draw into the inherited boot framebuffer, as on R8. |
| `probe` | Enable the display register clocks and inspect the inherited route and counters. Keep the original frame address. |
| `double` (profile default) | Check the route, sources, pitch, reserved addresses and moving frame counters before switching between two native frames. |

PJZ110 reserves 43 MiB for the display. At a 5760-byte pitch, slot A starts
at `0xfc800000` and the next 1 MiB-aligned slot at `0xfda00000`. Look for
`dodge: native double buffer active` on the device. An unrecognized layout
keeps the boot framebuffer. Once active, the driver checks the flush, frame
counter and source addresses before reusing the previous slot. The K90
panel commands and scaling stay off.

Large render targets (8 MiB or more) skip Mesa's second reuse cache. R9
and R10 allowed up to 96 MiB of idle buffers per GPU client, reducing that
budget under pressure. The 96 MiB recording buffer is allocated on demand.
The returned log has separate slots for the first 16 `dodge: display exit`
records with the signal, reason, footprint, peak, limit and available memory.
In XNU 12377 namespace 1 is jetsam, 2 is a signal, 15 is RunningBoard and
20 is the watchdog.

R9 enabled both native buffers on PJZ110. INTF1 advanced 12 times in
200 ms. Tearing improved but frame pacing was still uneven. The retained
log showed `backboardd` at 1885 MiB with only 96 MiB available, killed for
VM page shortage (`1:0x4`). SpringBoard then exited with reason `15:0`.
The display service footprint includes more than its GPU buffers.

### R10 on PJZ110 (24 GiB)

The 24 GiB phone had a contiguous 21 GiB EFI range starting at `0x8c0000000`.
The resident system disk and boot data occupied 10.26 GiB. The loader
claimed 16 GiB and XNU reported 5875 MiB for VM, up from about 3827 MiB.
The loader requires the matching EFI base and size, a 10–11 GiB resident
disk and the new kernel. XNU reserves additional bootstrap page tables
and reduces zone VA from 12 to 10 GiB to accommodate the physical mapping.

```text
python tools/ramboot.py build-payload --profile adaptive-display --ram-gib 16 --display-buffering double --protect-frame-source --gpu-max-mhz 832 --kernel KERNEL --helper-apfs HELPER --out local/native-16g.bin
```

Check `dodge-ram16=1` on the loader and `dodge: resident 16 GiB, zone VA 10 GiB`
in the kernel log. R10 used the helper built with `--camera-bridge` and
both of the following options. Compare each new build with the previous run.

* `--protect-frame-source`: prevent reuse of the source frame until the
  display thread finishes copying it. Requires `--display-buffering double`.
* `--gpu-max-mhz 832`: raise the ceiling on the tested Sun v2.0 board.
  Stock .402 uses a different 832 MHz power level on v1. Keep the 607 MHz
  default when the revision is unknown. Thermal limits still apply.

`dodge: GPU peak` records per-client mapping totals by type at new 256 MiB
bands starting at 512 MiB. Imported surfaces and caller memory can share
pages. Do not add them to the process footprint.

Older scripts can still pass the previous option names. `--help` shows the
current names. The USB protocol and kernel arguments (`memsize`, `fb_flip`,
`dodge_surface_hold`) use the same encoding as #23.

### R11 display changes and startup fix

Run 24 on PJZ110 identified the AA569 P 3 A0019 panel, measured 60 Hz twice
and timed one image transfer at 6885 µs. iOS started while the framebuffer
was still measuring refresh, before the remaining platform services had
started. It requested a restart before the first 120 Hz measurement. The
updated packer requires a kernel that starts those services before testing
the panel. Look for `dodge: starting AA569 display after platform services`.

For the tested Sun v2.0 board with GPU speed bin 232:

```text
python tools/ramboot.py build-payload --profile adaptive-display --ram-gib 16 --display-buffering double --adaptive-refresh --gpu-max-mhz 1100 --kernel KERNEL --helper-apfs HELPER --out local/r11.bin
```

`--gpu-max-mhz 1100` selects the highest of the 14 stock .402 levels for
this bin. It keeps the 160 MHz floor, load and touch response, and thermal
limits. Run 25 reached the Chinese desktop. The GPU driver reported 1100 MHz
during interaction and 160 MHz after it stopped.

`--adaptive-refresh` includes frame protection. It checks the inherited
display route, DSI controller, power mode, panel ID and PWM selector before
requesting the [stock .402 120 Hz timing](https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/display-devicetree/oplus/panel/dsi-panel-AA569-P-3-A0019-dsc-cmd.dtsi#L45-L73).
Both native timings use a 1363.2 MHz link clock and a 6800 µs transfer budget.

In the R10 app switcher, two 360×792 images repeatedly failed Metal's
64-byte row alignment check. The screenshots also showed a dark rectangle
behind the cards. R11 pads eligible new 4× UI images from 1440 to 1472
bytes per row before allocation. The native panel stays at 1440×3168.
`dodge: UI surface` reports the requested and actual row lengths, including
cases where the image borrows memory and its layout must be preserved.

With frame protection and native double buffering, a change to a source's
GPU submission or CPU update counter during the copy cancels that flip.
`dodge: frame source changed` identifies these cases. The next draw refreshes
the entire off-screen buffer. To reduce repeated large allocations, the
display service can retain up to 160 MiB of idle buffers when at least
1 GiB is available. Other clients keep the previous limits.

### R12 refresh qualification

Run 25 measured 60 transfers/s on the inherited 50-tick line clock, both
before and after the 120 Hz command. After the nominal 60 Hz fallback the
controller delivered only 30.2 transfers/s. In 45.4 s of interaction it
reported 1372 transfers and 1223 confirmed buffer changes (26.9 FPS).

On that handoff the driver now tests frame-by-frame triggering before
applying another divider. Two 24-frame bursts must each take 190–211 ms
before the driver requests a 1 Hz idle floor. It checks a third burst after
idle before publishing a 10–120 Hz range to Core Animation. Failed startup
tests restore continuous transfers and measure the rate again. Look for
`dodge: AA569 counters`, `dodge: AA569 demand test` and
`dodge: AA569 automatic fallback measured`. The controller cannot measure
the panel's internal scan rate during self-refresh.

Run 26 saw 24 TE line resets but only 12 link transfers in 200 ms. The
demand test exited before the first burst completed. The driver restored
60 Hz and measured 2432 transfers and 1782 new frames in 40.26 seconds
of interaction (44.26 FPS). WinUSB uploaded the same 41 system blocks in
58.73 seconds, down from 133.26 seconds with file staging.

### R13 display handoff and buffer reuse

The driver waits for two sync edges and an idle link after disabling
automatic transfers. It checks which counters stay still for 35 ms, then
requires a DSI start, a completed transfer, a matching counter increment
and the intended source addresses. Look for `dodge: AA569 handoff drained`,
`dodge: AA569 demand counter` or `dodge: AA569 demand stopped at`.
If only the post-idle burst is slow, two fresh bursts at the fixed floor
can qualify fixed 120 Hz independently of adaptive refresh.

For `backboardd` only, new 8–36 MiB GPU buffers use 512 KiB capacity
increments below 16 MiB and 1 MiB increments above it when at least 1 GiB
is available. The R13 idle pool topped out at 160 MiB. The driver tries the
original size if the larger allocation fails. `dodge: display targets`
reports reuse, new allocations and their slowest duration separately from
the system-wide GPU statistics.

Run 27 drained one outstanding automatic transfer. The panel link then
completed three 24-transfer bursts in 198.660, 198.616 and 198.639 ms,
including one after idle. SpringBoard reported a 120 Hz mode. The first
eight interaction windows had 1912 confirmed frames in 41.96 s (45.57 FPS,
up from 44.26 in R12), with no perceptible improvement. Even a later
five-second sample with no gaps above 90 ms had 418 new frames in 5.008 s
(83.47 FPS); 361 of 420 submissions had to wait for the previous one.

### R14 native presentation (pending device verification)

The panel transfer took 6.88 ms in R13. Waiting until the end of a transfer
before starting a copy would leave only 1.45 ms before the next 120 Hz
refresh. As in the stock [Sun command encoder](https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/display-drivers/msm/sde/sde_encoder_phys_cmd.c#L2333-L2398),
the [OnePlus presenter](kernel/files/iokit/Kernel/DodgeDisplayPipeline.inc)
distinguishes a transfer in progress from a completed transfer. It can
prepare the spare slot while both pipes read the other slot. It checks
the source generation before releasing it to iOS and requires a completed
transfer before submitting the prepared slot. The native BGRA path compares
and copies rows in one pass, including stale rows in the spare.

`dodge: AA569 write progress` reports how many startup transfers showed
an advancing write pointer and whether overlap qualified. `dodge: native
pipeline` separates acquiring the spare, processing rows, releasing the
source and waiting for the previous transfer to finish. The last field
measures the producer's average wait when the queue was full. For a desktop
test, swipe between home pages continuously for 30 s. Use consecutive
`dodge: refresh target` **new frames / elapsed time** and frame intervals
to evaluate sustained animation, separate from app launches and idle.
`python tools/display_windows.py LOG --first 3 --last 8` shows the selected
windows from one capture. Its total includes all pauses between presentations.

### Native display and radio trials

On the PJZ110, R19 restored the Chinese home screen and moved the status
bar below the camera hole. R21 showed the volume HUD after a simulated
button press. The Ganges 2.0 controller switched from 115200 to 3000000
baud, accepted the 942 firmware segments and 55 NVM segments, and answered
HCI Reset. R23 used the device tree address, `BT_HCI_TRANSPORT=H4:POSIX`
and `BT_CHIP=ACI BT`. BlueTool handled boot and init, `bluetoothd` opened
the channel, and the Bluetooth pane in Settings found a nearby device.

For the display comparison, start on the first home page and alternate
40 left and right swipes. Check the home page again at the end. Compare
the same number of whole five-second windows inside each gesture sequence.
For example, for the first command in R23:

```text
python tools/display_windows.py LOG --gesture-sequence 1 --last 6
```

Use one capture containing both markers. The reader discards the first
partial interval and rejects repeated starts. In R22 iOS reclaimed the
gesture process after reaching the compressor input limit, then started
it again. R23 doubled the input-page allowance within the same compressed
pool and skipped commands that predated the helper process.

| Trial | Confirmed frames | Seconds | Mean FPS |
| --- | ---: | ---: | ---: |
| R19 | 2,516 | 30.192455 | 83.33 |
| R20 | 2,565 | 30.130633 | 85.13 |
| R23 | 2,285 | 30.084560 | 75.95 |
| R24 | 2,404 | 30.190935 | 79.63 |
| R26 | 2,481 | 30.125807 | 82.35 |
| R30 | 3,370 | 30.044244 | 112.17 |
| R31 | 3,374 | 30.047344 | 112.29 |

R19 and R20 used protected copies at 1440×3168. R23 passed the splash
transfer and restore test on the empty CB3 bank and presented every frame
in this sample by direct scanout. Across all seven interior windows R23
confirmed 2,581 direct frames and reported zero failed transfers.

R25 raised the presenter and retirement threads to priority 92. Both
40-swipe runs contained five whole windows. Over the same first five
windows R24 averaged 79.10 FPS. R25 delivered 2,833 frames in 25.067238 s
(113.02 FPS) and 2,836 in 25.085067 s (113.06 FPS). 96.6% of the
intervals in each run were under 10 ms. Neither run had a transfer failure.
The next boot did not sustain this rate. With one continuous drag, R27
recorded 3,055 direct frames in 30.182648 s (101.22 FPS). Back on the
page test, R28 presented 1,887 frames in 25.157346 s (75.01 FPS), all
direct. It ended on Today View, unlike R25, so the workloads differ.

R29 started and ended on the first home page. It presented 2,819 direct
frames in 25.099015 s (112.32 FPS), with 2,694 intervals under 10 ms,
zero pauses and zero transfer failures. The continuous drag ended on
Today View and delivered 2,953 frames in 30.049293 s (98.27 FPS) with
30 pauses in the first six whole windows.
R30 repeated the page test at 112.15 FPS over the first five windows
(2,808 frames in 25.036799 s). Across all six windows no transfers
failed, and 95.8% of intervals were under 10 ms. The first six continuous
drag windows averaged 98.49 FPS with 31 pauses. R31 recorded 95.94 FPS
and 30 pauses in the corresponding drag windows.

R32 contained five full page windows. Compared over those windows, R31
averaged 112.14 FPS and R32 111.44 FPS (2,792 frames in 25.053865 s).
The first six R32 drag windows averaged 97.03 FPS, including 30 pauses.
R34 delivered 2,808 direct frames over five page windows in 25.051227 s
(112.09 FPS), with no pauses or transfer failures. Over six drag windows
after wake it delivered 2,904 frames in 30.064842 s (96.59 FPS) with
30 pauses, all direct and with no transfer failures.
The 120 Hz panel test measures the link, not sustained iOS frame rate.

For a RAM test, pass `--gesture-test` to both the helper builder and the
direct-display payload builder. The test helper accepts `pages` for the
comparison above or `glide` for 40 seconds of continuous contact. Keep
these measurements separate: `pages` includes the time between swipes.
`done` closes the helper. In R31 and R32 iOS reclaimed the test process
on wake after a long idle period, even with conditional `KeepAlive`.
Check for a matching `dodge-test: complete` before using a measurement.
The helper skips any command already in the mailbox on startup. It
accepts new commands only within the first 20 minutes of uptime.
The iOS session continues after the helper exits.

### Metal and in-contact frame timing

The [A830 Metal performance plan (中文)](docs/a830-performance-plan.zh-CN.md)
sets out the 110 FPS 1% Low target, the measured bottlenecks and the
validation steps for a dedicated Adreno 830 command path.

**The low-frame-rate experiment ended at R117.** None of the four scenes
reached 110 FPS 1% Low. The final 40-second drag averaged 116.35 FPS but
fell to 48.08 FPS 1% Low, with 107 transfers in its worst rolling second.
The six home-page swipes after the panels scored 25.63 FPS 1% Low (three
tail samples). The ten-minute acceptance run was not attempted.

#### Metal memory accounting

The [allocation adapter](tools/patch_dodge_memory.py) replaces the device's
constant zero with live storage at the allocator used by the AIR screen.
The Metal device and Mesa have separate kernel connections. Asking just
the device's connection would miss Mesa's allocations. An atomic counter
tracks newly allocated and reactivated BOs until their last reference
goes away. Heap blocks count once, not once per slice. Imports, views and
unused cache entries do not add a second charge. Private textures report
their backing size, including padding, and update it on purge and restore.
The number is a driver working set, not the total physical footprint or
the kernel's idle pool. The suggested limit stays at 512 MiB for comparison.

This follows [dada's active-block accounting](https://github.com/superboyyy/hakios-arm64e-dada/blob/f1ae906fcc43ba8f763663257724ba938fb820ab/gpu2/patches/metal2vulkan-720ef1c-dada.patch#L941-L960)
on the native Freedreno path. Use `dodge-offscreen --memory` on the matching
driver to check two native-size textures and a view before the pixel tests.
The diagnostic GPU pass profile logs `dodge: Metal memory queries` in the
compositor. Compare the frequency of those queries, allocation peaks and
frame times on the same UI workload before attributing a speedup.

When the idle buffer budget falls to zero, a [retired target](kernel/files/iokit/Kernel/DodgeRetiredTarget.inc)
can go directly from the compositor's pending list to a new handle.
This requires the same client, size and flags, driver-owned backing, and
completion of the original global fence. A pending or imported buffer
never qualifies. `dodge: retired targets` distinguishes checks from uses.

With `gpu_log=1`, each slow compositor allocation of at least 8 MiB taking
at least 1 ms gets a slot in a 256-entry ring. `dodge: scratch` records the
first submission using it. For multiple such allocations in a submission
the trace keeps the longest duration, the total count and overwritten
count. `frame_profile.py` joins the record by fence to the actual source,
and clips the overlap to the part of the frame before the display request.
An overlap alone does not establish that the allocation blocked that frame.

For a local JSON report of the actual slowest 1% and contact edges, use
`python tools/frame_profile.py FIRST_LOG notices-48 SEQUENCE --next SECOND_LOG`.
The [profiler](tools/frame_profile.py) works on timing-only captures too.
Missing stages stay unknown. On a diagnostic boot with `gpu_log=1 gpu_tl=1`,
it pairs submissions and retirements across the whole scene, including idle
gaps, then clips GPU execution to each contact. Queue overlap is measured
per waiting job; two jobs can wait for the same work. Do not add their
waiting times to estimate GPU utilization.

For both panels, `opening` separates the initial pull from repeats. It
reports the second completion after touch-down, how many first gaps enter
the slowest 1%, and, on GPU profiles, the first compositor submission and
GPU work up to that second completion. Check coverage against `repeats`:
missing completions are not zero-latency samples.

With the GPU timeline enabled, the kernel records the confirmed slow frame's surface, seed and fence in
`dodge: source`. `dodge: refs` gives the submission fence, surface buffer
count, a 32-bit mask of prior uses of the same surface objects (bit 0:
previous fence), and the count outside that history. This is evidence of
reuse only. The producer and consumer may both be readers. `dodge: ao`
brackets the GPU clock with two XNU clock reads. Older logs have only a
boot anchor. The profiler rejects ambiguous, incomplete or non-serial GPU
timelines. It does not change the scoring tool.

`python tools/motion_profile.py FIRST_LOG action-settings SEQUENCE --next SECOND_LOG`
separates the actual contact, switcher hold, interval across release and
900 ms after release. A later transfer is required to cover that window.
Older timed gestures use 350 ms. Check the page reached separately: a
request name or a Settings GPU submission does not identify the pixels.
The diagnostic profile samples main-loop work around the Core Animation
observer order, including status-bar layout. These durations overlap.

`before_first_swap` shows which Metal phases overlapped the time from
touch-down to the first swap request, excluding swaps already in flight.
`preparations` lists complete large-buffer wiring intervals.
`preparation_phases` groups them by movement, hold, release and calls
crossing those boundaries. The times refer to the calls, not the later
submissions. A missing `paging` record leaves the phase's wait total
unknown. `paired_motion.py` compares only phases with observations on
both sides. `backdrop`
reports main-thread PaperBoard requests, including time spent rendering
inside the request. Only a weak image identity match for the same provider
and style is reported as `same_image_as_warmup`.

The [offline trials](docs/offline-2026-12-16.zh-CN.md) use one
`--perf-trial` at a time. `page-lead` starts free-page replenishment at
64 MiB and targets 80 MiB. `page-burst` requires the #144 kernel marker
and tests 128/160 MiB. Both preserve the normal privileged reserve and
throttle limit. `native-fit` rounds eligible near-full-screen allocations.
`poster-five` tries a shorter inverse-angle polynomial only in the dynamic
wallpaper process. `late-fp16` postpones backing large private half-float
targets until the compositor needs their pixels or binds them physically.
It requires matching Metal and AIR libraries. Check `access.fp16` for
layouts released without a BO, first-use cost and failures. `recordings`
links slow texture creation to nested allocation requests by thread and
timestamp. Compare each trial against the same timed native profile.
Use `--motion-profile` separately for diagnosis. In `dispatch_profile.py`,
`notice_pulls` and `control_pulls` show the synchronous setup and its
nested timings. An absent `date` record leaves reuse unknown.

Independent SpringBoard options can be combined with `page-lead`,
`page-burst`, `native-fit`, `poster-five` or `late-fp16` on a matching
helper. They are off by default. `--switcher-cache` asks PaperBoard for
the native Home effect at idle. `--clock-pattern` checks system results
on two different pulls before reusing date formats; #145 also checks the
Chinese lunar formatter. It formats the current date on every call.
`--control-header` requires the #146 display capability and prepares one
unattached status bar for the first portrait opening. Use the control
without that flag on the same image. The original `--perf-trial
switcher-cache` and `--perf-trial clock-pattern` remain standalone options.

With the full GPU profile, `dodge: roles` records up to four imported
surfaces per merged submission. The [motion report](tools/motion_profile.py)
matches the kernel's prior-use bit to the exact surface identity and a
recorded render target or sampler binding. Overflow, a different identity,
or a gap in the 32-job history stays unclassified. A binding may be
conditional in the shader; these counters never authorize discarding work.

Kernel builds also publish a separate `dodge-offscreen` diagnostic. Its
[Metal reference](userland/dodge_offscreen.m) clears and copies overlapping
regions into a reused BGRA8 texture, waits for completion, then compares
every pixel and guard against a [CPU oracle](userland/dodge_offscreen.h).
The six cases use 64×64 and 1440×3168, including tight and padded readback
rows. CI runs the [host test](tools/test_dodge_offscreen.c) and signs the
iOS executable. The normal image does not include it. A host pass does
not verify the GPU result or measure FPS.

The same executable accepts `--render` for [E1](userland/dodge_sample.inc).
It uses two shader functions from the device's 23G90 system library.
An indexed 60×60 grid exercises both index widths, nonzero constant-buffer
offsets, nearest and linear filtering, a moving scissor and four simultaneous
outputs: premultiplied source-over, a masked FP16 target, red-only writes
and an unblended copy. The [CPU reference](userland/dodge_sample_oracle.h)
checks the full image and row guards. Only linear-filtered RGB channels
inside the scissor allow one level of error; masks, clear areas and alpha
must match exactly. `--memory` also checks purge, restoration and initial
zeroes. All modes require the native A830 backend. To include the signed
reference in a diagnostic RAM helper, pass `--gesture-test --offscreen-reference PATH_TO_DODGE_OFFSCREEN`
to `tools/build_images.py` outside cache collection. This places it at
`/annibale/bin/dodge-offscreen` for a separate run.

#### Offscreen A830 packet comparison

`--offscreen-pair` is a separate, one-shot use of the RAM test helper.
Add it to `--gesture-test --offscreen-reference PATH_TO_DODGE_OFFSCREEN`
with the matching graphics build. It replaces gesture input with a waiting
process. Use the 16 GiB native 4× direct profile with `--battery-dsp` and
`--gesture-test`, without timing, cache collection or a performance trial.
The program opens Metal only on the first explicit request. Once the
desktop and the `a830-pair v1 ready` marker are present, the two host steps
are:

```text
python tools/ramboot.py request-offscreen-pair
python tools/pm4_pair.py LOG
```

Run the second step on one complete snapshot after `a830-pair v1 end 1 0`.
An interrupted request needs a new comparison boot. The program first
checks allocation, clear, copy and readback. For each geometry it then
checks the stock packet and pixels before the [A830 encoder](userland/dodge_pm4_draw.inc)
can write a draw packet. Mesa still owns state setup, resource tracking,
barriers, submission and fences. The system UI uses its regular path.

The comparison covers a six-vertex quad and a 21,600-element mesh with
16- and 32-bit indices at 64×64 and 1440×3168. Each path uses separate
targets. All four must agree byte for byte as well as pass the CPU oracle.
Fallback, an absent or duplicate draw, and incomplete results fail the
comparison. The report excludes one warm-up per shape and all readbacks.
It measures wall time from command-buffer creation through `commit` and
through completion, **not** isolated GPU time or display FPS.

The regular compositor now records a four-byte binding layout per eligible
pipeline. It still validates resources and offsets on every draw.
`tools/driver_profile.py` reports actual compact bindings in diagnostic
groups of 8,192 draws. In [motion reports](tools/motion_profile.py),
`long_gap_commits` clips observed Metal phases to intervals of at least
25 ms within a contact. Unobserved and deferred work stay separate.

Build `macos-only` for the Metal front end, AIR and kernel together. On
R39 both compositor processes use an interactive completion worker.
The driver drains completions in FIFO batches, reuses binding lookups
and caches the disabled audit state. AIR keeps small constant uploads
with the stage and frees larger windows after the draw. GPU completion,
writeback, surface holds and the panel transfer checks still gate reuse.

R42 requests a GPU clock increase on the governor's first wake after
touch. The request yields to outstanding work and respects the thermal
limit. R45 indexes render pipelines by digest and handle, checks the
full key and device on lookup, and skips event walks on command buffers
that carry no such events.

For a finite test add `--gesture-test --gesture-timing` to the direct
display payload and build the helper with `--gesture-test`.
Once the first home page is visible, the loader command
`oem sh dodge-test desk-six` returns a sequence number. Wait for
`dodge-test: complete` with that number. `dodge: shown` records confirmed
transfer timestamps in batches of up to 16. Analyze one log snapshot
containing the whole gesture, using the number returned for that test:

```text
python tools/gesture_timing.py LOG desk-six SEQUENCE
python tools/gesture_timing.py LOG glide SEQUENCE --stages
python tools/gesture_timing.py FIRST_LOG notices-48 SEQUENCE --next SECOND_LOG
```

Use `desk-six`, `control-eight` and `notices-eight` from the first home
page. Use `library-six` from the App Library, after checking the view.
Verify the ending view too: pulling past the top of a short App Library
opens alphabetical search. A test in that view has a different workload.

`interval_fps` measures consecutive completions within the same contact.
`contact_fps` includes the entire time the finger was down, even when
no frame reached the display. The first completion may belong to a
previously submitted frame, so its delay is not touch-to-photon latency.
Keep intervals over 90 ms and flag gestures that missed their deadlines.

#### Slow frames

`low_1_fps` is one second divided by the mean duration of the slowest
`ceil(N / 100)` intervals. `low_0_1_fps` uses `ceil(N / 1000)`. The
110 FPS target therefore requires the slowest 1% to average at most
9.09 ms. These are confirmed display transfers, not panel refresh ticks.
The analyzer keeps cold starts and reports the number of tail samples.
An interval must start and end within one contact. `max_edge_wait_ms`
also shows the longest wait between a contact edge and its nearest frame,
or the whole contact if no frame completed. `max_first_completion_ms`
counts only the leading edge of contacts with at least one completion.

`worst_second_fps` counts frames in the least productive rolling second
of uninterrupted contact. It is unavailable for contacts shorter than
one second. Do not concatenate swipes or drop an unusually slow first
second. For a long test, save overlapping snapshots and use `--next` in
time order. Each join requires the earlier snapshot's final batch to
match a whole batch in the next snapshot, including absolute timestamps.

| Original 40 s drag | 1% Low FPS | 0.1% Low FPS | Worst second | Longest interval |
|---|---:|---:|---:|---:|
| R46 | 8.30 | 7.44 | 84 | 140.70 ms |
| R47 | 8.72 | 6.81 | 69 | 182.15 ms |
| R48 (different widget layout) | 14.31 | 11.58 | 85 | 115.91 ms |
| R49 | 18.11 | 11.39 | 78 | 173.82 ms |
| R52 (build 65) | 18.13 | 13.13 | 83 | 148.97 ms |
| R55 (build 66) | 16.85 | 9.14 | 81 | 190.42 ms |
| R57 (build 67) | 19.10 | 11.18 | 77 | 165.55 ms |
| R59 (builds 67 + 68, R48 layout) | 32.79 | 15.83 | 91 | 124.18 ms |
| R61 (builds 69 + 71, normal layout) | 30.63 | 14.38 | 84 | 182.15 ms |
| R62 (builds 69 + 72) | 28.13 | 12.58 | 84 | 190.40 ms |
| R63 (display 73) | 33.36 | 17.76 | 89 | 99.38 ms |
| R65 (display 74, R48 layout) | 29.14 | 11.62 | 79 | 173.83 ms |
| R66 (display 75, normal layout) | 33.11 | 17.32 | 99 | 91.07 ms |
| R67 (display 76) | 27.82 | 12.05 | 93 | 157.29 ms |
| R70 (display 77, R48 layout) | 31.86 | 11.62 | 95 | 157.33 ms |
| R71 (display 77, normal layout) | 31.40 | 10.41 | 93 | 182.10 ms |
| R72 (graphics 78, normal layout) | 36.94 | 17.69 | 93 | 107.61 ms |
| R74 (graphics 79, normal layout) | 37.36 | 18.87 | 97 | 91.06 ms |
| R77 (display 81, R48 layout) | 44.30 | 18.17 | 94 | 82.73 ms |
| R78 (display 81, normal layout) | 42.33 | 16.33 | 89 | 99.32 ms |
| R80 (graphics 83, normal layout) | 43.95 | 14.38 | 98 | 140.71 ms |
| R83 (graphics 84, normal layout) | 48.95 | 23.12 | 101 | 91.06 ms |
| R85 (graphics 85, R48 layout) | 36.26 | 13.13 | 93 | 99.31 ms |
| R87 (graphics 86, normal layout) | 46.09 | 19.49 | 94 | 91.04 ms |
| R89 (graphics 87, normal layout) | 44.75 | 19.40 | 100 | 107.60 ms |
| R90 (graphics 88, R48 layout) | 45.02 | 19.49 | 97 | 74.48 ms |
| R92 (graphics 88, normal layout) | 41.95 | 15.11 | 90 | 107.56 ms |
| R95 (graphics 89, normal layout) | 48.07 | 21.47 | 104 | 99.31 ms |
| R98 (display 90, normal layout) | 39.38 | 12.32 | 83 | 165.54 ms |
| R100 (display 90, radio link down) | 16.50 | 9.29 | 99 | 107.74 ms |
| R102 (graphics 92, normal layout) | 42.83 | 14.33 | 86 | 165.55 ms |
| R106 (graphics 93) | 17.58 | 10.04 | 102 | 100.48 ms |
| R108 (graphics 94) | 48.56 | 24.04 | 102 | 91.04 ms |
| R114 (graphics 97) | 51.04 | 26.25 | 107 | 82.81 ms |
| R115 (graphics 97, repeat) | 43.63 | 18.23 | 106 | 91.09 ms |
| R117 (graphics 97, display 98) | 48.08 | 20.73 | 107 | 91.08 ms |

On R49, `desk-six` had 263 frame intervals. Only three entered the
1% Low calculation. The first `notices-eight` and `control-eight`
had two tail samples each. R51 adds `desk-48`, `notices-48` and
`control-48` with the same per-contact path and delay. `done` stops
an extended sequence between contacts. Exclude that unfinished sequence.

The optional `--profile-gpu-passes` helper flag adds GPU timestamps in
backboardd for a diagnostic boot. Use a separate boot without profiling
for scores. R51 keeps both home icon grids available, caches unchanged
blend constants, and avoids a second submission after the A830 sampler
barrier. It skips the tiled load of the second FP16 color attachment
only when every draw masked it off and no framebuffer fetch, clear or
resolve needs it.

R51 lost battery telemetry during DSP startup. R52 ran the same build
after a cold restart. The original drag produced 4,323 frames. Of its
44 slowest intervals, 41 began between 50 ms before and 100 ms after a
one-second reversal. The mean interval was 55.16 ms, including 35.28 ms
before the next SwapEnd. The two 48-contact tests below followed the
drag, with a return to the first home page between scenes.

| Trial / scene | 1% Low (samples) | 0.1% Low (samples) | Max interval | Max down to first completion | Contact FPS |
|---|---:|---:|---:|---:|---:|
| R52 Notification Center | 32.31 (10) | 30.16 (1) | 33.15 ms | 286.21 ms | 60.79 |
| R55 Notification Center | 19.89 (11) | 6.90 (2) | 240.05 ms | 77.14 ms | 62.46 |
| R57 Notification Center | 19.55 (10) | 4.17 (1) | 239.99 ms | 72.89 ms | 61.50 |
| R61 Notification Center | 31.33 (11) | 26.83 (2) | 41.40 ms | 248.43 ms | 63.23 |
| R62 Notification Center | 20.95 (11) | 7.79 (2) | 215.21 ms | 72.97 ms | 63.05 |
| R70 Notification Center | 19.12 (10) | 4.83 (1) | 206.97 ms | 74.89 ms | 62.35 |
| R72 Notification Center | 36.28 (11) | 26.82 (2) | 41.40 ms | 253.84 ms | 63.17 |
| R74 Notification Center | 18.84 (11) | 6.36 (2) | 240.02 ms | 72.64 ms | 62.99 |
| R77 Notification Center | 28.74 (10) | 20.13 (1) | 49.67 ms | 243.73 ms | 61.02 |
| R80 Notification Center | 34.70 (10) | 30.19 (1) | 33.12 ms | 257.27 ms | 61.33 |
| R83 Notification Center | 18.49 (10) | 4.29 (1) | 232.91 ms | 73.17 ms | 61.32 |
| R85 Notification Center | 19.43 (10) | 4.83 (1) | 206.91 ms | 89.76 ms | 62.33 |
| R87 Notification Center | 28.09 (10) | 20.15 (1) | 49.62 ms | 253.06 ms | 61.74 |
| R92 Notification Center | 35.11 (11) | 24.17 (2) | 49.65 ms | 242.44 ms | 66.92 |
| R95 Notification Center | 36.04 (11) | 26.44 (2) | 49.65 ms | 215.78 ms | 67.75 |
| R98 Notification Center | 21.45 (11) | 7.35 (2) | 214.11 ms | 70.11 ms | 66.68 |
| R102 Notification Center | 24.91 (11) | 9.61 (2) | 182.16 ms | 66.17 ms | 68.23 |
| R106 Notification Center | 36.80 (11) | 30.20 (2) | 33.12 ms | 232.21 ms | 67.45 |
| R108 Notification Center | 22.64 (11) | 8.95 (2) | 182.09 ms | 68.21 ms | 65.37 |
| R114 Notification Center | 20.59 (11) | 7.55 (2) | 231.95 ms | 71.13 ms | 65.59 |
| R115 Notification Center | 35.80 (11) | 30.19 (2) | 33.13 ms | 219.14 ms | 65.37 |
| R117 Notification Center | 23.51 (11) | 9.34 (2) | 180.96 ms | 70.99 ms | 66.51 |
| R52 Control Center | 14.95 (12) | 11.51 (2) | 91.03 ms | 217.06 ms | 69.77 |
| R55 Control Center | 12.08 (12) | 6.90 (2) | 198.61 ms | 93.46 ms | 70.23 |
| R57 Control Center | 13.64 (12) | 10.92 (2) | 92.15 ms | 217.30 ms | 71.25 |
| R61 Control Center | 13.57 (12) | 7.08 (2) | 198.63 ms | 100.05 ms | 70.36 |
| R62 Control Center | 13.58 (12) | 10.98 (2) | 91.06 ms | 188.74 ms | 69.89 |
| R70 Control Center | 14.60 (13) | 10.84 (2) | 92.27 ms | 219.29 ms | 74.52 |
| R72 Control Center | 14.66 (13) | 10.07 (2) | 107.58 ms | 226.35 ms | 76.43 |
| R74 Control Center | 14.12 (13) | 6.53 (2) | 215.14 ms | 104.85 ms | 76.61 |
| R77 Control Center | 13.20 (13) | 6.53 (2) | 215.20 ms | 108.90 ms | 76.19 |
| R80 Control Center | 13.29 (13) | 6.36 (2) | 215.26 ms | 105.89 ms | 76.43 |
| R83 Control Center | 13.55 (12) | 10.07 (2) | 99.33 ms | 227.98 ms | 73.08 |
| R85 Control Center | 12.78 (13) | 9.67 (2) | 107.55 ms | 227.19 ms | 74.51 |
| R87 Control Center | 13.08 (13) | 10.99 (2) | 91.05 ms | 210.34 ms | 74.69 |
| R92 Control Center | 12.17 (13) | 7.55 (2) | 165.46 ms | 108.27 ms | 74.94 |
| R95 Control Center | 16.38 (13) | 12.08 (2) | 82.78 ms | 221.03 ms | 75.83 |
| R98 Control Center | 14.62 (13) | 9.67 (2) | 107.59 ms | 288.09 ms | 74.52 |
| R102 Control Center | 11.82 (13) | 7.32 (2) | 173.81 ms | 98.89 ms | 75.53 |
| R106 Control Center | 15.40 (13) | 12.00 (2) | 83.89 ms | 219.47 ms | 76.67 |
| R108 Control Center | 13.79 (13) | 10.51 (2) | 99.31 ms | 213.17 ms | 74.76 |
| R114 Control Center | 14.17 (13) | 10.57 (2) | 98.21 ms | 215.81 ms | 75.53 |
| R115 Control Center | 11.41 (12) | 9.66 (2) | 107.60 ms | 219.44 ms | 73.99 |
| R117 Control Center | 13.51 (13) | 6.04 (2) | 231.75 ms | 94.78 ms | 75.83 |

In Notification Center, 186 of 192 sampled intervals of at least 22 ms
included a GPU wait over 15 ms. Eleven allocation reports during that test
recorded 4,746 large target hits and 2,467 new targets (51,038 MiB
cumulative, 6.019 s in allocation calls). These are five-second counters,
not a simultaneous footprint or a sum of stalls on the display thread.
The 512-record stage limit was exhausted before Control Center.
`--stages` reports how many of the actual slowest 1% have records.
It never substitutes faster frames when the slowest ones are missing.
It also shows the stages of the longest down-to-first-completion wait
if that record exists. These durations start at touch-down, excluding
work done earlier. `in_flight` means the swap predated the contact.
On R52 the first notification pull spent 267.65 ms before SwapEnd,
5.84 ms waiting for the GPU and 12.65 ms in transfer. On the drag, the
first frame was already being transferred at touch-down.

R53 was a separate diagnostic boot. In one 5.066 s Control Center window,
2,548 native six-bin passes took 2.096 s on the GPU. Tile loads and stores
accounted for 0.655 s and 0.397 s across the window. The corresponding
5.013 s Notification Center sample had 987 such passes taking 1.496 s,
with 0.414 s of tile loads and 0.242 s of stores across all passes.

R54 allowed the A830 to render directly to memory for native batches
of 6–48 draws with just the first attachment written, the second FP16
attachment masked throughout, no clear, no depth or stencil, no MSAA
and no framebuffer fetch. This used Mesa's normal system-memory path.
The compositor cache now counts its own retired pages when deciding
whether to keep a returned target. At least 1 GiB must still be available
outside the cache to use the larger tier, capped at 416 MiB. The Today
adapter requests reuse of existing widget children during prefetch;
`Today stack reused existing child` checks identity on reappearance.
The optional stage trace now stops after 8,192 records.

R54 failed DSP startup before testing. R55 used the identical binaries
after a cold reboot. On the 38 repeated Today turns after the first,
mean GPU wait rose from 9.25 to 11.54 ms. The stack started disappearing
before the list registered its prefetch. The child reuse marker was absent.
Notification Center made 2,050 new large targets (42,577 MiB, 5.014 s)
over 11 reports, down from 2,467 on R52. The GPU wait still exceeded
15 ms on 170 of 177 recorded slow notification frames.

The first notification pull on R55 completed a frame at 11.05 ms, then
waited 240.05 ms for the next one. On R52 the longest wait was before
the first completion and did not enter 1% Low. Control Center showed a
similar shift. In the R55 Control Center tail, all 12 records were
captured: 65.14 ms on average before SwapEnd and 6.70 ms waiting for
the GPU. `desk-six` after both panels returned 20.13 FPS 1% Low on
three samples. R49's 32.92 was measured before the panels.

R56 restores Mesa's render-path selection and avoids a redundant vertex
binding when the current draw batch already references it. The widget
adapter now checks the disappearance layout before row removal. For
stage attribution R56 records intervals from 12 ms, including one
missed refresh at 120 Hz. R45–R55 recorded intervals from 22 ms.

On R56 the DSP did not start. On R57 the same build completed all four
tests. The drag presented 4,353 frames in 40.000 s. Seven intervals were
at least 50 ms, down from 21 on R55. The worst rolling second still fell
from 81 to 77. Only 43 of the 44 tail intervals had stage records. The
first widget layout reported an existing child and host, status 2, and
no prefetch ticket. The adapter required status 1, so it did not request
reuse. R58 also accepts status 2 inside that stack's disappearance call.

Notification Center on R57 spent 221.01 ms of the 239.99 ms gap before
SwapEnd. On 177 of 180 sampled intervals of 22 ms or longer, GPU wait
exceeded 15 ms. Control Center had no such GPU waits in 76 sampled
intervals. In its slowest 1%, time before SwapEnd averaged 55.30 ms.
The subsequent `desk-six` scored 17.14 FPS 1% Low on three samples.

R58 stopped before measurement after the DSP startup failure. On R59
the same build logged `Today stack kept for reversal during transition`,
reuse of the same child on return and retirement of the prefetched rows.
The drag delivered 4,498 frames in 40.001 s (112.45 FPS) with 45 tail
intervals. The longest gap included 102.66 ms before SwapEnd. The
largest input scheduling delay was 19.00 ms. No transfer failures or
lost swaps were recorded in the seven complete display windows.

The ending Today page again had the large blank widget seen on R48,
not the R57 arrangement. The R48 and R59 preview pixels below the
status area differed by at most one level per RGB channel. For each
one-second turn, take the largest interval starting between 50 ms
before and 100 ms after the turn. Across all 39 turns, 39 reached
40 ms on R48, 39 on R57 and one on R59. The median of the 38 repeat
turns was 70.34, 49.65 and 24.85 ms respectively. The full scores
include the first turn. R59 is a result for the R48 layout only.
At 42% reported charge the helper closed before `desk-48`.

R61 restored the R57 widget arrangement and confirmed child reuse.
The median longest gap on the 38 repeat turns fell from 49.65 ms on
R57 to 25.38 ms. Three of 39 turns reached 40 ms. The first reversal
still took 182.15 ms, with 163.81 ms before SwapEnd. The 40.001 s
drag produced 4,461 confirmed frames (111.52 FPS); the slowest 45
intervals averaged 32.65 ms. `desk-six` after both panels recorded
21.13 FPS 1% Low on three intervals. No swaps were lost in the
complete five-second windows. The first notification pull took
248.43 ms to produce a completion; 228.36 ms of that preceded SwapEnd.
GPU wait exceeded 15 ms in 181 of 185 notification intervals at least
22 ms long. It exceeded 15 ms in none of 82 such Control Center gaps.

R62 tracks the color indices used by the compiled IR3 framebuffer fetch
instructions. The A830 can omit an attachment's tile load only if all
draws mask its writes, no shader fetches it and no clear or resolve uses
it. Indirect or unclassified reads keep both loads. In the 208 compositor
pipelines tested individually, 64 more pipelines qualified than with the
earlier check. A real pass can contain many pipelines. The device confirmed
the FP16 skip with a fetch from target zero; there was no confirmation of a
target-zero skip. Across the ten complete windows of each panel test,
mean GPU wait went from 13.00 to 12.81 ms in Notification Center and
4.77 to 4.42 ms in Control Center. This did not improve the drag tail.
The largest drag gap spent 166.10 ms before SwapEnd. A first notification
completion at 34 ms was followed by a 215.21 ms gap. The subsequent
`desk-six` measured 13.35 FPS 1% Low on three samples.

R63 asked the hidden Home sidebar to prefetch one screen once the
home page settled. The native list reported 36 prefetched cells and
reactivated them on first use. The original drag presented 4,502
frames. The largest gap at the first reversal fell from 190.40 to
99.38 ms, including 74.70 ms before the next SwapEnd. The 38 repeat
turns had a median longest gap of 24.87 ms. The widget arrangement
matched R62. The initial layout still reported no child in the stack.

`desk-48` immediately after that drag produced 2,077 frames over
19.249 s of contact, 20.93 FPS 1% Low (21 samples), 18.93 FPS 0.1%
Low (three samples) and a longest gap of 57.96 ms. Of 48 contacts,
47 had a gap of at least 22 ms. A separate R64 motion trace showed
the longest position update interval starting at the resting page
offset on 22 of 24 outbound and all 24 return gestures. Median intervals
were 28.30 and 44.72 ms respectively. R64 is not a scored run.

R65 intercepted a full hide of the adjacent Home page. It confirmed
prefetch but not reuse. R66 tracks both root lists beyond the initial
visibility callback. It splits each grid into the visible cells and the
remaining prefetched cells, including when the original request shows
the entire page. The allocated set can then stay constant as the page
enters or leaves the viewport. R66 logged both prefetch and reactivation.

| `desk-48` after the drag | 1% Low (samples) | 0.1% Low | Max interval | Max down to first completion | Contact FPS | Contacts with a gap ≥22 ms |
|---|---:|---:|---:|---:|---:|---:|
| R63 | 20.93 (21) | 18.93 | 57.96 ms | 24.76 ms | 107.90 | 47/48 |
| R65 | 20.91 (21) | 17.15 | 59.03 ms | 53.54 ms | 107.14 | 48/48 |
| R66 | 33.22 (22) | 30.18 | 33.14 ms | 55.24 ms | 114.79 | 37/48 |
| R67 | 37.90 (22) | 30.20 | 33.12 ms | 43.83 ms | 115.55 | 28/48 |
| R71 | 35.84 (22) | 24.37 | 56.83 ms | 23.40 ms | 115.11 | 30/48 |
| R78 | 35.71 (22) | 23.94 | 59.05 ms | 39.69 ms | 115.24 | 26/48 |
| R89 | 34.85 (22) | 22.65 | 66.22 ms | 15.52 ms | 114.61 | 27/48 |
| R90 | 36.35 (22) | 22.66 | 66.22 ms | 22.42 ms | 115.11 | 28/48 |
| R100 (radio link down) | 39.61 (22) | 35.78 | 33.10 ms | 59.96 ms | 115.71 | 25/48 |

The R66 tail averaged 14.12 ms before SwapEnd, down from 31.82 ms
on R63. All 24 return swipes still had a gap of at least 22 ms.
R66's drag had 4,494 presentations. Its first two gaps over 50 ms
started 48.76 and 1,000.67 ms after touch-down. On R66 the hidden
Today stack received a request to prepare a child, but there was no
confirmation of an attached child at startup. R65 had no such request.

R67 prepared 19 adjacent-page views before the first drag. It also
retained an existing Home widget child through disappearance and checked
its identity on return. In the `desk-48` tail the time before SwapEnd
fell to 9.20 ms. The drag regressed: the longest interval began 3.68 s
after touch-down and included 141.95 ms before SwapEnd.

R68 and R69 were motion profiles. `dodge: grid` shows the start and
duration in microseconds, the requested state and counts of views before
and after the call. Parent calls include their children. During the R68
drag the second page lost 19 views 39 times. The 38 recreations took a
median 30.01 ms. R69 kept the registered second page in the native
prefetch set while scrolling across the Today boundary. The 19-to-zero
transitions disappeared. Updating Today content still took a median
10.31 ms on entry and 5.99 ms on exit.

The same trace showed 42–52 ms to restore a 12-control page. R69
prefetches up to three previously visible Control Center grids for at
most three seconds each. The two recorded full-page returns on R69
kept all 12 views and took 0.58 and 0.75 ms. The first pull still
created two other pages. R70 recorded 49.90 ms before SwapEnd in the
Control Center tail. Notification Center spent over 15 ms waiting
for the GPU in 191 of 198 intervals of at least 22 ms. Its 11 reports
included 1,972 large allocations (41,185 MiB cumulative, 5.13 s).

R71 repeated the drag with the normal widget arrangement. It presented
4,573 frames in 40.001 s. The worst gap started at 35.80 s with 170.47 ms
before SwapEnd. After `desk-48`, a separate Control Center sequence
was deliberately cancelled after the fifth contact to inspect the
settled connectivity page. That sequence is excluded. The loader's
snapshot is an idle copy and can be stale during continuous motion.

R72 folded initialization of eligible private color textures into the
first full render pass. This lets the GPU clear tiles before drawing
instead of submitting a separate blit and waiting for idle. Earlier
sampling, mapping, copying or creating a view still requires the original
clear. The device reported first-pass clears in both backboardd and
SpringBoard. The drag produced 4,562 frames in 40.001 s. The largest gap
began at 376.58 ms, before the first turn. Both the single capture and
the joined logs produced identical transfer times and stage records
after trimming an exact copy of a later stage spliced into the boot prefix.

The first R72 notification pull took 253.84 ms to produce a frame,
including 240.26 ms before SwapEnd. That delay preceded the first
in-contact interval, so the better 1% Low does not reflect it. Of 185
recorded notification gaps of at least 22 ms, 184 included a GPU wait
over 15 ms. Control Center's first frame took 226.35 ms, including
207.16 ms before SwapEnd. Its 13 slowest intervals averaged 48.76 ms
before SwapEnd. `desk-six` after the panels scored 18.94 FPS 1% Low.

R73 ran both profilers, starting with Control Center. The 23 recorded
returns to its 12-control page retained all 12 views and took a median
0.62 ms. Of the 64 sampled first-pass clear reports across the boot,
61 included a zero clear of just the second target. R74
leaves initialization pending if neither the current clear nor the draw
touches that target. Every subsequent use is checked again.

R74 confirmed deferral on the A830. The drag presented 4,566 frames.
The longest gap started 996.71 ms after touch-down. On the first
notification pull a frame completed at 23 ms, then the next took
240.02 ms. The first Control Center pull showed a similar pattern:
one completion at 2 ms followed by a 215.14 ms gap. The time before
SwapEnd accounted for 215.50 and 196.68 ms of those gaps. R74's joined
Control Center logs matched a complete single capture for all 1,288
presentations and 404 in-contact stage records of 12 ms or longer.
The subsequent `desk-six` recorded 27.87 FPS 1% Low on three samples.

R75 kept both previously loaded Home grids while resting on Today
and restored the hidden neighbor when Home settled after an overlay.
On returning from Today, the 16-view and 19-view updates took 17.03
and 5.93 ms, down from 51.24 and 32.03 ms in the R69 trace. The first
Control Center presentation took 119.20 ms on the main thread. The
module activation walk took 0.74 ms of that. R75 and R76 were diagnostic
boots, excluded from the score tables.

R76 used the widget host's synchronous batch for each existing scene.
Across the 39 later Today entries, median content update time fell from
10.77 to 5.62 ms. The first entry still took 31.12 ms and used no
batches. R77 and R78 both confirmed batching without tracing. The
median longest interval on the 38 repeat turns was 16.58 ms on each,
down from 24.82 ms on R74. The normal-layout R78 drag presented
4,594 frames in 40.001 s, but the worst second fell to 89. The first
turn and startup stalls remain part of the score. R78 also finished
`desk-48` and the separate, unscored Control Center visual check.

In the R79 diagnostic boot, seven hidden Today widgets had no scene.
The native background prewarm call created none. The first entry
still took 28.55 ms to update content. Notification Center spent
67.36 of its initial 91.82 ms of preparation in `viewWillAppear:`.
Control Center's first presentation took 117.83 ms. R80 removes the
ineffective prewarm call.

R80 tests a narrower Gallium framebuffer for the window server.
It keeps both original Metal attachments and their references.
An untouched private FP16 target can stay out of the tile layout
when a clear only names BGRA8 or when the shader and blend state
prove that only BGRA8 is used. A later use of the second attachment
takes the normal framebuffer barrier and rebinds both. The pass then
stays wide until the logical attachments change.

The R80 drag produced 4,598 presentations. Its worst gap began at
6.37 s, including 126.28 ms before SwapEnd. Of the slowest 46 intervals,
45 had complete stage data. During the drag the driver also logged
3,144 lines describing linked shader graphs. These dumps now require
`ANNIBALE_METAL_LOG_VERBOSE=1`.

The R81 GPU profile logged 25,312 full-size six-tile passes with both
targets in Control Center, versus one two-tile pass with one target.
The samples showing primary-only bindings were mostly for smaller
textures. In Notification Center, ten full display windows averaged
13.20 ms of GPU wait. R82 tests the same shader and attachment checks
on already initialized full-size private targets. `--profile-gpu-passes`
adds counts of eligible and physically narrowed native draws.

On R82, 80.37% of 524,288 sampled full-size Control Center draws
used one target. But there were now 23,778 two-tile passes **plus**
5,525 six-tile passes. Mean GPU wait rose from 4.24 to 4.80 ms.
On R84 the driver looks ahead while marking the command buffer's
resources. If a later draw in a continuous run needs the second target,
the first draw or clear starts with both. AIR can still reject any
attempt to narrow the framebuffer at draw time.

The R83 timing boot produced 4,633 presentations during the 40 s drag.
The first reversal took 91.06 ms, 73.03 ms of it before SwapEnd.
Subsequent reversals had a median maximum interval of 16.57 ms.
The final Today layout matched R80, with a light rather than translucent
battery widget, also observed on R79. No shader graph dumps appeared.

The first R83 notification pull completed a frame at 29.55 ms and
then waited 232.91 ms for the next. On R80 the long pause preceded
the first completion. For Control Center the opposite happened.
The R83 six desktop swipes after both panels measured 36.26 FPS
1% Low (three intervals) with a 70.06 ms first wait.

Eleven R83 notification windows recorded 4,994 large target reuses
and 2,095 allocations (43,309 MiB cumulative, 5.44 s in allocation
calls). R84 tests eviction by size when the compositor hits the byte
limit. It prefers to keep one or two large backings in each of seven
size ranges between 8 and 36 MiB. `dodge: target bands` counts hits
and allocations by requested size, with an eighth counter for larger
requests. The 416 MiB ceiling, pressure limits, matching rules and
GPU retirement checks still apply.

R84 recorded no layout widenings through the last sample on either
panel. Control Center ran 26,722 full-size two- or six-tile passes,
down from 29,303 in R82. Mean GPU wait was still 4.93 ms. The
corresponding Notification Center count fell from 13,720 to 10,807;
GPU wait fell from 13.03 to 12.81 ms.

R85 recorded 5,822 large target hits and 1,619 allocations during
Notification Center (33,514 MiB in 4.18 s). On the drag it requested
only the smallest and largest of the seven bands. The pool redirected
91 evictions and allocated 94 large targets, all in the top band.
A 62.49 ms allocation coincided with the 74.47 ms gap at 11.03 s.
The final screenshot showed the large empty widget also seen on R77.

R86 limits the eviction preference to sizes requested in the last two
seconds while at least four bands are active. At idle Home startup,
an already loaded, hidden Control Center can finish pending layout.
On motion-profile boots `dodge: panel` reports call counts and inclusive
microseconds inside presentation. Nested times overlap.

On R86, the clock updated four times during each Notification Center appearance. On the 23 repeats, the median time spent in those calls was 20.86 ms out of 48.12 ms in `viewWillAppear:`. Control Center took a median 25.72 ms to begin presentation. The three status bar initializers together took just 0.42 ms.

R87 used timing only. The drag produced 4,627 presentations and 15 new large display targets with zero redirected evictions. The first reversal included 68.17 ms before SwapEnd. The six swipes after both panels scored 22.65 FPS 1% Low on three intervals.

R96 created the two single-module pages in 15.57 and 45.16 ms during
the first Control Center pull. R97 prepared both offscreen. The first
activation then visited 14 modules including the two prefetched ones.
The child appearance traversal took 57.98 ms. In the 23 repeat openings
the median header mode change took 9.50 ms during 25.37 ms of presentation
setup. Notification Center ran two clock layouts totaling a median
10.48 ms inside four clock updates (20.29 ms).

R98 completed 15 frames in the first Control Center pull vs four on R95,
but first completion went from 221.03 to 288.09 ms. The six swipes
after both panels scored 36.25 FPS. The two launch prefetches were
removed after this comparison. R99 stopped before any contact when the
ADSP failed to start. R100 had a different workload: the radio PCIe link
stayed down. Both Wi-Fi and Bluetooth displayed as off in a separate
unscored visual check. Its drag had 19 long gaps near even-second
reversals from 2 through 38 s. Keep it separate from normal radio boots.

#### GPU time by renderer

The R86 diagnostic boot added `gpu_log=1 gpu_tl=1` to motion and GPU pass profiling. Match each `tl: Q` fence to `tl: R` by context and timestamp and convert the GPU counter to the display clock using `tl: R clock`. All 9,058 submissions in the notification sequence matched. The dynamic wallpaper made 2,845 submissions, averaging 8.91 ms of GPU execution each. The compositor made 5,989 at 3.36 ms each.

In the 175 sampled notification intervals between 22 and 50 ms the presenter waited an average 22.16 ms for the GPU. Wallpaper execution overlapped 16.11 ms of that wait and the compositor 6.04 ms. In Control Center, 13,632 submissions matched and none came from the wallpaper.

Six of the eight recorded wallpaper fragment pipelines use three scalar `fast_acos` and two `fast_asin` calls each. R88 reduces these float32 operations to an argument in [0, 0.5] before polynomial evaluation. The [host check](tools/test_dodge_air_angles.c) compares the same operations with double-precision libm and checks both signed zeros, endpoints and invalid inputs. It measures arithmetic error on the host; device performance needs a separate run.

The Windows and macOS host checks found at most two ULP of error for the sine inverse and one for cosine. R88 also traced the wallpaper passes. In intervals with no GPU frequency changes, the 11-large-buffer jobs at 1,100 MHz averaged 8.74 ms vs 8.71 ms in R86. At 1,050 MHz the means were 9.08 vs 9.05 ms. No speedup was established.

All 33 sampled wallpaper draws requested front-face culling with clockwise winding. The encoder discarded both settings. R90 passes them to the [rasterizer](userland/dodge_air_faces.inc) for triangles and triangle strips. The [host test](tools/test_dodge_air_faces.c) covers combinations with scissoring, reuse, allocation failure and unbinding before destruction. R89 supplies the visual reference: after the two scored gestures, a separate notification sequence stopped after the fifth contact to capture a settled frame.

On R90, 99.9998% of RGB channel values in rows 980–3019 of the settled 1440 × 3168 wallpaper differed by at most one level from R89. The largest difference was two. The clock itself showed different times. In the R91 diagnostic boot, comparable wallpaper submissions averaged 7.65 ms at 1,100 MHz and 7.99 ms at 1,050 MHz. R92 recorded 4,584 presentations on the drag and a 40.29 FPS 1% Low on the six desktop swipes after both panels. The 13 slowest Control Center intervals averaged 64.35 ms before SwapEnd.

`python tools/driver_profile.py LOG [--next NEXT_LOG]` reports the visible
driver call windows, extra IR3 compile work (including rejected schedules),
512-draw mesh groups and native framebuffer counts. It keeps the first 32
poster samples apart from periodic samples. These compiler estimates have
no GPU timestamps. Use `motion_profile.py` for actual execution and
surface history during gestures. Overlapping calls are not additive.

For matching runs, `python tools/paired_motion.py SCENE BEFORE_LOG BEFORE_SEQUENCE AFTER_LOG AFTER_SEQUENCE`
compares the same contact ordinals. The first pull, later pulls and both
dismissal groups stay separate, as do movement, a switcher hold and the
post-release tail. Missing pairs are counted. `median_change` is the median
of the paired differences. Verify the starting layout and destination
visually; a command name cannot establish either.

#### Frame stages and longer tests

`--stages` shows logged long intervals with recent input.
`before_swap_us` is the time from the previous completed transfer until
the next SwapEnd request, or zero if the request came earlier. Queue,
GPU wait, launch and transfer can overlap the previous frame. The
`inside interval` line excludes that overlap so its phase means add up
to the mean interval of the captured tail, up to rounding. Add
`--motion-profile` for a separate diagnostic run. This enables SpringBoard
scroll samples and up to 160 main-thread samples during slow touch events.

For the endurance check, `glide-600` follows the original drag for
600 seconds without lifting. Start with at least 601 seconds left in
the helper window. `done` cancels it at the next half-second check and
releases the contact. Save overlapping logs through the release and
completion marker. `gesture_timing.py FIRST_LOG glide-600 SEQUENCE
--next SECOND_LOG …` checks the duration and input timing, then tests
the unrounded 1% Low and the minimum rolling second against 110.
A pass covers this drag only. The 40 s runs are not endurance results.
The host [endurance intake](tools/endurance_capture.py) also checks battery
sample progression and rejects an interrupted helper or a broken snapshot
join. Minute reports count a gap in the minute in which it ends; the
rolling-second check still spans minute boundaries.

For the longer tests, use the first five complete `pages` windows and
the first six `glide` windows. Start on the first home page each time.
These measurements include pauses. All rows below had zero failed
direct transfers.

| Trial | Pages FPS | Pauses ≥90 ms | Glide FPS | Pauses ≥90 ms |
|---|---:|---:|---:|---:|
| R34 | 112.09 | 0 | 96.59 | 30 |
| R38 | 82.72 | 18 | 34.19 | 30 |
| R42 | 113.04 | 0 | 98.29 | 30 |
| R43 | 112.83 | 0 | 97.46 | 31 |
| R44 | — | — | 97.76 | 31 |
| R46 | — | — | 98.56 | 30 |
| R47 | — | — | 100.45 | 30 |
| R48 | — | — | 107.53 | 0 |
| R49 | 112.95 | 0 | 109.83 | 0 |
| R52 | — | — | 108.43 | 0 |
| R55 | — | — | 105.94 | 0 |
| R57 | — | — | 109.59 | 0 |
| R59 (R48 layout) | — | — | 112.91 | 0 |
| R61 | — | — | 112.17 | 0 |
| R62 | — | — | 113.07 | 0 |
| R63 | — | — | 112.59 | 1 |
| R65 (R48 layout) | — | — | 111.56 | 1 |
| R66 | — | — | 113.02 | 0 |
| R67 | — | — | 112.85 | 0 |
| R70 (R48 layout) | — | — | 114.20 | 1 |
| R71 | — | — | 115.59 | 0 |
| R72 | — | — | 114.76 | 0 |
| R74 | — | — | 114.67 | 0 |
| R77 (R48 layout) | — | — | 115.94 | 0 |
| R78 | — | — | 114.84 | 1 |
| R80 | — | — | 115.38 | 1 |
| R83 | — | — | 116.40 | 0 |
| R85 (R48 layout) | — | — | 114.28 | 0 |
| R87 | — | — | 116.33 | 0 |
| R89 | — | — | 115.03 | 0 |
| R90 (R48 layout) | — | — | 115.08 | 0 |
| R92 | — | — | 114.64 | 2 |
| R95 | — | — | 115.33 | 1 |
| R98 | — | — | 116.61 | 0 |
| R100 (radio link down) | — | — | 109.78 | 14 |
| R102 | — | — | 117.04 | 0 |

The extra backboardd console output fell from 1,034 lines during the
R42 drag to zero on R43, but the pauses remained. On R44 the full 40 s
drag contained 39 intervals of at least 90 ms. All 39 coincided with
the home screen crossing from 360 to 356 points toward Today View.
SpringBoard took a median 115.74 ms between those two position updates.
The longest backboardd fence wait reported during the test was 14.31 ms.
`glide-inner` moves the reversal 53.5 points away from that boundary
after a 112 ms lead-in. Treat it as a separate workload.

R45 presented 4,717 frames in 40.113 s (117.59 FPS) on `glide-inner`.
The first six full windows reached 118.11 FPS with no pauses. The
original R45 drag lost its start marker to log rollover. On R46 the
original path produced 3,936 frames in 40.000 s (98.40 FPS). Its 39
long gaps took 4.752 s, including 3.942 s waiting for the next SwapEnd.
The median GPU wait on those frames was 9.74 ms.

R45 main-thread samples during these reversals included Today View
row updates, icon insertion and widget controller creation. The
[Today adapter](userland/dodge_today.inc) leaves the visible set empty
and asks SpringBoard to keep the last cells prefetched for 1.4 s after
leaving the home sidebar. R47 and R48 both reached cleanup without
a confirmed prefetch. R48 had a different widget layout, including a
large blank widget. Its full drag still had 40 intervals of at least
50 ms, including one over 90 ms.

R49 tracked the list outside the controller's own callbacks. SpringBoard
reported 36 visible cells before removal, a successful prefetch, reactivation
on return and eviction after the page was left. The final Today View showed
the same arrangement as R47. The full 40.001 s drag presented 4,358 frames
(108.95 FPS), with 22 intervals of at least 50 ms. Two reached 90 ms:
91.03 ms and 173.82 ms, both in the first 1.2 s. The six interior windows
above exclude that startup period. On the 25.064 s page test 2,732 of
2,831 intervals were under 10 ms. Neither test lost a swap.

The table below uses actual in-contact intervals, followed by the
whole-contact rate in parentheses. Only the whole-contact rate includes
the wait from touch-down to the first completion.
Each set started and ended on the first home page. R45 used motion
profiling and a 171-pipeline seed. The scored runs from R46 onward used
208 pipelines with frame timing only. Repeats use the same panels in the same boot.

| Trial | Six desktop swipes | Control Center | Notification Center |
|---|---:|---:|---:|
| R45 | 111.47 (111.42) | 70.35 (63.53) | 63.97 (54.26) |
| R46 | — | 77.67 (60.66) | — |
| R47 first pass | 114.35 (112.53) | 73.93 (66.37) | 58.67 (56.74) |
| R47 repeat | — | 80.82 (74.25) | 65.32 (57.46) |
| R48 | 115.20 (112.99) | — | — |
| R49 first pass | 113.07 (111.79) | 71.68 (66.36) | 62.81 (53.55) |
| R49 repeat | — | 75.54 (74.90) | 61.81 (57.82) |

The R46 test helper exited during the notification run. The R47 repeat
had 34 in-contact notification intervals of 22 ms or more with timing
records. On 33 of those frames the presenter waited over 15 ms for
the GPU. On R49 it still waited that long on 35 of 36 slow frames,
with a median GPU wait of 23.34 ms across the 36. The larger pool did
not improve the repeated notification interval rate. This is a different
bottleneck from crossing into Today View.

For reference, [K90's December 9 measurements](https://github.com/iola1999/hackios-redmi-k90-annibale/blob/e5583d305f5ac723df5d60fedc8b79508cd31ac6/docs/analysis/2026-12-09-ui-gestures-120hz-baseline.md)
use panel tick deltas and movement records. The OnePlus panel stops its
transfer counter between updates. Use elapsed time here. [NX789J](https://github.com/GIT-LINCC/nx789j-hakios-ios26/tree/2399474bf91ca7bde0b535b628e609440dfd3cf6)
reports Geekbench GPU results; the UI tests do not produce a compute score.

### Idle power and the native display profile

On R30 one CPU cluster stayed at 2.4 GHz for entire 30-second windows
after the display blanked. The PJZ110 governor now limits both clusters
to levels at or below 1.41 GHz after one second with the screen off and
no swaps or touch, or six seconds without display activity if the power
callback is absent. SpringBoard also refreshes a stationary home screen
about ten times per second. R33 applies the idle ceiling after two seconds
at that slow cadence. A touch, power-on or burst of frames ends the limit.
The thermal limit still applies. Check `dodge: panel idle` and the two
`cpufreq: domain` histograms after screen-off and after wake.
R31 held 1,363 and 1,401 MHz through four complete screen-off windows.
After wake the clusters reached 2,400 and 2,438 MHz. On this PC's USB
port the median reported discharge current for the first 20 samples
after blanking fell from 300 mA (R30) to 88 mA (R31). R32 measured
92 mA and woke back to the first home page. These are short measurements
on USB, not estimates of battery life.

With the home screen still **on** at roughly 10 FPS after the page test,
the median discharge current was 335 mA on R32 and 156.5 mA on R34.
Both samples use readings 3 through 12 after the completion marker.
Battery temperatures differed (37.7–38.0 °C and 33.3–33.7 °C respectively).

Build `macos-only` with Wi-Fi enabled. Use the matching kernel and graphics
artifacts together. Keep board files, cache records and the generated helper
under `local/`. For the PJZ110 5D0D / Sun v2 / bin 232 unit:

```text
python tools/build_images.py --target helper --ipsw-dir IPSW_DIR --userland-dist GRAPHICS_DIR --xnu-userland SOURCE_DIR --gpu-firmware GPU_DIR --camera-bridge --radio-firmware RADIO_DIR --out-dir local/images/dodge
python tools/ramboot.py build-payload --profile adaptive-display --ram-gib 16 --display-buffering double --adaptive-refresh --direct-display --gpu-max-mhz 1100 --camera-id --radio-mac LOCAL_UNICAST_MAC --kernel KERNEL --helper-apfs local/images/dodge/root26.apfs --out local/images/dodge/oneplus-13.bin
```

Adaptive refresh requests `dl_max=1` for SpringBoard animations. After a
successful AA569 test, `--direct-display` checks the existing nonsecure
display route and a private, read-only mapping of the boot picture. The
[display mapper](kernel/files/iokit/Kernel/DodgeScanout.inc) can map up to
three compositor buffers at their actual pitches (5760 or 5888 bytes).
These windows map existing pages. They do not expand the 43 MiB splash
region or force iOS to allocate three surfaces. Incompatible handoffs and
multilayer swaps use the R14 copy path. The [retirement thread](kernel/files/iokit/Kernel/DodgeRetirement.inc)
checks both source addresses, both pitches, the transfer counter and link
idle before releasing each direct frame. `dodge: direct` counts confirmed
presentations by source generation. Separate submissions can contain
identical pixels. USB screenshots reflect the last idle copy during motion.

On R47 a five-second Notification Center window had 275 new large
compositor targets and 279 byte-limit evictions across GPU clients.
R49 increases the compositor pool limit from 160 to 256 MiB in 16 MiB
steps as available memory rises from 1,024 to 1,216 MiB. Below 1 GiB
the existing 96, 48 and 0 MiB limits still apply. The pool only accepts
retired buffers belonging to the same client. `dodge: target churn`
reports cumulative allocation volume and time within each GPU window.

Metal coalesces duplicate resource marks per commit and waits for a retained output fence
only on deferred compositor work. R60 gives the driver's widget and
wallpaper completion workers user-initiated priority, one tier below
SpringBoard and backboardd. Per-work statistics, startup pipeline dumps
and diagnostic texture readbacks require `ANNIBALE_METAL_LOG_VERBOSE=1`.
The one-second timing summaries and stall checks remain active.

#### Reusing Metal pipeline inputs

To reuse pipeline inputs with
RAM-backed `/private/var`, run `python tools/ramboot.py collect-pipelines
--out-dir local/return-01` after an ordinary `returned` result. This saves the final
log before requesting and validating the `ANNHARV1` payload. Pass
`--pipeline-cache local/return-01/backboardd.harvest` to the next helper build. A cold reset
loses uncollected records. This uses the recording channel, not a data
partition. The first boot starts cold.

For a separate training run, build the helper with `--gesture-test
--collect-ui-pipelines`. The cache job looks for complete records every
60 seconds. Once all four renderers have records, `dodge: staged UI
pipelines` reports counts for backboardd, SpringBoard, WidgetRenderer_Default
and MercuryPosterExtension, in that order. The `DODGEUI1` packet fits the
same 16 MiB outbox and contains four native caches. `collect-pipelines`
saves it as `dodge-ui.harvest`. Use `--pipeline-cache
local/return-01/dodge-ui.harvest` without the collection flag for timing.
The builder validates all four streams before seeding each process's own
file. The driver still compiles unrecognized keys on demand. Keep these
device-specific shader inputs under `local/`.

The R60 training boot used the normal Today layout. The first packet
contained 208 / 108 / 13 / 8 records. After the drag and both panels it
contained 208 / 122 / 73 / 8 (411 total, 5,626,153 bytes). WidgetRenderer
built 60 new pipelines during the drag, taking 133.49 ms in aggregate.
SpringBoard built seven in 57.01 ms. These times can overlap. The
diagnostic texture readbacks observed 48 times during each of the
R52, R55, R57 and R59 drags were absent. This was a cache collection
run, excluded from the score table.

R61 starts replay at the most recently added records in SpringBoard
and WidgetRenderer. If a foreground request is building a pipeline, the
replay worker moves to the next one. It checks the original module and
graph keys before reuse. Other clients keep the native order. When
booting with a four-client packet, the periodic exporter runs only if
`--collect-ui-pipelines` was also requested.
On R61 the compositor replayed 206 entries and found two already
cached; SpringBoard replayed 14 and found 108; WidgetRenderer replayed
72 and found one. The wallpaper extension found all eight cached. No
new render pipeline builds were recorded in SpringBoard or WidgetRenderer
during the drag.

R93 captured 12 SpringBoard main-thread samples in synchronous Metal function specialization during the first drag. Function specialization happens before the driver looks up the render pipeline. To record the native lookup and result digests, use `--record-air-variants` with `--gesture-test` and the four-client `--pipeline-cache`. Save the overlapping logs locally. This training boot is excluded from scores.

For replay, pass the same UI packet and `--air-variant-log LOG` once per
capture from that training boot. Include the capture after the first
release: this is when the helper reports the first down timestamp.
The builder prefers requests starting at or after that timestamp and
ranks each group by the longest observed wait. It matches stage, length
and SHA-256 to shader bytes in the verified SpringBoard seed and puts
up to 36 functions (2 MiB total) into the helper for Metal's v2 cache.
Keep the logs and cache private. Unmapped requests use the native compiler.

On R94, ranking by cost alone would have selected 32 startup functions
and only four of the 20 requested during gestures. R95 included all
15 from the drag (267.50 ms of aggregate native calls) and five from
Notification Center (62.03 ms). The 36 files totaled 281,776 bytes.
SpringBoard reached the 32nd file read during the drag. The final six
desktop swipes scored 25.89 FPS 1% Low versus 40.29 on R92. On the
first Control Center pull, R92 had a 165.46 ms gap after a first
completion at 39.30 ms. R95 waited 221.03 ms for the first completion,
outside the interval score.

The R96 motion profile sampled zero synchronous Metal specialization
waits in 29 slow main-thread samples on the drag, down from 13 on R94.
The first Today View activation took 28.79 ms. A separate 149.01 ms
gap at 3.09 s included 129.49 ms before the next swap. Five samples
during that gap showed SpringBoard waiting in QuartzCore.

#### Compositor function replay

The first Control Center pull can stall across release. In
`motion_profile.py`, see `pull_end.across_lift` and the second pull's
`pull_end.longest_from_320ms`. `before_swap_commits` covers only the
part before the next display request. The last three compositor command
sizes are context ending at the confirmed source fence. `paired_motion.py`
keeps the first, second and remaining openings separate in `pull_order`.

1. Use the same graphics build for recording and replay, for example
   [#142](https://github.com/EriDeLee/hackios-oneplus-13/actions/runs/50481803927).
   In #140 the completed record lost its
   identifier, so the host rejects those logs. For a separate diagnostic
   run, enable `--profile-gpu-passes` in the
   helper and `--motion-profile` at boot. Include the first two openings.
   `recordings[].functions` reports synchronous native function calls on
   the recording thread. `keyed_us` is included in `native_us`.
   `before_swap_functions` counts the union of captured call intervals
   before the display request; a missing record leaves that cost unknown.
2. Use `--compositor-air-log LOG` for each private snapshot from that run,
   with the four-client `--pipeline-cache`, matching `--ir3-seed` and
   `--gesture-test`. Only successful calls lasting at least 1 ms after
   the first down and matching a complete recording qualify. The helper
   stores up to 128 mappings to at most 1 MiB of existing shader bodies.
3. For #142, compare the same indexed helper with and without
   `--no-compositor-air`. The helper must contain both compatible Metal
   entry points. The runtime checks the seed, pipeline keys, stages,
   sizes, digests and function names before publishing the complete
   table. Check the ready and hit counts before comparing stalls. On
   [#141](https://github.com/EriDeLee/hackios-oneplus-13/actions/runs/49717075195),
   use `--perf-trial compositor-air` for replay and omit it for the control.

#### Adreno shader cache

R98 still logged 71 camera-service render pipeline builds during the
drag, totaling 1.30 s of build calls. These calls can overlap other work.
The four UI caches contain pipeline inputs. Mesa's compiled Adreno
shaders normally disappear with the writable RAM disk on reboot.

For a training boot, add `--collect-ir3` and `--gesture-test` to the
helper build with the four-client `--pipeline-cache`. The existing cache
exporter stages up to 4,096 complete entries (12 MiB) from the AIR
library's own cache directory. Use `collect-pipelines` on an orderly
return to save `dodge.ir3`. Keep this file private. The collection run
is excluded from scores.

For replay use `--ir3-seed PATH` with the same AIR build and UI packet.
The [builder](tools/ir3_cache.py) checks the library UUID, driver identity,
GPU, record boundaries, CRCs, decompressed sizes and index collisions.
It constructs a read-only Mesa Fossilize pair for backboardd, SpringBoard,
iconservicesagent and cameracaptured. Mesa still checks each requested
key and uses its usual writable cache on a miss.

For camera v3 or compositor diagnostics with the R142 cache, use
`--userland-dist GRAPHICS_141 --warm-air-dir GRAPHICS_134 --ir3-seed R142_IR3`
with the usual gesture helper and four-client packet. The builder checks
both Metal binaries as a pair (#138, #140 or #141) and selects the original
signed AIR library from #134. The cache still has to match that library.
Use #141's own AIR and fresh training for `late-fp16` or `poster-five`.

For `poster-five`, train the baseline and trial separately with the same
new AIR library. Use `--ir3-seed BASE --ir3-paired-seed TRIAL` to package
one shared read-only cache for both timed runs. The two exports must
overlap and each must contribute entries. A conflicting key, different
binary for the same key, or combined size over the export limits stops
the build. Confirm that both sets contain the expected poster variants
before comparing GPU times. An older library's cache cannot warm a new UUID.

R101 exported 682 entries (1,337,016 bytes). On R102 the last reported
hit/store counters were 192/0 each for backboardd and SpringBoard and
320/0 each for iconservicesagent and cameracaptured. R104 repeated those
counters. The drag had zero logged IR3 waits on both boots, versus 71
on R98. Camera pipeline builds during the drag varied from one on R102
to 78 on R104, even with the same driver cache.

R102 recorded 4,648 presentations over 40.000 s and 27.58 FPS 1% Low
on the six desktop swipes after the panels. The longest drag gap began
0.765 s after contact and included 152.32 ms before SwapEnd. R103 was
excluded before gestures. R104 used the large blank widget layout.
The motion trace showed 20 Today grid removals and 20 rebuilds, with
a median rebuild time of 46.50 ms. Some reversals produced two pairs
of show/hide transitions less than 60 ms apart.

The wallpaper and widget renderers run as extensions. On R102, the
wallpaper logged seven IR3 waits totaling 209.3 ms. The Metal adapter
opts both extensions into the native read-only cache when the helper
contains both files. In a motion profile, `dodge: rows` reports the
requested, prior and resulting visible and prefetched cell counts.

R105 confirmed both extension paths. The last reported hit/store counts
were 64/0 for WidgetRenderer and 8/0 for the wallpaper. Neither logged
an IR3 wait. This was a diagnostic boot with seven Today widgets.
All 128 row samples described the same hidden set of 36 cells. The last
was 834 ms into the drag, before the first reversal. The trace now counts
unchanged requests between transitions and reserves 32 slots for drops
in the number of displayed views. `path` names the decision, `next` the
resulting prefetch ownership and `quiet` the number of omitted calls.

The same first reversal sampled SpringBoard walking the texture cache
in `fd6_sampler_view_update`. The [view index](userland/dodge_view_index.inc)
counts references under Mesa's screen lock. An unused view needs no
walk. For a single reference, the driver checks the current table slot
and full view ID before removal. A stale hint, multiple references or
an out-of-range ID uses Mesa's original walk. The [host test](tools/test_dodge_view_index.cpp)
compares the lookup with a full walk across 262,144 mixed operations.
`--collect-ir3` enables counters for SpringBoard and backboardd. Record
a new private seed whenever the AIR library UUID changes.

R107 collected 684 IR3 entries for graphics #94. The last sampler counters
showed 72.50% of SpringBoard and 82.22% of backboardd invalidations avoided
a table walk. Both R107 and R110 captured 40 reveals and 40 holds with no
lost Today views. R106 and R108 had matching settled layouts. The 20 drag
intervals over 50 ms on R106 fell to one on R108, but the 16–17 ms count
rose from 113 to 187. The last six desktop swipes scored 24.19 and 36.21.

R109 and R110 used the diagnostic kernel #95. The source fence matched for
all 1,287 sampled intervals of at least 12 ms. In Notification Center 1,200
compositor submissions queued behind wallpaper work. The 32-fence history
showed a direct prior use of the same surface in 102, no direct match in
1,074, and incomplete history in 24. A missing match cannot rule out an
indirect dependency. Control Center showed no such wallpaper overlap.
On 23 repeat pulls the first compositor submit took a median 69.22 ms
from touch-down; the second transfer completed at 92.35 ms.

The [tile experiment](https://github.com/EriDeLee/hackios-oneplus-13/commit/743d5212cf979c8c2bae5faf404aa16a6a94f30a)
left all tiles in place through 36,864 native-sized batches on R111 and
45,056 on R112. R112's display probe put all 14,250 sampled command buffers
in the over-90%-height bucket. The per-draw checks were removed. Both
boots were diagnostics. R111 had the four-view Today layout.

In each of R107 and R111, 620 of 684 stored shader records reported the
16-wave ceiling. The [IR3 budget](userland/dodge_ir3_budget.h) limits
extra register allocation for low-pressure A830 vertex and fragment
programs using the register and branch-stack bounds. The [host test](tools/test_dodge_ir3_budget.c)
checks that the budget covers the program's actual register demand.
This heuristic does not change compute limits or force hardware occupancy.

`RADIO_DIR` holds 35 files from the same CPH2653 `.402` release:

* `modem`: `image/tmel_peach_20.elf`, plus `amss20.bin`, `phy_ucode20.elf`,
  `aux_ucode20.elf` and `qdss_trace_config_v2.cfg` under `image/peach`.
* `odm`: `etc/wifi/peach/bdwlan.elf` and `etc/wifi/peach/regdb.bin`.
* `bluetooth`: `image/gngbtfw20.mbn`, `image/gngbtfw20.ver` and the
  26 `image/gngbtnv20.*` variants. Use the original basenames.

The helper verifies this set by digest. The kernel requires a cold RC0,
`17cb:110e`, a 32 KiB second aperture after BAR0 assignment and the loader's
128 MiB DMA allocation. The Ganges path verifies the UART ROM and board ID
before selecting firmware and handing H4 to iOS. Check `dodge: Peach`,
`dodge: Ganges`, radio registration, an actual DHCP lease and a Bluetooth
audio route separately. See the [OnePlus port](https://github.com/wuxianlin/hakios_devices_dodge/tree/a13be6f)
for the BAR order and copy-engine sizes, and [Peach bring-up](https://github.com/Cube-Oakley/omarchy-mobile/tree/main/devices/oneplus13)
for Ganges ELF and TME-Lite protocol references.

The kernel derives a Bluetooth address from `--radio-mac` by flipping its
last bit and publishes it in the device tree. For the clock, `--boot-utc`
accepts Unix seconds at the expected XNU start time. Include the USB
transfer time when preparing the payload.

R26 brought both MHI channels up and found the WLAN firmware service on
node 7, port 1. Its first host capability message failed locally with
`EINVAL`. R27 supplied both 64-bit fields for each entry of the address
range array, received the target identity and loaded the regulatory, board,
PHY and AUX files. That boot timed out before firmware initialization
completed. R28 sent the 6,241-byte stock QDSS configuration in two
messages. WLFW reported `0x38`, the station registered and iOS displayed
the real `en0` interface as disconnected. About 15 seconds after `0x38`
the firmware reported `SYS_ERR` and entered its crash handler.

R29 requested a UMAC wake after registration and removed the inherited
radio-kill pin setting. The firmware acknowledged the wake immediately.
The first limited scan timed out. The next full scan returned 11 access
points in 5.16 s, later scans reported up to 15, and iOS displayed the
network list. R30 reproduced the list, with 8 then 12 access points on
successive full scans. The firmware rejected two country updates.
On R34 the first limited scan timed out. The following two full scans
reported six and seven access points and Settings showed a network list.
An open-network join failed with error 45 (`ENOTSUP`) before association.

### Wi-Fi association trial

R35 adds open networks and WPA2 Enterprise to the WPA2 Personal path.
Use Settings to select a network. For an open hotspot, check for a DHCP
lease and the iOS captive login sheet. For enterprise Wi-Fi, enter the
account in the iOS prompt. The [station adapter](tools/patch_dodge_wifi.py)
passes EAP to the system `eapolclient`. Until the four-way handshake and
key installation finish, only authentication traffic can pass. Both
WPA2 modes require CCMP and an AP that permits unprotected management
frames.

`dodge: Peach matched` identifies the selected mode. For enterprise,
`802.1X control port active` means the radio has associated;
`native 802.1X result 0` means the driver has authorized data traffic.
Check the lease and load a web page before reporting Internet access.
On R35 and R36 the AP accepted both modes at 5785 MHz. The open network
exchanged frames, but Settings showed a link-local `169.254` address and
no captive login sheet on R36. Both enterprise attempts ended with
`ECANCELED` (89) before key installation. On R35 the transmit queue
accepted three more frames (54 bytes), but the station's send count
stayed at 46.

R37 uses the same local address for the early `en0` interface and the
station. It also removes two surplus bytes from the native Wi-Fi frame.
For `en0 DHCP`, look for TX 1 (discover), RX 2 (offer), TX 3 (request)
and RX 5 (acknowledgment). Confirm the address and router in Settings.
`en0 EAP TX` records the driver's result after it takes a queued frame.

In one R36 log, 94-channel sweeps took a median 5.138 s before association
(5 samples) and 9.833 s while connected (8 samples). Four consecutive
sweeps after authentication ended took 20.53 s. R38 limits discovery to
the 2.4 and 5 GHz bands the station can join. It visits non-radar channels
first, reuses recent results and lets a pending join interrupt a scan.
During the first six seconds of a connection, Settings can use cached
results while the radio stays on the AP's channel for DHCP. Directed,
timed and passive requests still go to firmware. The [offline tests](tools/test_dodge_wifi.c)
cover scan scheduling, frame routing, DHCP stages and native EAP handoff.
On R38 the firmware address differed from the one used to publish `en0`.
Three 24-channel list scans took 1.985, 1.971 and 1.972 seconds.
On R42 the open network returned a DHCP offer and acknowledgment.
iOS opened the captive portal in WebSheet. Internet access after login
and successful enterprise authentication still need verification.

#### Peach split-band lists

R38 and R42 show Settings asking for the 11 enabled 2.4 GHz channels and
then all 24 enabled 5 GHz channels. The 24-channel request took 1.97–1.99 s.
The original fast path recognized only an empty channel list. The
[scan policy](kernel/files/bsd/dev/dodge/dodge_scan.h) now checks coverage
against the current enabled band, so duplicate or missing channels cannot
turn a subset into a full sweep. A first populated list can defer radar and
listen-only 5 GHz channels until after the first response. If the fast pass finds no
recent 5 GHz results while disconnected, it covers the deferred channels
before reporting completion. The radio keeps its normal passive dwell.

`dodge: Peach list eligible` reports selected and deferred counts. A
fallback is a second firmware pass within the original request. Compare
the total `a scan for the kernel` time, not just the first pass. The
`Peach association work` duration ends before native enterprise login.
`802.1X wait ended` distinguishes a leave, replacement, power change,
lost link, timeout and native result. A native result still requires
successful authorization and DHCP.

On R119 ([kernel #99](https://github.com/EriDeLee/hackios-oneplus-13/actions/runs/49456769934)),
the first 5 GHz request visited 9 of 24 channels in 280 ms and reported
4 access points. The next visited all 24 in 1,978 ms and the third used
9 fresh visits in 281 ms. Both reported 9 access points across the cache.
This speeds up the first list and warm refreshes; a full sweep still
takes about two seconds. Times are driver request durations, not tap-to-UI
latencies. Settings opened the Wi-Fi and Bluetooth panes. While Bluetooth
discovery animated, USB showed the previous idle frame; the last frame
on loader return confirmed the Bluetooth pane.

On R34, R35, R38, R42 and R119 the first 2.4 GHz sweep ended with a
driver abort after 142–160 ms. Firmware also reported a failed country
update on each of those boots. An initial full-band 2.4 GHz list can
now retry once after an early abort while disconnected, using the
currently enabled channels. A pending connection request takes priority.

R120 ([kernel #100](https://github.com/EriDeLee/hackios-oneplus-13/actions/runs/49462067369))
retried after 149 ms and completed the first 2.4 GHz request in 988 ms.
That pass received no frames. A subsequent refresh saw one 2.4 GHz
access point. The three 5 GHz requests took 291, 1,986 and 277 ms.

[Kernel #101](https://github.com/EriDeLee/hackios-oneplus-13/actions/runs/49464400092)
uses the stock active dwell for the single cold retry
if the interrupted pass heard nothing on 2.4 GHz. After a populated
5 GHz fast list the same station worker can finish the deferred channels
while disconnected. It checks for other work before starting and during
the scan. `Peach list remainder result` reports this time separately.
The next request can publish the additional observations. The first list
stays stable while Settings reads it, with one completion per request.

R121 exercised both paths. The cold 2.4 GHz pass aborted at 148 ms,
then retried with a 50 ms active dwell. The request completed in 854 ms
with one 2.4 GHz access point in the cache. The three 5 GHz requests took
290, 278 and 277 ms. The station completed the remaining 15 channels in
1,831 ms after publishing the first list. The second request on R120
had taken 1,986 ms. This comparison covers discovery only; association,
enterprise login and Internet access require separate checks.

### Battery on the RAM profile

For `.402` put the 54 `adsp` and `adsp_dtb` files (`.mdt` and `.bNN`)
from the stock modem image into a private directory. Add `--dsp-firmware
DIRECTORY` to the **system** build. Use `--battery-dsp` with the 16 GiB
profile. The kernel uses the [OnePlus PMIC GLINK driver](https://github.com/wuxianlin/hakios_devices_dodge/tree/a13be6f/drivers/power)
to request readings after 20 seconds. It leaves charger settings to the
firmware. Look for `op13-battery: live sample` and `AnnibaleBattery:`.

R22 read 91 samples during the trial. The charge indicator in the status
bar reflects cable presence. Look at `status` and current for battery
flow: the phone reported discharge (`status=2`) on the test PC's USB port.

After `oem stop`, expect `returned-held` if the DSP transport started.
Save the staged final log before issuing a normal `reboot`. This state
reserves the DSP's memory until cold reset. `collect-pipelines` requires
an ordinary return, so use a previously verified cache for a held boot.

### Stereo playback trial

Add `--speaker-profile PATH_TO_ACF` to the helper build and `--speakers`
to the `--battery-dsp` profile. Use `firmware/aw882xx_acf.bin` from the same
stock ODM as the camera modules. The Awinic driver comes from the
[common tree](https://github.com/oosexgang/hakios-xnu-kernel/blob/63fc2b4633bac3af8e57dadab9f5a8d4cb940438/drivers/audio/hakios.speaker.c)
with the [OnePlus changes](https://github.com/wuxianlin/hakios_devices_dodge/blob/a13be6fe2fc40fbb902229fea040fef010f9b9d7/patches/kernel-common.patch).
The driver shares the battery's GLINK session and maps a separate read-only
PCM buffer for LPASS. It requires an acknowledged silent period before
configuring the two amplifiers. On R25 both chips returned ID `0x2308`
and reported clock lock. With an active iOS playback session the mixer
delivered 2.02 s of non-silent audio. Both amplifiers entered playback
and returned to standby. The final count was 818 completed periods out
of 818 submitted, including silence. On R26 the media queue refused to
start, while a separate kernel playback check completed. R27 played
through the iOS mixer again and drained all 730 periods. R28 completed
762/762 periods. Both volume events reached `backboardd`, but the playback
helper read the same 50% media level before, between and after them.
R29 ran the main run loop between samples. During playback, iOS reported
50% → 45% → 50% for simulated volume-down and volume-up. All 770 PCM
periods completed and both amplifiers returned to standby. R30 reproduced
the same media levels and completed all 687 periods. Physical
button response and listening quality still need a hands-on check.

On R33 iOS completed all eight audio buffers, but the amplifier at
`0x34` did not acknowledge a status read during muted startup. Both
chips shut down and the mixer reported lost samples. The driver now
allows one retry of this read only if the bus returned to idle and the
chip still reports the expected muted control word. It does not retry
a reported hardware fault.
R34 completed the playback check with 2.02 seconds of sound in the
mixer, 752/752 PCM periods, 50% → 45% → 50% and both amplifiers back
in standby. The retry was exercised in simulation; the R34 hardware
run did not need it.

Use one log covering `playback` through the final drain. For example:

```text
python tools/playback_check.py LOG --gesture-sequence 1
```

The [checker](tools/playback_check.py) verifies the volume direction and
restoration, both clocks, amplifier startup and shutdown, non-silent
mixer output and the final PCM counts. It rejects incomplete or repeated
command records.

### Camera bring-up

The iOS 26.6.2 system disk includes `Camera.app`. Its home-screen tag is
`still-camera`. [K90's loader](https://github.com/iola1999/hackios-xnu-kernel/blob/6d823338cce25fc60fc82036db2eb1f57197d63b/xnuloader/loader_05_layout_run_kernel.inc#L968-L977)
advertises a rear camera with `cam=5`. PJZ110 needs its own sensor driver:
the K90 primary sensor uses CSI PHY 3, which connects to the telephoto
camera on dodge. The main sensor here uses PHY 5.

Use original **OxygenOS CPH2653_16.0.2.402(EX01)** inputs. Put these files
together under `local/camera/oxygenos-16.0.2.402/`:

* The full OTA's `vendor_boot.img` and `dtbo.img`.
* `lib/modules/camera.ko` from `vendor_dlkm` (read as data).
* All eight `lib64/camera/com.qti.sensormodule.dodge*.bin` files and
  `etc/camera/camera_engmode.xml` from the same stock `odm` image.

```text
python tools/inspect_dodge_camera.py --stock local/camera/oxygenos-16.0.2.402 --out local/camera/board.json
```

The tool verifies stock input hashes before using the V5.6.1 sensor tables.
It resolves the production 5D0D overlay against all eight matching SoC trees
and checks that the four camera routes agree. It checks single-stream RAW10
timing against the main and front register tables. The report includes private
initialization sequences for offline analysis. Only the main sensor ID
has been verified on the device.

`main_control` records the six main-sensor supplies, other consumers, the
shared Titan clock domain and the PM8550VE reset and analog enable pins.
The focus rail starts at 2.8 V; the main module requests 3.0 V. The analog
enable needs 135 µs in addition to the module delays.

`main_receiver` resolves the PHY 5 supplies and clock sources, the shared
Titan domain and the IFE stream ID `0x1c00`. Both CSID-lite0 and IFE-lite0
use `0xad6d000` in `reg` even though the node names end in `@ad6c000`.
The device tree does not specify which live translation bank owns the stream.
For mode 7, the estimated 685.7 Mbit/s per trio falls just above the
684 Mbit/s bracket. The inspector resolves the PHY 5 relocation in stock
`camera.ko` to rate index 4 (798 Mbit/s), checks the 36 register records
and reports the table digest. This estimate has not been measured on CSI.

The [main chip-ID probe](kernel/files/bsd/dev/dodge/dodge_camera_probe.inc)
uses CCI0 master 1, queue 1 at 100 kHz. It reads two bytes at `0x0016` from
7-bit address `0x1a` and expects `0x9186`. A failed power-up unwinds acquired
resources in reverse. Once the sensor is powered, shutdown follows the
module's separate power-down order even if the ID differs. See the OnePlus
[power sequence](https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/camera-kernel/drivers/cam_sensor_module/cam_sensor_utils/cam_sensor_util.c#L2414-L2523)
and [short read](https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/camera-kernel/drivers/cam_sensor_module/cam_cci/cam_cci_core.c#L1779-L2008).

`--camera-id` uses the [board adapter](kernel/files/bsd/dev/dodge/dodge_camera_board.inc)
to check pin ownership and idle rails, drive reset and analog power, vote
for the sensor supplies, clock MCLK1 at 19.2 MHz and read the ID twice on
GPIO115/116 in open-drain mode. This avoids resetting the shared CCI block.
R29 brought up the Titan domain, confirmed the MCLK1 branch and read
`0x9186` twice. After shutdown the kernel reported `pending 0 verified 1`.

For a separate standby check, add `--main-camera-module PATH` to the helper
build, pointing to the stock `com.qti.sensormodule.dodgemain.bin`. Use
`--camera-mode-check` in place of `--camera-id` when packing the RAM boot.
The [mode check](kernel/files/bsd/dev/dodge/dodge_camera_mode.inc) requires
the exact `.402` program on `md1` and two matching sensor ID reads. It
programs mode 7 in standby, reads back 1984×1488 RAW10 timing and releases
the sensor. R30 confirmed frame length 2,380, line length 14,976, three
lanes, `stream 0` and `dodge: camera standby verified 1 pending 0`. The
standby test omits stream-on. The separate frame test below uses CSI PHY 5.

`--camera-receiver-check` adds a check of the two lite hardware versions
and the idle paths and writers. It requires the same mode 7 helper.
The [receiver check](kernel/files/bsd/dev/dodge/dodge_camera_receiver.inc)
borrows the clock roots only if they are parked with no inherited enable
votes, then restores its changes before releasing the Titan domain.
R31 stopped at CORE_AHB (`0x11360`), which read `0x08000000`. The stock
`camcc-sun.ko` marks that one branch for a 10 µs delay rather than a halt
check. R32 still expected an enable bit after this delay. The branch
read `0x08000000` again. R33 checks the parent and CPAS clocks in that
exact state and requires both hardware versions and an idle pipe.
The other five branches still require a stopped clock on entry.
On R33 the hardware reported CSID `0x30000004`, IFE `0x20050000`,
`idle 1` and `camera receiver verified 1 pending 0`. The IFE stream had
no inherited translation. R34 repeated all three main camera checks.
The test does not submit an image buffer.

The optional `--camera-burst supplies` and `--camera-burst sensor` tests
add a read of the two PHY5 supplies and a bounded sensor start/stop,
respectively. They require battery telemetry. R143/R145 saw both shared
supplies powered at 1,200 and 880 mV and never changed their votes. The
sensor counter advanced three times before returning to standby.

For the separate receiver experiments, pass `--camera-phy-module
PATH_TO_STOCK_CAMERA_KO` as well as `--main-camera-module` when building
the helper. Only the two verified mode-7 register tables (1,728 bytes)
are staged from this module. `--camera-burst link` checks the receive
clock path and PHY5 reference generator. `--camera-burst packets` also
checks fresh VC0 RAW10 headers, word count and receive errors. The
separate `--camera-burst fabric` trial checks the idle IFE-lite
interconnect and its 200 MHz clock request without starting the sensor.
These experiments leave the image writer disabled.

R156 received 6,182 packets with the expected 2,480-byte RAW10 line
header and matching CRC. The next two experiments require the translated
IFE kernel and direct-display USB profile. `--camera-burst map` checks
the image-only memory mapping and detaches it in standby. After verifying
the clock and mapping tests separately, `--camera-burst frame` requests a
single WM0 address. It checks completion, the consumed address, FIFO,
translation faults, all 1,488 rows and the end guard before reporting
aggregate pixel statistics. This test does not publish an image.

R179 and R181 both received 1,492 packets without ECC, CRC or bus errors,
completed WM0 at the requested address, filled all 1,488 rows and left
the 256-byte tail intact. The frames were very dark. R180 stopped before
streaming in the two-slot test, with sensor reset still pending at shutdown.
See the [measurements and follow-up](docs/overnight-2026-12-16.zh-CN.md).
On #135, R182 and R183 passed the PHY5 input and reset checks and completed
single frames in 42 and 41.5 ms. Mean RAW values were 76 and 73 against a
black level of 64. The bright-scene check is still open.

After validating single-frame capture, `--camera-burst video` requests
eight consecutive frames on alternating, separately guarded buffers.
`--camera-burst preview` requires the v3 mode-7 media library, the v2
preview limits in the kernel and `--camera-bridge`. The media bridge checks
the graph's pixel planes and the result of each ISP slice before delivery.
The capture daemon can request one live session of up to 60 seconds or
1,440 frames, whichever comes first. Device discovery does not start the
sensor. Each frame needs a fresh completion at the expected address,
a checked payload and a valid power reading. Initial focus and sensor
exposure stay fixed.

Check each saved log with `python tools/camera_profile.py LOG frame`,
then `video`, then `preview` on the same kernel. For rolling snapshots,
use `--next LATER_LOG` only where the direct-transfer batches overlap.
`frame --historical` reads the two older captures without the new
PHY5 input and reset checks. A preview report separates checked RAW
samples from the last confirmed callback count.

`--haptic identify` checks the PMIH010X channels, `--haptic pulse`
requests a bounded two-period drive and `--haptic ios` accepts the iOS
actuator's 48 kHz waveform. These experiments require `--battery-dsp`.
The [R143–R146 results](docs/overnight-2026-12-16.zh-CN.md) cover both
the controller and native icon-menu feedback.

`python tools/haptic_profile.py LOG [--next LATER_LOG]` checks an iOS
actuator trial through shutdown. Start with the first transfer log that
contains the initial drive records. Add `--action action-switcher-ease --sequence 2`
for input and drive onsets during movement, hold and the 900 ms release
window. The optional HAL counts are cumulative at stream stop. These
records measure electrical drive, not displacement or perceived strength.

To test the power transaction and the separate CCI queue path on a host:

```sh
cc -std=c11 -Wall -Wextra -Werror tools/test_dodge_camera.c -o local/test-dodge-camera
./local/test-dodge-camera
```

For the telephoto slot only, the stock board omits `cam_v_custom1`.
The .402 driver skips the missing regulator and retains the delay, consistent
with [OnePlus's camera driver](https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/d50b305f7da9e14715a25120a4ac7b1a4b8b97c3/vendor/qcom/opensource/camera-kernel/drivers/cam_sensor_module/cam_sensor_utils/cam_sensor_util.c#L2276-L2293).
Other unresolved supplies block preview export.

For a separate service test, `tools/build_images.py --target helper` accepts
`--camera-bridge` to load the existing 23G90 media library in the capture
services. The kernel saves the first four `dodge: camera exit` records
independently of the display records. The bridge alone cannot enable preview.

### Assembling the USB loader

The progress-screen logo is rendered by the USB loader before iOS takes
over. Use `kernel-loader` in Actions to build the kernel and the standalone
loader together, or `loader-only` for just the loader. Extract `dodge-ram-loader-*`
and combine it with a previously verified diskless **screen probe image**:

```text
python tools/assemble_ramboot.py --screen-image SCREEN.img --screen-sha256 SCREEN_IMAGE_SHA256 --loader-dir LOADER_DIR --build-id FULL_COMMIT --out local/boot-dodge-ramboot.img
```

Use the SHA-256 of the entire screen image here. The assembler verifies
its firmware, replaces the diagnostic payload with the loader and USB flag,
and preserves the BootShim, device tree and Android ramdisk.

### Experimental deadline before USB

On PJZ110 one temporary boot stopped in DXE, before the loader's USB
timeout was running. A separate test of virtual watchdog expiry reached
Qualcomm USB `900E` and required manual recovery. The optional
[DXE deadline](uefi/dodge_dxe_deadline.S) uses a different mechanism:
core 5 requests a normal PSCI reset after 20 seconds. The pre-UEFI proof
returned to RR A in 39.661 s on PJZ110. The normal handoff also passed
in R133 through R146. A hang inside an actual DXE driver has not
recurred. The default assembler reproduces the original image.

Only the pinned #17 screen firmware and its 176-byte shim are accepted.
Build the selected `.text` with Clang and LLVM:

```sh
clang --target=aarch64-none-elf -DDODGE_DEADLINE_PROOF=1 -c uefi/dodge_dxe_deadline.S -o proof.o
llvm-objcopy -O binary -j .text proof.o proof.bin
clang --target=aarch64-none-elf -c uefi/dodge_dxe_deadline.S -o guard.o
llvm-objcopy -O binary -j .text guard.o guard.bin
```

`--dxe-deadline proof --deadline-code proof.bin` produces a supervised
reset experiment. It never enters UEFI. Distinguish the 20 s helper reset
from an immediate refusal or the primary's 35 s fallback. With
`--dxe-deadline guard --deadline-code guard.bin`, the initial XNUP carries
a handoff request. The [matching loader](uefi/loader/dodge_dxe_deadline.inc)
must see both an acknowledgement and PSCI core-off within one second
before accepting any USB command. Require `getvar:dodge-dxe-guard` to
report `helper-off-v1` before allocating memory. The earlier #23 loader
does not support this handoff.
