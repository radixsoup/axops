"""AXOPS operator commands. Offline paths do not open CAN sockets."""
import argparse
import json
import math
import os
import platform
import queue
import shutil
import signal
import sqlite3
import sys
import tempfile
import threading
import time
from contextlib import ExitStack
from dataclasses import replace
from importlib import metadata
from pathlib import Path

from . import SCHEMA, UPSTREAM, VERSION
from .diagnostics import Engine, bus_findings, exit_code
from .frames import DROP, NS, Sample
from .profile import ConfigurationError, label, load_profile, valid_iface
from .sources import CaptureError, link_snapshot, live_samples, log_samples, receive_permission
from .storage import (CaptureWriter, IntegrityError, StorageLimit, json_bytes, loss_scope,
                      open_capture, read_json, submit_mark, write_json)
from .workflows import analyze_capture, export_raw, finalize_analysis, replay_capture


def seconds(value):
    try:
        parsed = float(value.removesuffix("s"))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected seconds, e.g. 2.5 or 2.5s") from exc
    if not math.isfinite(parsed) or not 0 <= parsed <= 1e9:
        raise argparse.ArgumentTypeError("seconds must be finite, between 0 and 1000000000")
    return round(parsed * NS)


def speed(value):
    try:
        rate = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected a replay multiplier") from exc
    if not math.isfinite(rate) or rate < 0 or 0 < rate < 0.01:
        raise argparse.ArgumentTypeError("speed must be 0 or a finite multiplier of at least 0.01")
    return rate


def size(value):
    try:
        amount = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected an integer number of bytes") from exc
    if not 16384 <= amount <= 2**44:
        raise argparse.ArgumentTypeError("capacity must be between 16384 and 17592186044416 bytes")
    return amount


def source_args(parser):
    parser.add_argument("--profile", type=Path, required=True, help="reviewed asset profile (JSON)")
    parser.add_argument("--interface", action="append", help="select a profile interface; repeat as needed")
    parser.add_argument("--input", type=Path, help="read a candump log instead of SocketCAN")
    parser.add_argument("--duration", type=seconds, help="observation window, e.g. 3s")
    parser.add_argument("--synthetic", action="store_true",
                        help="declare complete synthetic log input for timeout testing")


def presentation_args(parser, formats=("text", "json")):
    parser.add_argument("--format", choices=formats, default=formats[0])


def selection(profile, args):
    names = tuple(args.interface or profile.interfaces)
    if len(set(names)) != len(names) or any(name not in profile.interfaces for name in names):
        raise ConfigurationError("Interfaces must be distinct and declared in the profile")
    joint = getattr(args, "joint", None)
    if joint and not any(key[0] in names and joint in key[1:] for key in profile.motors):
        raise ConfigurationError(f"No configured joint or subsystem matches {joint!r}")
    return names


def print_json(data):
    print(json_bytes(data).decode("utf-8"))


def human(report):
    if "joints" not in report:
        return json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)
    lines = [
        f"AXOPS {report['mode']}  {report['asset_id']}  rev {report['profile_revision']}",
        f"Window {report['start_ns'] / NS:.3f}–{report['end_ns'] / NS:.3f} s  "
        f"Interfaces {', '.join(report['interfaces'])}",
    ]
    for joint in report["joints"]:
        state = joint["last_response"] or {}
        last = state.get("elapsed_ns")
        values = []
        for name in ("position_rad", "velocity_rad_s", "reported_torque_nm", "mosfet_c", "motor_c"):
            value = state.get(name)
            values.append("--" if value is None else f"{value:.3g}")
        lines.extend([
            f"{joint['interface']}/{joint['subsystem']}/{joint['joint']}  {joint['freshness']}  "
            f"cmd={joint['command_count']} rx={joint['response_count']}",
            f"  pos={values[0]} rad vel={values[1]} rad/s tau={values[2]} Nm "
            f"MOS={values[3]} C motor={values[4]} C",
            f"  {state.get('status', 'UNKNOWN')}  Last response "
            + ("--" if last is None else f"{last / NS:.6f} s"),
        ])
    for finding in report["findings"]:
        target = "/".join(finding[key] for key in ("interface", "subsystem", "joint") if finding[key])
        lines.append(f"{finding['status']:7} {finding['rule']} {target}")
        if finding["status"] != "PASS":
            lines.extend(["  " + finding["next_check"],
                          "  " + json.dumps(finding["evidence"], ensure_ascii=False, sort_keys=True)])
    if report.get("incident"):
        incident = report["incident"]
        lines.append(f"Incident {incident['id']}  Triggers {len(incident['triggers'])}")
        if incident["pre_truncated"] or incident["post_truncated"]:
            lines.append(f"  Truncated pre={incident['pre_truncated']} post={incident['post_truncated']}")
    if report.get("events"):
        lines.append("Timeline")
        lines.extend(f"  {event['elapsed_ns'] / NS:.6f} s  "
                     f"{event.get('rule', 'manual')}  {event.get('status', event.get('label', ''))}"
                     for event in report["events"])
    return "\n".join(lines)


