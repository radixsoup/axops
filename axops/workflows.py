"""Offline analysis, trigger grouping and portable Incident Bundles."""
import json
import os
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .diagnostics import Engine
from .frames import NS, parse
from .storage import (DB, create_db, file_hash, json_bytes, loss_scope, open_capture, rows,
                      write_json)

TRIGGERS = {"DR-003", "DR-101", "DR-103"}


def analyze_capture(folder, *, joint=None, interfaces=None, start=None, end=None,
                    sink=None, event_limit=100, verify=True):
    with open_capture(folder, verify=verify) as (meta, profile, db):
        first = max(meta.get("start_ns", 0), start if start is not None else 0)
        last = min(meta["end_ns"], end if end is not None else meta["end_ns"])
        if first > last:
            raise ValueError("Requested window is outside the capture")
        affected = loss_scope(rows(db, first, last))
        events = []
        event_counts = Counter()
        seen = set()

        def consume(item):
            # Preserve condition transitions and manual events; coalesce duplicate BUS-OFF snapshots.
            if item.get("rule") in {"DR-003", "DR-004"}:
                key = item["rule"], item["interface"]
                phase = key, item["status"]
                if phase in seen and item["status"] != "PASS":
                    return
                seen.discard((key, "FAIL" if item["rule"] == "DR-003" else "WARN"))
                seen.add(phase)
            event_counts[item.get("rule", "manual")] += 1
            if len(events) < event_limit:
                events.append(item)
            if sink:
                sink(item)

        engine = Engine(profile, interfaces=interfaces if interfaces is not None else meta["interfaces"],
                        joint=joint, start_ns=first, loss_observable=meta["loss_observable"]
                        and meta.get("status") in {"complete", "interrupted", "bundle"}, sink=consume)
        engine.lossy_interfaces.update(affected)
        for sample in rows(db, first, last):
            engine.advance(sample)
        report = engine.report(last)
        report.update(session_id=meta["session_id"], mode="OFFLINE",
                      events=events, event_counts=dict(event_counts),
                      events_omitted=sum(event_counts.values()) - len(events),
                      integrity={
                          "status": meta["status"], "verified": verify,
                          "has_final_hash": bool(meta.get("database_sha256")),
                          "sample_count": meta["read_sample_count"],
                          "rejected_samples": meta.get("rejected_samples"),
                          "capture_start_ns": meta["start_ns"], "capture_end_ns": meta["end_ns"],
                          "clock": meta["clock"],
                      })
        if meta.get("bundle"):
            report["incident"] = {
                "id": meta["incident_id"], "parent_status": meta["parent_status"],
                "pre_truncated": meta["pre_truncated"], "post_truncated": meta["post_truncated"],
                "triggers": [
                    event for event in meta["triggers"] if first <= event["elapsed_ns"] <= last
                    and (joint is None or event.get("joint") is None
                         or joint in (event["joint"], event.get("subsystem")))
                    and (interfaces is None or event.get("interface") is None
                         or event.get("interface") in interfaces)
                ],
            }
        return report


def replay_capture(folder, *, speed, start, end, emit):
    with open_capture(folder) as (meta, profile, db):
        first = max(meta["start_ns"], start if start is not None else meta["start_ns"])
        last = min(meta["end_ns"], end if end is not None else meta["end_ns"])
        if first > last:
            raise ValueError("Requested window is outside the capture")
        engine = Engine(profile, interfaces=meta["interfaces"], start_ns=first,
                        loss_observable=meta["loss_observable"]
                        and meta.get("status") in {"complete", "interrupted", "bundle"})
        engine.lossy_interfaces.update(loss_scope(rows(db, first, last)))
        replay_start = time.monotonic_ns()
        for sample in rows(db, first, last):
            if speed:
                wait = (sample.elapsed_ns - first) / speed - (time.monotonic_ns() - replay_start)
                if wait > 0:
                    time.sleep(wait / NS)
            decoded = engine.advance(sample)
            if sample.kind == "tick":
                continue
            frame = parse(sample.raw) if sample.kind == "frame" else None
            emit({"schema_version": meta["schema_version"], "mode": "OFFLINE",
                  "session_id": meta["session_id"], "sequence": sample.seq, "kind": sample.kind,
                  "capture_elapsed_ns": sample.elapsed_ns, "capture_wall_ns": sample.wall_ns,
                  "replay_wall_ns": time.time_ns(), "raw": sample.raw.decode("utf-8", "replace").rstrip("\r\n"),
                  "raw_hex": sample.raw.hex(), "frame": frame.as_dict() if frame else None,
                  "decoded": decoded})
        return engine.report(last)


@dataclass
class Window:
    start: int
    end: int
    triggers: list = field(default_factory=list)


def windows_for(events, pre, post):
    windows = []
    for event in sorted(events, key=lambda x: x["elapsed_ns"]):
        at = event["elapsed_ns"]
        if windows and at - pre <= windows[-1].end:
            windows[-1].end = max(windows[-1].end, at + post)
            windows[-1].triggers.append(event)
        else:
            windows.append(Window(at - pre, at + post, [event]))
    return windows


