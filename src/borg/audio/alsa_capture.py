# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only ALSA capture without libasound, by the kernel's PCM ioctls (#23).

Only **capture** devices (`/dev/snd/pcmC<card>D<dev>c`) are accepted: this
module cannot play audio, so it cannot put a tone on a radio's mic input.
Format: S16_LE, interleaved, one channel or more, fixed rate.
"""
from __future__ import annotations

import ctypes
import errno
import fcntl
import os
import re
import struct

# struct snd_pcm_hw_params (x86_64 and other LP64 Linux): see <sound/asound.h>
HW_PARAMS_SIZE = 608
_MASKS_OFF, _MASK_SIZE = 4, 32            # 3 masks + 5 reserved, 8 x u32 each
_INTERVALS_OFF, _INTERVAL_SIZE = 260, 12  # 12 intervals + 9 reserved: min, max, flags
_RMASK_OFF = 512

ACCESS, FORMAT, SUBFORMAT = 0, 1, 2       # mask parameters
CHANNELS, RATE, PERIOD_SIZE, PERIODS = 10, 11, 13, 15   # interval parameters
ACCESS_RW_INTERLEAVED, FORMAT_S16_LE, SUBFORMAT_STD = 3, 2, 0
_INTEGER = 1 << 2


def _ioc(direction, nr, size):
    return (direction << 30) | (size << 16) | (ord("A") << 8) | nr


IOCTL_HW_PARAMS = _ioc(3, 0x11, HW_PARAMS_SIZE)
IOCTL_PREPARE = _ioc(0, 0x40, 0)
IOCTL_READI_FRAMES = _ioc(2, 0x51, 24)    # struct snd_xferi: long result, void *buf, ulong frames

_CAPTURE = re.compile(r"/dev/snd/pcmC\d+D\d+c")


class CaptureError(OSError):
    pass


def hw_params(channels: int, rate: int, period: int, periods: int) -> bytearray:
    """A hw_params block that asks for exactly this configuration."""
    b = bytearray(HW_PARAMS_SIZE)
    for i in range(8):                         # all masks open, then narrowed below
        struct.pack_into("<II", b, _MASKS_OFF + i * _MASK_SIZE, 0xFFFFFFFF, 0xFFFFFFFF)
    for i in range(21):
        struct.pack_into("<III", b, _INTERVALS_OFF + i * _INTERVAL_SIZE, 0, 0xFFFFFFFF, 0)
    for param, bit in ((ACCESS, ACCESS_RW_INTERLEAVED), (FORMAT, FORMAT_S16_LE),
                       (SUBFORMAT, SUBFORMAT_STD)):
        off = _MASKS_OFF + param * _MASK_SIZE
        b[off:off + _MASK_SIZE] = bytes(_MASK_SIZE)
        struct.pack_into("<I", b, off + 4 * (bit // 32), 1 << (bit % 32))
    for param, value in ((CHANNELS, channels), (RATE, rate), (PERIOD_SIZE, period),
                         (PERIODS, periods)):
        struct.pack_into("<III", b, _INTERVALS_OFF + (param - 8) * _INTERVAL_SIZE,
                         value, value, _INTEGER)
    struct.pack_into("<III", b, _RMASK_OFF, 0xFFFFFFFF, 0, 0xFFFFFFFF)   # rmask, cmask, info
    return b


class Capture:
    """Blocking reader of S16_LE frames from one ALSA capture device."""

    def __init__(self, device: str, rate: int = 48000, channels: int = 1,
                 period: int = 1024, periods: int = 8):
        if not isinstance(device, str) or not _CAPTURE.fullmatch(device):
            raise CaptureError(errno.EINVAL, f"{device}: only capture devices /dev/snd/pcmC*D*c")
        self.device, self.rate, self.channels, self.period = device, rate, channels, period
        self.overruns = 0
        if struct.calcsize("P") != 8:
            raise CaptureError(errno.ENOSYS, "capture needs a 64-bit (LP64) Linux: the ioctl structs differ")
        # O_NONBLOCK only for the open: a busy device fails at once instead of hanging the start.
        fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK)
        try:
            os.set_blocking(fd, True)
        except OSError:
            os.close(fd)
            raise
        self._fd = fd
        try:
            fcntl.ioctl(self._fd, IOCTL_HW_PARAMS, hw_params(channels, rate, period, periods), True)
            fcntl.ioctl(self._fd, IOCTL_PREPARE)
        except OSError as e:
            os.close(self._fd)
            raise CaptureError(e.errno, f"{device}: cannot set S16_LE/{channels} ch/{rate} Hz: "
                                        f"{e.strerror}") from None
        self._buf = ctypes.create_string_buffer(period * channels * 2)

    def read(self) -> bytes:
        """One period of PCM bytes; an overrun is counted and recovered."""
        while True:
            x = bytearray(struct.pack("<qQQ", 0, ctypes.addressof(self._buf), self.period))
            try:
                fcntl.ioctl(self._fd, IOCTL_READI_FRAMES, x, True)
            except OSError as e:
                if e.errno == errno.EPIPE:            # overrun: prepare again and go on
                    self.overruns += 1
                    fcntl.ioctl(self._fd, IOCTL_PREPARE)
                    continue
                raise
            n = struct.unpack_from("<q", x)[0]
            return self._buf.raw[: n * self.channels * 2]

    def close(self):
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1
