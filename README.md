# hackios-oneplus-13

OnePlus 13 (`PJZ110` / `dodge`, Qualcomm SM8750) iOS 26.6.2 (`23G90`) bring-up workspace.

## Scope

This public repository focuses on **reproducible OnePlus 13 hardware adaptation** and non-destructive RAM-boot bring-up so other OnePlus 13 owners can build and reuse the device port safely:

- **OS baseline**: REDMI K90 (`annibale`, SM8750) `v0.2.8` XNU `12377.121.6` kernel and `arm64e` userland/Metal stack.
- **Board adaptation**: OnePlus 13 (`dodge`) panel, Synaptics S3910 touch, WCN7850 (`peach_v2`), AudioReach, haptics, alert slider, Bluetooth audio, and camera drivers.
- **Cloud build**: [`.github/workflows/build.yml`](.github/workflows/build.yml) builds the XNU kernel, `arm64e` userland libraries, Metal plugin, AIR compiler (`libannibaleair.dylib`), and OSMesa on GitHub Actions macOS runners.

## Repository boundary

- No Apple IPSWs, decrypted caches, vendor firmware blobs, or per-device calibration data are committed or published here.
- Host-specific or ROM-specific dual-boot/cold-boot layouts stay local under `local/` (ignored by Git) and are intentionally excluded from this public tree.

## EFI memory probe (PJZ110, 24 GiB)

Select `memprobe-only` in Actions. Extract its `dodge-memprobe-template` artifact and run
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

Extract `dodge-screen-firmware` separately. Use the **FD** SHA-256 printed by
the CI verification step and the existing `dodge-memprobe-template` directory:

```text
python tools/memprobe.py prepare BUNDLE local/screen-trial.img --screen-firmware SCREEN/SILICIUM_UEFI.fd --screen-sha256 FD_SHA256
```

The packer keeps the original BootShim, device tree, Android ramdisk and
`loader.efi`, issues a new trial ID and prints the final boot-image hash.
Screen output requires no `arm`. For an approved boot, record the phone screen
from before handoff; if `xnuloader` connects, query `oem memmap` for the
post-USB map.
