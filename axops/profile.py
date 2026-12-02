"""Versioned asset profiles and reviewed response expectations."""
import json
import math
import re
from dataclasses import dataclass
from typing import Optional


class ConfigurationError(ValueError):
    pass


# Derived from openarm_can include/openarm/damiao_motor/dm_motor_constants.hpp.
# Copyright 2025 Enactic, Inc. Licensed under Apache-2.0. See THIRD_PARTY.md.
MOTOR_LIMITS = {
    "DM3507": (12.5, 50, 5), "DM4310": (12.5, 30, 10), "DM4310_48V": (12.5, 50, 10),
    "DM4340": (12.5, 10, 28), "DM4340_48V": (12.5, 10, 28), "DM6006": (12.5, 45, 20),
    "DM8006": (12.5, 45, 40), "DM8009": (12.5, 45, 54), "DM10010L": (12.5, 25, 200),
    "DM10010": (12.5, 20, 200), "DMH3510": (12.5, 280, 1), "DMH6215": (12.5, 45, 10),
    "DMG6220": (12.5, 45, 10),
}
UPSTREAM_LIMITS = "openarm_can@bfd4e52194aefe38389fa6e670be3738136facb9:dm_motor_constants.hpp"
OFFSETS = {"mit": 0, "posvel": 0x100, "vel": 0x200, "posforce": 0x300}
IFACE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,14}\Z")


def valid_iface(name):
    return isinstance(name, str) and name != "any" and bool(IFACE.fullmatch(name))


def require(condition, message):
    if not condition:
        raise ConfigurationError(message)


def label(value, field):
    require(isinstance(value, str) and 0 < len(value.strip()) <= 256
            and value.isprintable(), f"{field} must be a non-empty printable string")
    return value


def can_id(value, extended):
    try:
        number = int(value, 0) if isinstance(value, str) else value
        require(type(number) is int and 0 <= number <= (0x1FFFFFFF if extended else 0x7FF),
                "CAN ID must be within the selected frame format")
    except (ValueError, TypeError) as exc:
        raise ConfigurationError(f"Invalid CAN ID {value!r}") from exc
    return number


def number(value, field, maximum=1e9):
    require(type(value) in (int, float) and 0 < value <= maximum and math.isfinite(value),
            f"{field} must be finite and positive (at most {maximum})")
    return value


@dataclass(frozen=True)
class Motor:
    interface: str
    subsystem: str
    joint: str
    model: str
    protocol: str
    command_id: int
    response_id: int
    extended: bool
    modes: tuple
    limits: Optional[tuple]
    limits_source: Optional[str]
    echo_id: Optional[int]
    timeout_ns: Optional[int]
    stale_ns: Optional[int]
    expectation_source: Optional[str]
    expected_commands: tuple
    topology_order: int
    decode_register_replies: bool

    @property
    def key(self):
        return self.interface, self.subsystem, self.joint


