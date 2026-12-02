"""Shared observation rules for live sessions and deterministic replay."""
import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

from . import DECODER, RULES, SCHEMA, UPSTREAM, VERSION
from .frames import DROP, parse
from .protocol import SERVICE, command, register, state

NEXT = {
    "DR-001": "Check the profile interface name and adapter presence.",
    "DR-002": "Check the adapter and interface state with the operator.",
    "DR-003": "Check bus state, termination, wiring and error counters.",
    "DR-004": "Review bus error counters and transceiver conditions.",
    "DR-101": "Check the expected traffic, local harness, connector, motor power and IDs.",
    "DR-102": "Compare the observed ID with the current profile and other bus users.",
    "DR-103": "Cross-check the reported status with motor documentation and indicator.",
    "DR-104": "Review the original frame, protocol and capture completeness.",
    "DR-105": "Verify the configured payload echo ID and the wiring/configuration.",
    "DATA-005": "Check host clock changes and cross-interface timestamp ordering.",
    "CORE-108": "Review capture loss and host load before diagnosing missing responses.",
}


def finding(rule, status, asset, at=0, interface=None, motor=None, **evidence):
    return {
        "rule": rule, "rule_version": RULES, "status": status, "asset_id": asset,
        "interface": motor.interface if motor else interface,
        "subsystem": motor.subsystem if motor else None, "joint": motor.joint if motor else None,
        "elapsed_ns": at, "evidence": evidence, "next_check": NEXT[rule],
        "confirmed_cause": None,
    }


def exit_code(findings):
    statuses = {item["status"] for item in findings}
    return next((code for status, code in (("FAIL", 1), ("WARN", 4), ("UNKNOWN", 5))
                 if status in statuses), 0)


@dataclass
class Axis:
    command_rx: int = 0
    eligible_commands: int = 0
    response_rx: int = 0
    last_command: Optional[dict] = None
    last_response: Optional[dict] = None
    latest_fault: Optional[int] = None
    pending: Optional[dict] = None
    gap: Optional[dict] = None
    closed_gaps: int = 0
    max_response_interval_ns: Optional[int] = None
    minmax: dict = field(default_factory=dict)