def write_bundle(parent, window, number, pre, post, meta, profile, db):
    incidents = parent / "incidents"
    incidents.mkdir(mode=0o700, exist_ok=True)
    final = incidents / f"incident-{number:04d}"
    start, end = max(window.start, meta["start_ns"]), min(window.end, meta["end_ns"])
    with tempfile.TemporaryDirectory(prefix=".build-", dir=incidents) as temporary:
        folder = Path(temporary)
        destdb = create_db(folder / DB)
        try:
            with destdb:
                destdb.executemany("INSERT INTO samples VALUES (?,?,?,?,?)", (
                    (s.seq, s.elapsed_ns, s.wall_ns, s.kind, s.raw) for s in rows(db, start, end)
                ))
            count = destdb.execute("SELECT count(*) FROM samples").fetchone()[0]
        finally:
            destdb.close()
        write_json(folder / "profile.json", profile.data)
        complete = meta["status"] in {"complete", "interrupted"}
        config = {
            **meta, "bundle": True, "incident_id": f"{meta['session_id']}/{number:04d}",
            "start_ns": start, "end_ns": end, "status": "bundle",
            "requested_start_ns": window.start, "requested_end_ns": window.end,
            "pre_trigger_ns": pre, "post_trigger_ns": post,
            "pre_truncated": start > window.start, "post_truncated": end < window.end,
            "parent_status": meta["status"], "loss_observable": meta["loss_observable"] and complete,
            "sample_count": count, "triggers": [
                {**event, "available_pre_ns": event["elapsed_ns"] - start,
                 "available_post_ns": end - event["elapsed_ns"],
                 "pre_complete": event["elapsed_ns"] - pre >= start,
                 "post_complete": event["elapsed_ns"] + post <= end}
                for event in window.triggers
            ],
            "database_sha256": file_hash(folder / DB),
            "profile_sha256": file_hash(folder / "profile.json"),
        }
        write_json(folder / "manifest.json", config)
        timeline = []
        report = analyze_capture(folder, sink=timeline.append, event_limit=0, verify=False)
        report["integrity"]["capture_window"] = {
            "pre_truncated": config["pre_truncated"], "post_truncated": config["post_truncated"],
            "parent_status": config["parent_status"],
        }
        # Some trigger evidence precedes the saved window. Keep the parent's trigger verbatim.
        for trigger in window.triggers:
            if trigger not in timeline:
                timeline.append(trigger)
                if trigger.get("rule") and trigger not in report["findings"]:
                    report["findings"].append(trigger)
        timeline.sort(key=lambda event: event["elapsed_ns"])
        with (folder / "events.jsonl").open("wb") as file:
            for event in timeline:
                file.write(json_bytes(event) + b"\n")
        write_json(folder / "findings.json", report)
        (folder / "summary.md").write_text(
            f"# AXOPS Incident {number:04d}\n\n"
            f"- Asset `{profile.asset_id}` (revision `{profile.data['revision']}`)\n"
            f"- Capture interval {start / NS:.6f}–{end / NS:.6f} s, {count} records\n"
            f"- Trigger events {len(window.triggers)}\n"
            f"- Truncated pre/post windows {config['pre_truncated']} / {config['post_truncated']}\n"
            f"- Parent capture status `{meta['status']}`\n\n"
            "Use `axops analyze` and `axops replay` to review this bundle offline.\n",
            encoding="utf-8",
        )
        names = ["manifest.json", "profile.json", DB, "events.jsonl", "findings.json", "summary.md"]
        (folder / "checksums.sha256").write_text(
            "".join(f"{file_hash(folder / name)}  {name}\n" for name in names), encoding="ascii"
        )
        if final.exists():
            raise FileExistsError(final)
        os.rename(folder, final)
    return final


def finalize_analysis(folder, pre, post, auto_triggers=True):
    triggers = []
    timeline = folder / "events.jsonl"
    temp = timeline.with_suffix(".partial")
    with temp.open("xb") as file:
        def consume(event):
            file.write(json_bytes(event) + b"\n")
            if (event.get("kind") == "manual" or (auto_triggers and event.get("rule") in TRIGGERS
                                                 and event.get("status") == "FAIL")):
                triggers.append(event)
        report = analyze_capture(folder, sink=consume, event_limit=100)
    temp.replace(timeline)
    write_json(folder / "findings.json", report)
    if not triggers:
        return []
    with open_capture(folder, verify=False) as (meta, profile, db):
        return [write_bundle(folder, window, i, pre, post, meta, profile, db)
                for i, window in enumerate(windows_for(triggers, pre, post), 1)]


def export_raw(folder, out):
    with open_capture(folder) as (_, __, db):
        for sample in rows(db):
            if sample.kind in {"frame", "drop", "input_issue"}:
                out.write(sample.raw)
