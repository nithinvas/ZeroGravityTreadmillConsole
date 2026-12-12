"""The raw recording format: every USB transfer, untouched, with its arrival time.

Storing the transfer bytes rather than decoded values means replay exercises the
real decoder, and a decoder bug found later can be fixed and re-run over every
past recording.

File layout (little-endian)::

    header, version 2, 40 bytes:
                       magic "TMRAW1\\0\\0" | version u16 | vid u16 | pid u16 |
                       bcd_device u16 | nominal_rate_hz f64 | created_unix_ns i64 |
                       protocol u16 | reserved 6 bytes
    record, repeated:  arrival_ns u64 | length u16 | `length` bytes

Under `Protocol.RAW` a record is one whole USB transfer, untouched. Under
`Protocol.LINK` it is one application payload, with the link layer's framing
already stripped: the acknowledgements that protocol needs cannot be replayed, so
there is nothing to be gained from keeping the wire bytes, and a payload replays
exactly as it arrived. Link framing problems are diagnosed from the live link
counters instead.

Version 1 had a 32-byte header with no protocol field and always held raw
transfers; it is still read, and reports `Protocol.RAW`. Files are flushed and
fsync'd every second, so a power cut loses at most the last second; a truncated
final record is ignored on read.
"""

from __future__ import annotations

import hashlib
import os
import struct
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from treadmill.protocol.constants import Protocol

MAGIC = b"TMRAW1\x00\x00"
VERSION = 2
#: Version 1: no protocol field, always raw transfers.
HEADER_V1 = struct.Struct("<8sHHHHdq")
HEADER = struct.Struct("<8sHHHHdqH6x")
RECORD = struct.Struct("<QH")
FSYNC_INTERVAL_S = 1.0

#: How `Protocol` is written in the header. Numbers, so the file does not depend
#: on the spelling of a Python enum.
PROTOCOL_CODES: dict[Protocol, int] = {Protocol.RAW: 0, Protocol.LINK: 1}
PROTOCOL_BY_CODE = {code: name for name, code in PROTOCOL_CODES.items()}


@dataclass(frozen=True)
class RawHeader:
    version: int
    vid: int
    pid: int
    bcd_device: int
    nominal_rate_hz: float
    created_unix_ns: int
    #: What the records hold. Defaulted so the field can be left off, which is
    #: also what a version 1 file means.
    protocol: Protocol = Protocol.RAW


class RawWriter:
    def __init__(self, path: Path, header: RawHeader) -> None:
        self.path = path
        self._file: BinaryIO = open(path, "wb")  # noqa: SIM115 - closed in close()
        self._file.write(HEADER.pack(MAGIC, VERSION, header.vid, header.pid,
                                     header.bcd_device, header.nominal_rate_hz,
                                     header.created_unix_ns,
                                     PROTOCOL_CODES[Protocol(header.protocol)]))
        self._last_sync = time.monotonic()
        self.records = 0
        self.bytes = HEADER.size

    def write(self, arrival_ns: int, data: bytes) -> None:
        self._file.write(RECORD.pack(arrival_ns, len(data)))
        self._file.write(data)
        self.records += 1
        self.bytes += RECORD.size + len(data)
        now = time.monotonic()
        if now - self._last_sync >= FSYNC_INTERVAL_S:
            self.sync()
            self._last_sync = now

    def sync(self) -> None:
        self._file.flush()
        os.fsync(self._file.fileno())

    def close(self) -> str:
        """Closes the file and returns its SHA-256, also written beside it."""
        self.sync()
        self._file.close()
        digest = sha256_of(self.path)
        self.path.with_suffix(self.path.suffix + ".sha256").write_text(
            f"{digest}  {self.path.name}\n", encoding="utf-8"
        )
        return digest


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def read_header(f: BinaryIO) -> RawHeader:
    raw = f.read(HEADER_V1.size)
    if len(raw) != HEADER_V1.size:
        raise ValueError("file too short for a TMRAW header")
    magic, version, vid, pid, bcd, rate, created = HEADER_V1.unpack(raw)
    if magic != MAGIC:
        raise ValueError("not a TMRAW file")
    if version == 1:
        return RawHeader(version, vid, pid, bcd, rate, created, Protocol.RAW)
    if version != VERSION:
        raise ValueError(f"unsupported TMRAW version {version}")
    tail = f.read(HEADER.size - HEADER_V1.size)
    if len(tail) != HEADER.size - HEADER_V1.size:
        raise ValueError("file too short for a TMRAW version 2 header")
    code = struct.unpack("<H6x", tail)[0]
    protocol = PROTOCOL_BY_CODE.get(code)
    if protocol is None:
        raise ValueError(f"unknown protocol code {code} in TMRAW header")
    return RawHeader(version, vid, pid, bcd, rate, created, protocol)


def iter_records(path: Path) -> Iterator[tuple[int, bytes]]:
    """Yields (arrival_ns, transfer bytes); stops quietly at a truncated final record."""
    with open(path, "rb") as f:
        read_header(f)
        while True:
            head = f.read(RECORD.size)
            if len(head) < RECORD.size:
                return
            arrival_ns, length = RECORD.unpack(head)
            data = f.read(length)
            if len(data) < length:
                return
            yield arrival_ns, data


def header_of(path: Path) -> RawHeader:
    with open(path, "rb") as f:
        return read_header(f)
