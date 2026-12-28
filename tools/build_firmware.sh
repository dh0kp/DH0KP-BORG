#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Build the BORG node firmware skeleton in the official ESP-IDF container.
# The repository is mounted read-only, the container has no network and no
# devices, and nothing is flashed. Output: OUT_DIR (default ./build-fw).
#
#   [BORG_BUILD_PROFILE=hardware/builds/ID.json] bahn-schwer tools/build_firmware.sh [OUT_DIR]
# Default profile: the classic ESP32; the S3 is borg-node-esp32s3-n16r8-ota (#23).
set -euo pipefail
IMAGE="${BORG_IDF_IMAGE:?set BORG_IDF_IMAGE to the pinned image, e.g. docker.io/espressif/idf@sha256:...}"
case "$IMAGE" in
  *@sha256:*) ;;
  *) echo "BORG_IDF_IMAGE must be pinned by digest (@sha256:...)" >&2; exit 2 ;;
esac
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PROFILE="$ROOT/${BORG_BUILD_PROFILE:-hardware/builds/borg-node-esp32-classic-ota.json}"
case "$(realpath -m "$PROFILE")" in
  "$ROOT"/hardware/builds/*.json) ;;
  *) echo "BORG_BUILD_PROFILE must be a hardware/builds/*.json file of this repository" >&2; exit 2 ;;
esac
# The build must match its build profile (ADR-0012, point 3): profile valid, and the
# sdkconfig defaults (plus sdkconfig.defaults.<target>) use exactly the profile's partition
# table and the PTT/RXD pins of its pin assignment.
python3 -I "$ROOT/tools/check_build.py" "$PROFILE" >&2
TARGET="$(python3 -I - "$ROOT" "$PROFILE" <<'PY'
import json, sys
sys.path.insert(0, sys.argv[1] + "/src")
from borg.build_profile import sdkconfig_problems
b = json.load(open(sys.argv[2]))
p = sdkconfig_problems(b, sys.argv[1])
if p:
    sys.exit("; ".join(p))
print(b["target"])
PY
)" || exit 2
# OUT_DIR gets an SELinux label (:Z): only a new or empty directory is accepted.
OUT_ARG="${1:-$ROOT/build-fw}"
if [ -e "$OUT_ARG" ] && [ -n "$(ls -A "$OUT_ARG")" ]; then
  echo "OUT_DIR $OUT_ARG must be new or empty" >&2; exit 2
fi
OUT="$(mkdir -p "$OUT_ARG" && cd "$OUT_ARG" && pwd)"
exec podman run --rm --pull=never --network=none --read-only --tmpfs /tmp \
  --security-opt=no-new-privileges --cap-drop=ALL \
  -v "$ROOT:/src:ro" -v "$OUT:/out:Z" -e HOME=/tmp -e IDF_COMPONENT_MANAGER=0 \
  "$IMAGE" \
  idf.py -C /src/firmware/borg-node -B /out/build -D SDKCONFIG=/out/sdkconfig -D IDF_TARGET="$TARGET" build
