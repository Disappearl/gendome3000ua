"""Протокол Gendome Home 3000 по Bluetooth LE (взят из приложения com.gotion.gendome).

Станция сама шлёт уведомления в характеристику ee02 (служба ee01).
Кадр уведомления: [id сообщения 2 байта][номер куска 1 байт][данные до 17 байт].
В первом куске данные начинаются с [crc 2 байта][длина 2 байта, big-endian].
Все куски вместе — DES-CBC (ключ и вектор = "gwin0801"), берём первые <длина> байт.
Расшифровка: [число пар 2 байта] и пары [регистр 2 байта][значение 2 байта].
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

from Crypto.Cipher import DES

KEY = b"gwin0801"
SERVICE_UUID = "0000ee01-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "0000ee02-0000-1000-8000-00805f9b34fb"
NAME_PREFIX = "Gendome_"


def decrypt(ct: bytes, length: int) -> bytes:
    ct = ct[: len(ct) - len(ct) % 8]
    return DES.new(KEY, DES.MODE_CBC, KEY).decrypt(ct)[:length]


def parse_registers(plain: bytes) -> dict[int, int]:
    if len(plain) < 2:
        return {}
    (count,) = struct.unpack_from(">H", plain, 0)
    regs = {}
    for i in range(count):
        off = 2 + i * 4
        if off + 4 > len(plain):
            break
        reg, val = struct.unpack_from(">HH", plain, off)
        regs[reg] = val
    return regs


@dataclass
class Assembler:
    """Собирает куски уведомлений в сообщения (как parseBLEData в приложении)."""

    _parts: list[bytes] = field(default_factory=list)
    _length: int = 0
    _msg_id: bytes = b""

    def feed(self, frame: bytes) -> bytes | None:
        """Вернёт расшифрованное сообщение, когда оно собрано целиком."""
        if len(frame) < 3:
            return None
        msg_id, seq, body = frame[:2], frame[2], frame[3:]
        if seq == 1:
            if len(body) < 4:
                return None
            self._msg_id = msg_id
            self._length = int.from_bytes(body[2:4], "big")
            self._parts = [body[4:]]
            done = len(frame) < 20
        else:
            if msg_id != self._msg_id or not self._parts:
                return None
            self._parts.append(body)
            done = len(body) < 17
        if not done:
            return None
        data = b"".join(self._parts)
        self._parts = []
        try:
            return decrypt(data, self._length)
        except ValueError:
            return None
