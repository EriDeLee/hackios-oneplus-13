#!/bin/bash
# Clone Project-Silicium/Mu-Silicium at the pinned commit for OnePlus 13 (dodge),
# apply patches, strip UFSDxe from dodgePkg for zero-write RAM-boot builds, and
# install our zero-write XnuLoader stage-0 sources.
set -euo pipefail

HERE=$(cd "$(dirname "$(readlink -f "$0")")" && pwd -P)
MU="${1:-$PWD/Mu-Silicium}"
ZERO_WRITE="${ZERO_WRITE:-1}"

if [ -d "$MU/.git" ] && [ -f "$MU/Silicon/Silicium/SiliciumPkg/Library/BootManagerLib/XnuLoader.c" ]; then
  echo "uefi/apply.sh: $MU already prepared"
  exit 0
fi

[ -e "$MU" ] && { echo "uefi/apply.sh: $MU exists but is incomplete"; exit 1; }

git clone https://github.com/Project-Silicium/Mu-Silicium.git "$MU"
git -C "$MU" checkout -q "$(cat "$HERE/BASE")"
git -C "$MU" submodule update --init --recursive
git -C "$MU" apply --whitespace=nowarn "$HERE/mu-silicium.patch"
git -C "$MU/Mu_Basecore" apply --whitespace=nowarn "$HERE/mu-basecore.patch"
cp -r "$HERE/files/." "$MU/"

if [ "$ZERO_WRITE" = "1" ]; then
  echo "uefi/apply.sh: disabling UFSDxe and SdccDxe in dodgePkg for zero-write RAM-boot"
  python3 - "$MU/Platforms/OnePlus/dodgePkg/Include/DXE.inc" \
            "$MU/Platforms/OnePlus/dodgePkg/Include/APRIORI.inc" <<'PY'
import sys
from pathlib import Path

for p_str in sys.argv[1:]:
    p = Path(p_str)
    lines = p.read_text().splitlines(keepends=True)
    out = []
    removed = 0
    for line in lines:
        if "UFSDxe/UFSDxe.inf" in line or "SdccDxe/SdccDxe.inf" in line:
            out.append("# [zero-write] " + line)
            removed += 1
        else:
            out.append(line)
    assert removed >= 1, f"expected UFSDxe in {p}"
    p.write_text("".join(out))
    print(f"  patched {p}: disabled {removed} storage DXE entries")
PY
fi

# Verify zero-write invariant on our XnuLoader sources
if grep -En "WriteBlocks|FlushBlocks|XNU_LOG_PARTITION|rawdump" \
    "$MU/Silicon/Silicium/SiliciumPkg/Library/BootManagerLib/XnuLoader.c" \
    "$MU/Silicon/Silicium/SiliciumPkg/Library/BootManagerLib/XnuLoader.h"; then
  echo "ERROR: storage write reference found in zero-write XnuLoader!" >&2
  exit 1
fi

echo "uefi/apply.sh: done ($MU, ZERO_WRITE=$ZERO_WRITE)"