def output(report, args):
    if getattr(args, "output", None):
        write_json(args.output, report)
    if args.format == "text":
        print(human(report))
    else:
        print_json(report)


def doctor(args):
    profile = load_profile(args.profile) if args.profile else None
    if args.interface and any(not valid_iface(name) for name in args.interface):
        raise ConfigurationError("Invalid interface name")
    names = selection(profile, args) if profile else tuple(args.interface or ())
    links, problem = link_snapshot(names)
    checks = []
    permission = {}
    for name, link in links.items():
        checks.extend(bus_findings(profile.asset_id if profile else None, name, link))
        if link and not link.get("unavailable"):
            permission[name] = receive_permission(name)
    free, writable, storage_error = None, False, None
    path = args.destination
    while not path.exists() and path.parent != path:
        path = path.parent
    try:
        free = shutil.disk_usage(path).free
        with tempfile.TemporaryFile(dir=path):
            writable = True
    except OSError as exc:
        storage_error = str(exc)
    dependencies = {name: shutil.which(name) for name in ("candump", "ip")}
    linux = platform.system() == "Linux"
    try:
        installed_openarm = metadata.version("openarm-can")
    except metadata.PackageNotFoundError:
        installed_openarm = None
    report = {
        "schema_version": SCHEMA, "software_version": VERSION, "mode": "PASSIVE",
        "platform": platform.platform(), "python": platform.python_version(),
        "live_supported": linux and all(dependencies.values()), "dependencies": dependencies,
        "asset_id": profile.asset_id if profile else None,
        "profile_valid": True if profile else None, "links": links, "link_query_error": problem,
        "receive_permission": permission, "findings": checks, "upstream_reference": UPSTREAM,
        "installed_openarm_python_version": installed_openarm,
        "storage": {"requested": str(args.destination), "tested_directory": str(path),
                    "free_bytes": free, "writable": writable, "error": storage_error},
    }
    output(report, args)
    if not writable or (linux and (problem or not all(dependencies.values()))):
        return 3
    if any(test["status"] == "FAIL" for test in permission.values()):
        return 3
    result = exit_code(checks)
    return result or (0 if links else 5)


def make_source(args, names, stack, *, duration, speed_value=0):
    if args.synthetic and args.input is None:
        raise ConfigurationError("--synthetic requires --input")
    if args.input:
        file = stack.enter_context(args.input.open("rb"))
        return log_samples(file, duration_ns=duration, speed=speed_value)
    source = live_samples(names, duration_ns=duration)
    stack.callback(source.close)
    return source


def live_summary(args, *, monitor=False):
    profile = load_profile(args.profile)
    names = selection(profile, args)
    duration = args.duration if monitor or args.duration is not None else 3 * NS
    if duration == 0:
        raise ConfigurationError("--duration must be positive")
    displayed = queue.Queue(maxsize=1)
    worker = None
    with ExitStack() as stack:
        events_file = (stack.enter_context(args.events.open("xb"))
                       if monitor and args.events else None)

        def event(item):
            if events_file:
                events_file.write(json_bytes(item) + b"\n")
                events_file.flush()

        engine = Engine(profile, interfaces=names, joint=args.joint, sink=event,
                        loss_observable=(args.synthetic or args.input is None))
        if args.input is None:
            links, _ = link_snapshot(names)
            engine.advance(Sample(0, time.time_ns(), "bus_snapshot", json_bytes(links)))
        else:
            with args.input.open("rb") as file:
                engine.lossy_interfaces.update(loss_scope(log_samples(file, duration_ns=duration)))
        source = make_source(args, names, stack, duration=duration)
        next_update = 0
        if monitor:
            def display():
                while True:
                    snapshot = displayed.get()
                    if snapshot is None:
                        return
                    print(human(snapshot) if args.format == "text" else
                          json_bytes(snapshot).decode("utf-8"), flush=True)
            worker = threading.Thread(target=display, daemon=True)
            worker.start()
        try:
            for sequence, sample in enumerate(source, 1):
                engine.advance(replace(sample, seq=sequence))
                if monitor and engine.now >= next_update:
                    snapshot = engine.report(engine.now, current=True)
                    snapshot["mode"] = "OFFLINE" if args.input else "PASSIVE"
                    next_update = engine.now + args.interval
                    try:
                        displayed.put_nowait(snapshot)
                    except queue.Full:
                        pass
        finally:
            if worker is not None:
                # Acquisition has already stopped. Complete any display writes in order.
                displayed.put(None)
                worker.join()
        result = engine.report(engine.now)
    result["mode"] = "OFFLINE" if args.input else "PASSIVE"
    output(result, args)
    return exit_code(result["findings"])