class Engine:
    def __init__(self, profile, *, interfaces=None, joint=None, loss_observable=False,
                 sink=None, start_ns=0):
        self.profile = profile
        self.interfaces = tuple(interfaces if interfaces is not None else profile.interfaces)
        self.axes = {key: Axis() for key in profile.motors
                     if key[0] in self.interfaces and (joint is None or joint in key[1:])}
        self.loss_observable = loss_observable
        self.lossy_interfaces = set()
        self.sink = sink or (lambda item: None)
        self.start_ns = start_ns
        self.now = start_ns
        self.next_due = None
        self.counts = Counter()
        self.unknown_ids = Counter()
        self.latest = {}
        self.worst = {}
        self.seen_conditions = set()
        self.decoded = None
        self.bus = {}

    def emit(self, rule, status, sample=None, motor=None, interface=None, **evidence):
        if sample is not None:
            evidence.update(frame_sequence=sample.seq, wall_ns=sample.wall_ns)
        item = finding(rule, status, self.profile.asset_id, self.now, interface, motor, **evidence)
        self.remember(item)
        self.sink(item)
        return item

    def remember(self, item):
        key = item["rule"], item["interface"], item["subsystem"], item["joint"]
        self.latest[key] = item
        levels = {"PASS": 0, "SKIP": 0, "UNKNOWN": 1, "WARN": 2, "FAIL": 3}
        previous = self.worst.get(key)
        if previous is None or levels[item["status"]] >= levels[previous["status"]]:
            self.worst[key] = item

    def quality(self, interface, **evidence):
        self.lossy_interfaces.add(interface)
        self.emit("CORE-108", "WARN", interface=interface, **evidence)

    def health_known(self, interface):
        return (self.loss_observable and None not in self.lossy_interfaces
                and interface not in self.lossy_interfaces)

    def _expire(self, through):
        if self.next_due is None or through < self.next_due:
            return
        self.next_due = None
        due = []
        for key, axis in self.axes.items():
            pending = axis.pending
            if pending is None:
                continue
            if pending["deadline_ns"] > through:
                self._schedule(pending["deadline_ns"])
                continue
            due.append((pending["deadline_ns"], key, axis, pending))
        for _, key, axis, pending in sorted(due):
            motor = self.profile.motors[key]
            axis.pending = None
            self.now = pending["deadline_ns"]
            confirmed = self.health_known(key[0])
            axis.gap = {**pending, "status": "FAIL" if confirmed else "UNKNOWN"}
            self.emit(
                "DR-101", axis.gap["status"], motor=motor, **pending,
                loss_observable=confirmed,
                same_bus_other_joints_responding=sum(
                    a.last_response is not None and a.last_response["elapsed_ns"] >= pending["command_ns"]
                    for k, a in self.axes.items() if k[0] == key[0] and k != key),
            )

    def _schedule(self, deadline):
        if self.next_due is None or deadline < self.next_due:
            self.next_due = deadline

    def advance(self, sample):
        self.decoded = None
        # A drop notice can refer to data preceding the notice itself.
        if sample.kind == "drop":
            match = DROP.fullmatch(sample.raw)
            if match:
                interface = match[2].decode("utf-8", "replace")
                self.lossy_interfaces.add(interface)
                self.counts["reported_socket_drops"] += int(match[1])
        previous = self.now
        if sample.elapsed_ns < previous:
            self.lossy_interfaces.add(None)
        target = max(previous, sample.elapsed_ns)
        if sample.kind in {"input_issue", "clock_issue"}:
            self.lossy_interfaces.add(None)
        if sample.kind == "frame":
            frame = parse(sample.raw)
            if frame is None:
                self.lossy_interfaces.add(None)
        self._expire(target - 1)
        self.now = target
        if sample.kind == "drop" and match:
            self.quality(interface, dropped=int(match[1]), cumulative=int(match[3]),
                         sequence=sample.seq)
        elif sample.kind == "clock_issue":
            self.counts["clock_issues"] += 1
            self.emit("DATA-005", "WARN", sample, detail=sample.raw.decode("utf-8", "replace"))
        elif sample.kind == "input_issue":
            self.counts["unparsed_lines"] += 1
            self.quality(None, sequence=sample.seq, detail="unparsed capture input")
        elif sample.kind == "manual":
            self.sink({"kind": "manual", "asset_id": self.profile.asset_id,
                       "elapsed_ns": self.now, "sequence": sample.seq, **json.loads(sample.raw)})
        elif sample.kind == "bus_snapshot":
            captured_links = json.loads(sample.raw)
            self.bus.update(captured_links)
            for name, link in captured_links.items():
                for item in bus_findings(self.profile.asset_id, name, link, self.now):
                    self.remember(item)
                    if item["status"] in {"FAIL", "WARN"}:
                        self.sink(item)
        elif sample.kind == "frame":
            if frame is None:
                self.counts["unsupported_frames"] += 1
                self.quality(None, sequence=sample.seq, detail="unsupported or malformed log frame")
            elif frame.interface in self.interfaces:
                self._frame(frame, sample)
        return self.decoded

    def _frame(self, frame, sample):
        self.counts["frames"] += 1
        if frame.error:
            self.counts["bus_error_frames"] += 1
            if frame.can_id & 0x40:
                self.emit("DR-003", "FAIL", sample, interface=frame.interface,
                          error_mask=frame.can_id, event="bus_off")
            if frame.can_id & 0x100:
                self.emit("DR-003", "PASS", sample, interface=frame.interface,
                          error_mask=frame.can_id, event="restarted")
            if frame.can_id & 0x04 and len(frame.payload) >= 2:
                if frame.payload[1] & 0x30:
                    self.emit("DR-004", "WARN", sample, interface=frame.interface,
                              controller_flags=frame.payload[1], event="error_passive")
                if frame.payload[1] & 0x40:
                    self.emit("DR-004", "PASS", sample, interface=frame.interface,
                              controller_flags=frame.payload[1], event="error_active")
            return
        route = self.profile.routes.get((frame.interface, frame.extended, frame.can_id))
        data = frame.payload
        if frame.can_id == 0x7FF and not frame.extended:
            if len(data) != 8 or data[2] not in SERVICE or frame.rtr:
                self._anomaly("DR-104", sample, frame, reason="unrecognized DaMiao service frame")
                return
            decoded = register(data, SERVICE[data[2]])
            motor = self.profile.aliases.get((frame.interface, False, decoded["target_command_id"]))
            if motor is None:
                self._anomaly("DR-102", sample, frame, target_id=decoded["target_command_id"])
                return
            route = motor, "service"
        if route is None:
            key = (frame.interface, frame.extended, frame.can_id)
            self.unknown_ids[key] += 1
            self._anomaly("DR-102", sample, frame)
            return
        motor, role = route
        axis = self.axes.get(motor.key)
        if axis is None:
            return
        if motor.protocol != "damiao":
            self.counts["unsupported_protocol"] += 1
            return
        if frame.rtr or len(data) != (4 if role == "vel" else 8):
            self._anomaly("DR-104", sample, frame, motor, expected_bytes=4 if role == "vel" else 8)
            return
        if role == "response":
            if (motor.decode_register_replies and data[2] in (0x33, 0x55)
                    and int.from_bytes(data[:2], "little") == motor.command_id):
                decoded = register(data, "register_reply")
            else:
                decoded = state(data, motor)
        elif role != "service":
            decoded = command(data, role, motor)
            if decoded is None:
                self._anomaly("DR-104", sample, frame, motor, reason="invalid numeric control value")
                return
        decoded.update(interface=motor.interface, subsystem=motor.subsystem, joint=motor.joint,
                       model=motor.model, elapsed_ns=self.now, wall_ns=sample.wall_ns,
                       frame_sequence=sample.seq)
        self.decoded = decoded
        if decoded["kind"] == "state":
            self._response(axis, motor, frame, sample, decoded)
        elif decoded["kind"] != "register_reply":
            self._command(axis, motor, decoded)

    def _anomaly(self, rule, sample, frame, motor=None, **evidence):
        self.counts[rule] += 1
        key = (rule, frame.interface, frame.can_id, frame.extended)
        if key not in self.seen_conditions:
            self.seen_conditions.add(key)
            self.emit(rule, "WARN", sample, motor, frame.interface, can_id=frame.can_id,
                      fd=frame.fd, extended=frame.extended, **evidence)

    def _command(self, axis, motor, decoded):
        axis.command_rx += 1
        axis.last_command = decoded
        if motor.timeout_ns is None or decoded["kind"] not in motor.expected_commands:
            return
        axis.eligible_commands += 1
        if axis.pending is None and axis.gap is None:
            deadline = self.now + motor.timeout_ns
            axis.pending = {"command_ns": self.now, "command_sequence": decoded["frame_sequence"],
                            "deadline_ns": deadline, "response_timeout_ns": motor.timeout_ns,
                            "expectation_source": motor.expectation_source,
                            "command_type": decoded["kind"]}
            self._schedule(deadline)

    def _response(self, axis, motor, frame, sample, decoded):
        if motor.echo_id is not None and motor.echo_id != decoded["echo_id"]:
            decoded["quality"] = "IDENTITY_MISMATCH"
            self._anomaly("DR-105", sample, frame, motor, expected_echo=motor.echo_id,
                          observed_echo=decoded["echo_id"])
            return
        if axis.last_response:
            interval = self.now - axis.last_response["elapsed_ns"]
            axis.max_response_interval_ns = max(axis.max_response_interval_ns or 0, interval)
        axis.response_rx += 1
        axis.last_response = decoded
        axis.pending = None
        if axis.gap is not None:
            self.emit("DR-101", "PASS", sample, motor, event="response_resumed",
                      gap_start_ns=axis.gap["deadline_ns"],
                      duration_ns=self.now - axis.gap["deadline_ns"])
            axis.closed_gaps += 1
            axis.gap = None
        for name in ("mosfet_c", "motor_c", "position_rad", "velocity_rad_s", "reported_torque_nm"):
            value = decoded[name]
            if value is not None:
                low, high = axis.minmax.get(name, (value, value))
                axis.minmax[name] = (min(low, value), max(high, value))
        code = decoded["status_code"]
        if code != axis.latest_fault:
            if decoded["fault"]:
                self.emit("DR-103", "FAIL", sample, motor, code=code, name=decoded["status"])
            elif decoded["fault"] is None:
                self.emit("DR-103", "UNKNOWN", sample, motor, code=code, name=decoded["status"])
            elif axis.latest_fault is not None and axis.latest_fault >= 8:
                self.emit("DR-103", "PASS", sample, motor, event="fault_cleared",
                          code=code, name=decoded["status"])
            axis.latest_fault = code

    def report(self, through, *, current=False):
        self._expire(through)
        self.now = max(self.now, through)
        findings = list((self.latest if current else self.worst).values())
        rows = []
        for key, axis in self.axes.items():
            motor = self.profile.motors[key]
            last = axis.last_response
            age = self.now - last["elapsed_ns"] if last is not None else None
            gap = axis.gap
            if gap is not None:
                if gap["status"] == "FAIL" and not self.health_known(key[0]):
                    gap = {**gap, "status": "UNKNOWN", "capture_quality_inconclusive": True}
                freshness = "MISSING" if gap["status"] == "FAIL" else "UNKNOWN"
            elif age is not None and motor.stale_ns is not None and age > motor.stale_ns:
                freshness = "STALE"
            else:
                freshness = "OBSERVED" if last else "UNOBSERVED"
            rows.append({
                "interface": key[0], "subsystem": key[1], "joint": key[2],
                "motor_model": motor.model, "topology_order": motor.topology_order,
                "command_id": motor.command_id, "response_id": motor.response_id,
                "command_count": axis.command_rx, "eligible_command_count": axis.eligible_commands,
                "response_count": axis.response_rx, "freshness": freshness, "response_age_ns": age,
                "last_response": last, "last_command": axis.last_command, "pending": axis.pending,
                "open_gap": gap, "closed_gaps": axis.closed_gaps,
                "max_response_interval_ns": axis.max_response_interval_ns, "observed_minmax": axis.minmax,
            })
            if not last and axis.gap is None:
                findings.append(finding("DR-101", "UNKNOWN", self.profile.asset_id, self.now, motor=motor,
                                        reason=("response_window_pending" if axis.pending
                                                else "no_eligible_command_observed"),
                                        commands=axis.command_rx,
                                        eligible_commands=axis.eligible_commands,
                                        response_timeout_ns=motor.timeout_ns,
                                        expectation_source=motor.expectation_source))
        if self.lossy_interfaces:
            findings = [
                {**item, "status": "UNKNOWN",
                 "evidence": {**item["evidence"], "capture_quality_inconclusive": True}}
                if item["rule"] == "DR-101" and item["status"] == "FAIL"
                and not self.health_known(item["interface"]) else item for item in findings
            ]
        return {
            "schema_version": SCHEMA, "software_version": VERSION, "decoder_version": DECODER,
            "rule_version": RULES, "upstream_commit": UPSTREAM, "mode": "PASSIVE",
            "asset_id": self.profile.asset_id, "profile_revision": self.profile.data["revision"],
            "interfaces": self.interfaces, "start_ns": self.start_ns, "end_ns": self.now,
            "counts": dict(self.counts), "joints": rows, "findings": findings, "bus": self.bus,
            "unknown_ids": [{"interface": iface, "extended": ext, "can_id": cid, "count": count}
                            for (iface, ext, cid), count in sorted(self.unknown_ids.items())],
            "loss_observable": self.loss_observable,
            "loss_affected_interfaces": sorted(x or "*" for x in self.lossy_interfaces),
        }


def bus_findings(asset, name, link, at=0):
    if link is None:
        return [finding("DR-001", "FAIL", asset, at, name, exists=False)]
    if link.get("unavailable"):
        return [finding("DR-001", "UNKNOWN", asset, at, name, detail=link["unavailable"])]
    flags = link.get("flags")
    info = (link.get("linkinfo") or {}).get("info_data") or {}
    bus = info.get("state")
    return [
        finding("DR-001", "PASS", asset, at, name, exists=True),
        finding("DR-002", "UNKNOWN" if flags is None else "PASS" if "UP" in flags else "FAIL",
                asset, at, name, flags=flags),
        finding("DR-003", "UNKNOWN" if bus is None else "FAIL" if bus == "BUS-OFF" else "PASS",
                asset, at, name, bus_state=bus),
        finding("DR-004", "UNKNOWN" if bus is None else "WARN" if bus == "ERROR-PASSIVE" else "PASS",
                asset, at, name, bus_state=bus),
    ]