class Profile:
    def __init__(self, data):
        require(isinstance(data, dict) and type(data.get("schema_version")) is int
                and data["schema_version"] == 1, "profile schema_version must be 1")
        self.data = data
        self.asset_id = label(data.get("asset_id"), "asset_id")
        label(data.get("model"), "model")
        label(data.get("revision"), "revision")
        interfaces = data.get("interfaces")
        require(isinstance(interfaces, list) and interfaces and all(map(valid_iface, interfaces))
                and len(set(interfaces)) == len(interfaces) <= 16,
                "interfaces must contain 1–16 distinct Linux CAN interface names")
        self.interfaces = tuple(interfaces)
        entries = data.get("motors")
        require(isinstance(entries, list) and entries, "motors must be a non-empty list")
        self.motors = {}
        self.routes = {}
        self.aliases = {}
        positions = set()
        for entry in entries:
            motor = self._motor(entry)
            require(motor.key not in self.motors, f"Duplicate motor {motor.key}")
            position = (motor.interface, motor.subsystem, motor.topology_order)
            require(position not in positions, f"Duplicate topology position {position}")
            positions.add(position)
            self.motors[motor.key] = motor
            self._route(motor, motor.response_id, "response")
            alias = motor.interface, motor.extended, motor.command_id
            require(alias not in self.aliases, f"Conflicting command ID {alias}")
            self.aliases[alias] = motor
            for mode in motor.modes:
                cid = can_id(motor.command_id + OFFSETS[mode], motor.extended)
                self._route(motor, cid, mode)

    def _route(self, motor, cid, role):
        key = motor.interface, motor.extended, cid
        require(key not in self.routes and (key[1] or cid != 0x7FF),
                f"Conflicting CAN route {key}")
        self.routes[key] = motor, role

    def _motor(self, entry):
        require(isinstance(entry, dict), "Each motor must be an object")
        interface = entry.get("interface")
        require(interface in self.interfaces, f"Unregistered interface {interface!r}")
        subsystem = label(entry.get("subsystem"), "subsystem")
        joint = label(entry.get("joint"), "joint")
        model = label(entry.get("model"), "motor model")
        protocol = label(entry.get("protocol", "damiao"), "protocol")
        extended = entry.get("extended", False)
        require(type(extended) is bool, "extended must be boolean")
        cid = can_id(entry.get("command_id"), extended)
        rid = can_id(entry.get("response_id"), extended)
        modes = entry.get("modes", ["mit"] if protocol == "damiao" else [])
        require(isinstance(modes, list) and all(isinstance(m, str) and m in OFFSETS for m in modes)
                and len(set(modes)) == len(modes), "Invalid or repeated control mode")
        limits = MOTOR_LIMITS.get(model) if protocol == "damiao" else None
        source = UPSTREAM_LIMITS if limits else None
        if "limits" in entry:
            override = entry["limits"]
            require(isinstance(override, dict), "limits must be an object")
            limits = tuple(number(override.get(key), key) for key in ("position", "velocity", "torque"))
            source = label(override.get("source"), "limits.source")
        echo = entry.get("echo_id")
        require(echo is None or (type(echo) is int and 0 <= echo <= 15), "echo_id must be 0–15")
        expectation = entry.get("expectation", {})
        require(isinstance(expectation, dict), "expectation must be an object")
        expected = expectation.get("commands", [])
        require(isinstance(expected, list) and all(isinstance(x, str) and x in (*modes, "refresh")
                                                   for x in expected),
                "Invalid response expectation commands")
        timeout = expectation.get("response_ms")
        stale = expectation.get("stale_ms")
        if timeout is not None:
            require(expected, "A response timeout requires explicit expected command types")
        if expected:
            require(timeout is not None, "Expected commands require a response timeout")
        basis = None
        if timeout is not None or stale is not None:
            basis = label(expectation.get("source"), "expectation.source")
        order = entry.get("topology_order")
        require(type(order) is int and order >= 0, "topology_order must be a nonnegative integer")
        registers = entry.get("decode_register_replies", False)
        require(type(registers) is bool, "decode_register_replies must be boolean")
        return Motor(interface, subsystem, joint, model, protocol, cid, rid, extended, tuple(modes),
                     limits, source, echo,
                     max(1, round(number(timeout, "response_ms") * 1e6)) if timeout is not None else None,
                     max(1, round(number(stale, "stale_ms") * 1e6)) if stale is not None else None,
                     basis, tuple(expected), order, registers)


def load_profile(path):
    try:
        with path.open(encoding="utf-8") as file:
            return Profile(json.load(file, parse_constant=reject_constant, object_pairs_hook=unique_keys))
    except (OSError, ValueError) as exc:
        raise ConfigurationError(f"{path}: {exc}") from exc


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"Duplicate JSON key {key!r}")
        result[key] = value
    return result


def reject_constant(value):
    raise ConfigurationError(f"Invalid JSON number {value}")