def collect_marks(folder, writer, elapsed):
    processed = []
    for path in sorted(folder.glob("*.json")):
        mark = read_json(path)
        writer.append(Sample(elapsed, time.time_ns(), "manual", json_bytes(mark)))
        processed.append(path)
    if processed:
        writer.flush()
        for path in processed:
            path.unlink()


def record(args):
    profile = load_profile(args.profile)
    names = selection(profile, args)
    if args.duration == 0 or args.progress == 0:
        raise ConfigurationError("--duration and --progress must be positive")
    if args.input_speed and not args.input:
        raise ConfigurationError("--input-speed requires --input")
    if args.output.exists():
        raise ConfigurationError("Record output directory must not exist")
    status, detail, code = "complete", None, 0
    frames = drops = elapsed = next_progress = 0
    storage_failed = False
    acquisition_start = time.monotonic_ns()
    with ExitStack() as stack:
        source = make_source(args, names, stack, duration=args.duration, speed_value=args.input_speed)
        writer = CaptureWriter(args.output, profile, names, "candump-log" if args.input else "socketcan",
                               args.max_bytes, args.synthetic or args.input is None)
        inbox = args.output / "marks"
        inbox.mkdir(mode=0o700)
        try:
            if args.input is None:
                links, _ = link_snapshot(names)
                writer.append(Sample(0, time.time_ns(), "bus_snapshot", json_bytes(links)))
            for sample in source:
                writer.append(sample)
                elapsed = sample.elapsed_ns
                if sample.kind == "frame":
                    frames += 1
                elif sample.kind == "drop":
                    drops += int(DROP.fullmatch(sample.raw)[1])
                if elapsed >= next_progress:
                    collect_marks(inbox, writer, elapsed)
                    print(f"RECORDING PASSIVE  {elapsed / NS:.2f}s  frames={frames} "
                          f"reported_drops={drops}  committed_records={writer.count}",
                          file=sys.stderr, flush=True)
                    next_progress = elapsed + args.progress
        except KeyboardInterrupt:
            status, code = "interrupted", 130
        except (OSError, sqlite3.Error, CaptureError, StorageLimit, ValueError) as exc:
            storage_failed = isinstance(exc, (sqlite3.Error, StorageLimit))
            status, detail, code = "failed", str(exc), 3
        finally:
            if hasattr(source, "close"):
                source.close()
            sealed = inbox.with_name(".sealed-marks")
            try:
                inbox.rename(sealed)
                if not storage_failed:
                    collect_marks(sealed, writer, elapsed)
                    sealed.rmdir()
                    writer.flush()
            except (OSError, sqlite3.Error, StorageLimit, ValueError) as exc:
                status, detail, code = "failed", str(exc), 3
            writer.meta["acquisition_wall_duration_ns"] = time.monotonic_ns() - acquisition_start
            writer.finish(status, detail)
    print(f"FINALIZING PASSIVE  {writer.count} committed records  {status}", file=sys.stderr)
    incidents = []
    try:
        incidents = finalize_analysis(args.output, args.pre_trigger, args.post_trigger,
                                      not args.no_auto_trigger)
    except (OSError, sqlite3.Error, ValueError, IntegrityError) as exc:
        detail, code = f"Capture saved; analysis or bundle creation failed: {exc}", 3
    report = {"schema_version": SCHEMA, "mode": "PASSIVE", "path": str(args.output),
              "status": status, "detail": detail, "manifest": writer.meta,
              "incidents": [str(incident) for incident in incidents]}
    if args.format == "json":
        print_json(report)
    else:
        print(human(report))
    return code


def analyze(args):
    if args.start is not None and args.end is not None and args.start > args.end:
        raise ConfigurationError("--start must be before --end")
    with open_capture(args.capture, verify=False) as (meta, profile, _):
        allowed = selection(profile, args)
        interfaces = tuple(args.interface or meta["interfaces"])
        if args.interface and any(name not in meta["interfaces"] for name in allowed):
            raise ConfigurationError("Requested interface was not recorded")
        if args.joint and not any(key[0] in interfaces and args.joint in key[1:] for key in profile.motors):
            raise ConfigurationError("Requested joint was outside the captured interfaces")
    with ExitStack() as resources:
        timeline = (resources.enter_context(args.timeline.open("xb")) if args.timeline else None)
        report = analyze_capture(args.capture, interfaces=interfaces, joint=args.joint,
                                 start=args.start, end=args.end,
                                 sink=(lambda event: timeline.write(json_bytes(event) + b"\n"))
                                 if timeline else None)
    output(report, args)
    if report["integrity"]["status"] in {"recording", "failed"}:
        return 3
    return exit_code(report["findings"])


