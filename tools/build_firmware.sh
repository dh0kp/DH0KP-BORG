#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Build the BORG node firmware skeleton in the official ESP-IDF container.
# The repository is mounted read-only, the container has no network and no
# devices, and nothing is flashed. Output: OUT_DIR (default ./build-fw).
#
#   bahn-schwer tools/build_firmware.sh [OUT_DIR]
set -euo pipefail
IMAGE="${BORG_IDF_IMAGE:?set BORG_IDF_IMAGE to the pinned image, e.g. docker.io/espressif/idf@sha256:...}"
case "$IMAGE" in
  *@sha256:*) ;;
  *) echo "BORG_IDF_IMAGE must be pinned by digest (@sha256:...)" >&2; exit 2 ;;
esac
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PROFILE="$ROOT/hardware/builds/borg-node-esp32-classic-ota.json"
# The build must match its build profile (ADR-0012, point 3): profile valid,
# and sdkconfig.defaults uses exactly the profile's partition table.
python3 -I "$ROOT/tools/check_build.py" "$PROFILE" >&2
TABLE="$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["partition_table"])' "$PROFILE")"
grep -qxF "CONFIG_PARTITION_TABLE_CUSTOM_FILENAME=\"../../$TABLE\"" "$ROOT/firmware/borg-node/sdkconfig.defaults" || {
  echo "sdkconfig.defaults does not use the build profile's partition table $TABLE" >&2; exit 2; }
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
  idf.py -C /src/firmware/borg-node -B /out/build -D SDKCONFIG=/out/sdkconfig build
