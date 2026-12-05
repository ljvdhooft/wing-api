"""Channel multiplexing and 0xDF escaping of the native TCP stream.

``DF D0+n`` switches the current channel to n (0..13). A data byte ``DF``
followed by a byte in ``D0..DE`` is sent as ``DF DE`` + that byte. These two
classes follow Behringer's reference send and receive routines exactly.
"""
from __future__ import annotations

ESC = 0xDF
CH_BASE = 0xD0
NUM_CHANNELS = 14

CH_CONTROL = 1  # parameters, node definitions, events
CH_METERS = 3   # meter requests (data comes back over UDP)


class Encoder:
    def __init__(self) -> None:
        self.channel: int | None = None

    def encode(self, channel: int, data: bytes) -> bytes:
        if not 0 <= channel < NUM_CHANNELS:
            raise ValueError(f"channel {channel} out of range")
        out = bytearray()
        if channel != self.channel:
            self.channel = channel
            out += bytes((ESC, CH_BASE + channel))
        esc = False
        i = 0
        while i < len(data):
            b = data[i]
            if b == ESC:
                esc = True
            else:
                if esc and CH_BASE <= b <= CH_BASE + NUM_CHANNELS:
                    out.append(ESC - 1)
                    esc = False
                    continue  # re-send b without the escape flag
                esc = False
            out.append(b)
            i += 1
        if esc:
            out.append(ESC - 1)
        return bytes(out)


class Decoder:
    def __init__(self) -> None:
        self.channel: int | None = None
        self._esc = False

    def feed(self, data: bytes) -> list[tuple[int, bytes]]:
        """Return the unescaped payload as ``[(channel, bytes), ...]`` runs."""
        runs: list[tuple[int, bytearray]] = []

        def emit(b: int) -> None:
            if self.channel is None:
                return
            if not runs or runs[-1][0] != self.channel:
                runs.append((self.channel, bytearray()))
            runs[-1][1].append(b)

        for b in data:
            if b == ESC and not self._esc:
                self._esc = True
                continue
            if self._esc and b != ESC:
                self._esc = False
                if b == ESC - 1:
                    b = ESC
                elif CH_BASE <= b < CH_BASE + NUM_CHANNELS:
                    self.channel = b - CH_BASE
                    continue
                else:
                    emit(ESC)
            emit(b)
        return [(ch, bytes(buf)) for ch, buf in runs]
