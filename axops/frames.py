"""Interpret the log format emitted by linux-can/can-utils candump."""
import re
from dataclasses import dataclass
from typing import Optional

NS = 1_000_000_000
LINE = re.compile(
    rb"\s*\(([0-9]{1,19})\.([0-9]{1,9})\)\s+([^\s]+)\s+([^\s]+)"
    rb"(?:\s+([RT]))?\s*\Z"
)
DROP = re.compile(rb"DROPCOUNT: dropped (\d+) CAN frames? on '([^']+)' socket "
                  rb"\(total drops (\d+)\)\s*\Z")
CAN = re.compile(rb"([0-9A-Fa-f]{3}|[0-9A-Fa-f]{8})#(.*)\Z")
DATA = re.compile(rb"(?:[0-9a-fA-F]{2})*\Z")
REMOTE = re.compile(rb"R([0-8]?)(?:_([9a-fA-F]))?\Z", re.I)
FD_LENGTHS = (0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64)


@dataclass(frozen=True)
class Sample:
    elapsed_ns: int
    wall_ns: Optional[int]
    kind: str
    raw: bytes
    seq: Optional[int] = None


@dataclass(frozen=True)
class Frame:
    interface: str
    can_id: int
    extended: bool
    fd: bool
    error: bool
    rtr: bool
    dlc: int
    flags: Optional[int]
    direction: str
    payload: bytes

    def as_dict(self):
        return {
            "interface": self.interface, "can_id": self.can_id, "extended": self.extended,
            "fd": self.fd, "error": self.error, "rtr": self.rtr, "dlc": self.dlc,
            "dlc_source": "length_to_dlc" if self.fd else "candump",
            "fd_flags": self.flags, "direction": self.direction,
            "payload_hex": self.payload.hex().upper(), "data_length": len(self.payload),
        }


def timestamp(line):
    match = LINE.fullmatch(line)
    if match:
        seconds, fraction = match.group(1, 2)
        wall = int(seconds) * NS + int(fraction.ljust(9, b"0"))
        if wall <= 2**63 - 1:
            return wall
    return None


def parse(line):
    match = LINE.fullmatch(line)
    if not match:
        return None
    interface, wire, direction = match.group(3, 4, 5)
    encoded = CAN.fullmatch(wire)
    if not encoded:
        return None
    identifier, body = encoded.groups()
    cid = int(identifier, 16)
    error = bool(cid & 0x20000000)
    extended = len(identifier) == 8 and not error
    if cid > (0x3FFFFFFF if error else 0x1FFFFFFF if extended else 0x7FF):
        return None
    fd = body.startswith(b"#")
    flags = None
    if fd:
        if len(body) < 2 or not re.fullmatch(rb"[0-9A-Fa-f]", body[1:2]):
            return None
        flags = int(body[1:2], 16)
        body = body[2:]
    remote = REMOTE.fullmatch(body) if not fd and not error else None
    if remote:
        dlc = int(remote[1] or b"0")
        if remote[2]:
            if dlc != 8:
                return None
            dlc = int(remote[2], 16)
        payload = b""
    else:
        data, _, raw_dlc = body.partition(b"_")
        if not DATA.fullmatch(data):
            return None
        payload = bytes.fromhex(data.decode("ascii"))
        size = len(payload)
        if fd:
            if raw_dlc or error or size > 64:
                return None
            dlc = next(i for i, maximum in enumerate(FD_LENGTHS) if maximum >= size)
        else:
            if size > 8 or (raw_dlc and (size != 8 or not re.fullmatch(rb"[9A-Fa-f]", raw_dlc))):
                return None
            dlc = int(raw_dlc, 16) if raw_dlc else size
    return Frame(interface.decode("utf-8", "replace"), cid & 0x1FFFFFFF, extended,
                 fd, error, remote is not None, dlc, flags,
                 {b"R": "RX", b"T": "TX"}.get(direction, "UNKNOWN"), payload)


def sample_kind(line):
    if DROP.fullmatch(line):
        return "drop"
    if line.strip().startswith(b"("):
        return "frame"
    return "input_issue"
