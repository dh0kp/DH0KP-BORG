# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""ALSA playback without libasound, by the kernel's PCM ioctls (#30).

Only **playback** devices (`/dev/snd/pcmC<card>D<dev>p`). This puts audio on
the radio's mic input, so it is used only by the transmitter in
`borg.radio_tx`, which keys PTT only on an operator's press (#30).
Format: S16_LE, interleaved, fixed rate.
"""
from __future__ import annotations

import ctypes
import errno
import fcntl
import os
import re
import struct

from borg.audio.alsa_capture import CaptureError, IOCTL_HW_PARAMS, IOCTL_PREPARE, _ioc, hw_params

IOCTL_WRITEI_FRAMES = _ioc(1, 0x50, 24)   # struct snd_xferi: long result, void *buf, ulong frames
IOCTL_DROP = _ioc(0, 0x43, 0)

_PLAYBACK = re.compile(r"/dev/snd/pcmC\d+D\d+p")


class Playback:
    """Blocking writer of S16_LE frames to one ALSA playback device."""

    def __init__(self, device: str, rate: int = 48000, channels: int = 2,
                 period: int = 480, periods: int = 4):
        if not isinstance(device, str) or not _PLAYBACK.fullmatch(device):
            raise CaptureError(errno.EINVAL, f"{device}: only playback devices /dev/snd/pcmC*D*p")
        if struct.calcsize("P") != 8:
            raise CaptureError(errno.ENOSYS, "playback needs a 64-bit (LP64) Linux: the ioctl structs differ")
        self.device, self.rate, self.channels = device, rate, channels
        self.underruns = 0
        fd = os.open(device, os.O_WRONLY | os.O_NONBLOCK)
        try:
            os.set_blocking(fd, True)
            fcntl.ioctl(fd, IOCTL_HW_PARAMS, hw_params(channels, rate, period, periods), True)
            fcntl.ioctl(fd, IOCTL_PREPARE)
        except OSError as e:
            os.close(fd)
            raise CaptureError(e.errno, f"{device}: cannot set S16_LE/{channels} ch/{rate} Hz: "
                                        f"{e.strerror}") from None
        self._fd = fd

    def write(self, pcm: bytes):
        """Write whole frames; blocks while the device buffer is full; an underrun is recovered."""
        frame = 2 * self.channels
        buf = ctypes.create_string_buffer(bytes(pcm), len(pcm))
        frames, done = len(pcm) // frame, 0
        while done < frames:
            x = bytearray(struct.pack("<qQQ", 0, ctypes.addressof(buf) + done * frame, frames - done))
            try:
                fcntl.ioctl(self._fd, IOCTL_WRITEI_FRAMES, x, True)
            except OSError as e:
                if e.errno == errno.EPIPE:
                    self.underruns += 1
                    fcntl.ioctl(self._fd, IOCTL_PREPARE)
                    continue
                raise
            done += struct.unpack_from("<q", x)[0]

    def close(self):
        if self._fd >= 0:
            try:
                fcntl.ioctl(self._fd, IOCTL_DROP)
            except OSError:
                pass
            os.close(self._fd)
            self._fd = -1