def replay(args):
    if args.start is not None and args.end is not None and args.start > args.end:
        raise ConfigurationError("--start must be before --end")
    replay_capture(args.capture, speed=args.speed, start=args.start, end=args.end, emit=print_json)
    return 0


def export(args):
    if args.output:
        with args.output.open("xb") as file:
            export_raw(args.capture, file)
    else:
        export_raw(args.capture, sys.stdout.buffer)
    return 0


def config(args):
    output(load_profile(args.profile).data, args)
    return 0


def mark(args):
    result = submit_mark(args.capture, label(args.label, "mark label"))
    print_json(result)
    return 0


def parser():
    cli = argparse.ArgumentParser(prog="axops", description="Passive OpenArm diagnostics and flight recording")
    cli.add_argument("--version", action="version", version=f"AXOPS {VERSION}")
    commands = cli.add_subparsers(dest="command", required=True)
    check = commands.add_parser("doctor", help="Inspect OS, SocketCAN, profile and storage")
    check.set_defaults(run=doctor)
    check.add_argument("--profile", type=Path)
    check.add_argument("--interface", action="append")
    check.add_argument("--destination", type=Path, default=Path("."))
    presentation_args(check)
    for name in ("inspect", "monitor"):
        cmd = commands.add_parser(name, help="Observe joints without sending CAN")
        cmd.set_defaults(run=live_summary if name == "inspect" else lambda a: live_summary(a, monitor=True))
        source_args(cmd)
        cmd.add_argument("--joint", help="joint or subsystem name")
        cmd.add_argument("--output", type=Path, help="write final JSON report")
        presentation_args(cmd)
        if name == "monitor":
            cmd.add_argument("--events", type=Path, help="exclusive-create JSONL event output")
            cmd.add_argument("--interval", type=seconds, default=NS, help="display update period")
    rec = commands.add_parser("record", help="Store a continuous passive session and extract incidents")
    rec.set_defaults(run=record)
    source_args(rec)
    rec.add_argument("--output", type=Path, required=True, help="new capture directory")
    rec.add_argument("--max-bytes", type=size, default=1024**3, help="main SQLite file capacity")
    rec.add_argument("--pre-trigger", type=seconds, default=60 * NS)
    rec.add_argument("--post-trigger", type=seconds, default=30 * NS)
    rec.add_argument("--progress", type=seconds, default=NS)
    rec.add_argument("--input-speed", type=speed, default=0, help="pace file import at this multiplier")
    rec.add_argument("--no-auto-trigger", action="store_true", help="extract only manually marked incidents")
    presentation_args(rec, ("json", "text"))
    for name in ("analyze", "report"):
        cmd = commands.add_parser(name, help="Verify and analyze a capture directory or incident")
        cmd.set_defaults(run=analyze)
        cmd.add_argument("capture", type=Path)
        cmd.add_argument("--joint")
        cmd.add_argument("--interface", action="append")
        cmd.add_argument("--start", type=seconds)
        cmd.add_argument("--end", type=seconds)
        cmd.add_argument("--timeline", type=Path, help="full JSONL timeline; path must not exist")
        cmd.add_argument("--output", type=Path, help="write JSON report")
        presentation_args(cmd)
    play = commands.add_parser("replay", help="Replay captured records as JSONL without connecting to CAN")
    play.set_defaults(run=replay)
    play.add_argument("capture", type=Path)
    play.add_argument("--speed", type=speed, default=0, help="0 for full speed; 1 for recorded timing")
    play.add_argument("--start", type=seconds)
    play.add_argument("--end", type=seconds)
    raw = commands.add_parser("export", help="Export original candump lines")
    raw.set_defaults(run=export)
    raw.add_argument("capture", type=Path)
    raw.add_argument("--output", type=Path)
    validate = commands.add_parser("config", help="Validate and show an asset profile")
    validate.set_defaults(run=config)
    validate.add_argument("--profile", type=Path, required=True)
    presentation_args(validate, ("json", "text"))
    operator = commands.add_parser("mark", help="Submit a manual trigger to a running capture")
    operator.set_defaults(run=mark)
    operator.add_argument("capture", type=Path)
    operator.add_argument("--label", required=True)
    return cli


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    if getattr(args, "interval", 1) == 0:
        cli.error("--interval must be positive")
    try:
        return args.run(args)
    except KeyboardInterrupt:
        return 130
    except ConfigurationError as exc:
        print(f"axops: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError, sqlite3.Error, CaptureError, IntegrityError, StorageLimit) as exc:
        print(f"axops: {exc}", file=sys.stderr)
        return 3
