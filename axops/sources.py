"""Receive-only candump and iproute2 adapters, plus portable log input."""
import json
import os
import platform
import selectors
import shutil
import signal
import socket
import subprocess
import tempfile
import time

from .frames import NS, Sample, sample_kind, timestamp


class CaptureError(RuntimeError):
    pass


def link_snapshot(names=()):
    if platform.system() != "Linux" or not shutil.which("ip"):
        reason = "Linux iproute2 is unavailable"
        return {name: {"unavailable": reason} for name in names}, reason
    try:
        result = subprocess.run(
            ["ip", "-j", "-details", "-statistics", "link", "show"],
            capture_output=True, check=True, timeout=3,
        )
        links = {entry["ifname"]: entry for entry in json.loads(result.stdout)
                 if (entry.get("linkinfo") or {}).get("info_kind") in {"can", "vcan", "vxcan"}
                 or entry.get("link_type") == "can"}
        return ({name: links.get(name) for name in names} if names else links), None
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {name: {"unavailable": str(exc)} for name in names}, str(exc)


def receive_permission(name):
    if not hasattr(socket, "AF_CAN") or not hasattr(socket, "CAN_RAW"):
        return {"status": "UNKNOWN", "detail": "SocketCAN is unavailable"}
    try:
        with socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW) as sock:
            sock.bind((name,))
        return {"status": "PASS", "detail": "Receive socket opened and bound"}
    except OSError as exc:
        return {"status": "FAIL", "detail": str(exc)}


def log_samples(file, *, duration_ns=None, speed=0):
    wall_start = last_wall = None
    elapsed = 0
    start = time.monotonic_ns()
    for line in file:
        wall = timestamp(line)
        if wall is not None:
            if wall_start is None:
                wall_start = wall
            proposed = max(elapsed, wall - wall_start)
            if duration_ns is not None and proposed > duration_ns:
                yield Sample(duration_ns, None, "tick", b"")
                return
            elapsed = proposed
            if speed:
                left = elapsed / speed - (time.monotonic_ns() - start)
                if left > 0:
                    time.sleep(left / NS)
            if last_wall is not None and wall < last_wall:
                yield Sample(elapsed, wall, "clock_issue", f"timestamp {wall} < {last_wall}".encode())
            last_wall = wall
        yield Sample(elapsed, wall, sample_kind(line), line)


def candump_arguments(names):
    return ["candump", "-L", "-d", "-x", *[name + ",0:0,#1FFFFFFF" for name in names]]


def live_samples(names, *, duration_ns=None, tick_ns=200_000_000):
    if platform.system() != "Linux" or not shutil.which("candump"):
        raise CaptureError("Live capture requires Linux SocketCAN and can-utils (candump)")
    start = time.monotonic_ns()
    clock_epoch = time.time_ns() - start
    last_wall = {}
    pending = b""
    with tempfile.TemporaryFile() as errors, selectors.DefaultSelector() as selector:
        with subprocess.Popen(candump_arguments(names), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=errors, start_new_session=True) as proc:
            try:
                selector.register(proc.stdout, selectors.EVENT_READ)
                next_tick = tick_ns
                while True:
                    now = time.monotonic_ns() - start
                    if duration_ns is not None and now >= duration_ns:
                        if proc.poll() is not None:
                            raise CaptureError("candump exited before capture deadline")
                        yield Sample(duration_ns, None, "tick", b"")
                        return
                    if now >= next_tick:
                        yield Sample(now, None, "tick", b"")
                        next_tick = now + tick_ns
                    wait = min(next_tick, duration_ns) if duration_ns is not None else next_tick
                    if not selector.select(max(0, wait - now) / NS):
                        continue
                    block = os.read(proc.stdout.fileno(), 65536)
                    elapsed = time.monotonic_ns() - start
                    if not block:
                        if pending:
                            yield Sample(elapsed, None, "input_issue", pending)
                        errors.seek(0)
                        detail = errors.read(4096).decode("utf-8", "replace").strip()
                        raise CaptureError(f"candump exited ({proc.wait(timeout=3)}): {detail or 'no details'}")
                    parts = (pending + block).splitlines(keepends=True)
                    if not parts[-1].endswith(b"\n"):
                        pending = parts.pop()
                    else:
                        pending = b""
                    if len(pending) > 1048576:
                        raise CaptureError("candump emitted an oversized line")
                    for line in parts:
                        if duration_ns is not None and elapsed > duration_ns:
                            break
                        wall = timestamp(line)
                        if wall is not None:
                            name = line.split(None, 2)[1]
                            preceding = last_wall.get(name)
                            offset = time.time_ns() - time.monotonic_ns() - clock_epoch
                            if abs(offset) > 100_000_000:
                                yield Sample(elapsed, wall, "clock_issue",
                                             f"host wall/monotonic offset changed by {offset} ns".encode())
                                clock_epoch += offset
                            if preceding is not None and wall < preceding:
                                yield Sample(elapsed, wall, "clock_issue",
                                             f"{name!r}: timestamp {wall} < {preceding}".encode())
                            last_wall[name] = wall
                        yield Sample(elapsed, wall, sample_kind(line), line)
            finally:
                if proc.poll() is None:
                    try:
                        proc.send_signal(signal.SIGINT)
                        proc.wait(timeout=2)
                    except ProcessLookupError:
                        pass
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
