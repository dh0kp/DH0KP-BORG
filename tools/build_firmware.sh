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
OUT="$(mkdir -p "${1:-$ROOT/build-fw}" && cd "${1:-$ROOT/build-fw}" && pwd)"
exec podman run --rm --network=none --read-only --tmpfs /tmp \
  --security-opt=no-new-privileges --cap-drop=ALL \
  -v "$ROOT:/src:ro,Z" -v "$OUT:/out:Z" -e HOME=/tmp -e IDF_COMPONENT_MANAGER=0 \
  "$IMAGE" \
  idf.py -C /src/firmware/borg-node -B /out/build -D SDKCONFIG=/out/sdkconfig build
