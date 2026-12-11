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
