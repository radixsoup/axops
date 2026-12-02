import copy
import io
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from axops import cli
from axops.diagnostics import Engine, bus_findings, exit_code
from axops.frames import Sample, parse
from axops.profile import ConfigurationError, Profile, load_profile
from axops.sources import CaptureError, candump_arguments, live_samples, log_samples
from axops.storage import DB, file_hash, read_json
from axops.workflows import analyze_capture, replay_capture, windows_for

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "fixtures/synthetic-dual.json"
INCIDENT = ROOT / "fixtures/synthetic-incident.log"
LOSS = ROOT / "fixtures/synthetic-loss.log"


def run(*args):
    return subprocess.run([sys.executable, "-m", "axops", *map(str, args)],
                          cwd=ROOT, text=True, capture_output=True, timeout=20)


class ProtocolTests(unittest.TestCase):
    def test_candump_attributes(self):
        cases = [
            (b"(1.000002) a 123#AABB T", (0x123, False, False, False, False, 2, "TX", "AABB")),
            (b"(1.000002) a 00000123##5AABB R", (0x123, True, True, False, False, 2, "RX", "AABB")),
            (b"(1.000002) a 20000040#0000000000000000", (64, False, False, True, False, 8, "UNKNOWN", "0000000000000000")),
            (b"(1.000002) a 400#R8_F", (0x400, False, False, False, True, 15, "UNKNOWN", "")),
            (b"(1.000002) a 123#AABBCCDDEEFF0011_E", (0x123, False, False, False, False, 14, "UNKNOWN", "AABBCCDDEEFF0011")),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                frame = parse(raw)
                self.assertEqual((frame.can_id, frame.extended, frame.fd, frame.error, frame.rtr,
                                  frame.dlc, frame.direction, frame.payload.hex().upper()), expected)
        self.assertEqual(parse(b"(1.000002) a 123##5" + b"AA" * 64).dlc, 15)
        self.assertIsNone(parse(b"(1.000002) a 123##ZAA"))
        self.assertIsNone(parse(b"(1.000002) a 123#AAB"))

    def test_configuration_conflicts_and_overrides(self):
        base = load_profile(PROFILE).data
        bad = copy.deepcopy(base)
        bad["motors"][1]["response_id"] = "0x11"
        with self.assertRaises(ConfigurationError):
            Profile(bad)
        bad = copy.deepcopy(base)
        bad["interfaces"][0] = "can0,0:0"
        with self.assertRaises(ConfigurationError):
            Profile(bad)
        bad = copy.deepcopy(base)
        bad["motors"][0]["expectation"].pop("source")
        with self.assertRaises(ConfigurationError):
            Profile(bad)
        override = copy.deepcopy(base)
        override["motors"][0]["limits"] = {"position": 5, "velocity": 6, "torque": 7,
                                          "source": "bench configuration"}
        profile = Profile(override)
        engine = Engine(profile)
        hit = engine.advance(Sample(0, 0, "frame", b"(1.000) can0 011#11FFFFFFFFFF2030", 1))
        self.assertEqual((hit["position_rad"], hit["velocity_rad_s"], hit["reported_torque_nm"]), (5, 6, 7))
        self.assertEqual(hit["limits_source"], "bench configuration")

    def test_unknown_motor_has_no_engineering_scale(self):
        cfg = copy.deepcopy(load_profile(PROFILE).data)
        cfg["motors"][0]["model"] = "UNKNOWN-MODEL"
        engine = Engine(Profile(cfg))
        hit = engine.advance(Sample(0, 0, "frame", b"(1.000) can0 011#1180008008002030", 1))
        self.assertEqual(hit["quality"], "UNCONFIRMED_SCALE")
        self.assertIsNone(hit["velocity_rad_s"])
        self.assertEqual(hit["mosfet_c"], 32)

    def test_alternate_modes_service_and_echo_are_distinct(self):
        engine = Engine(load_profile(PROFILE))
        sample = lambda raw: Sample(0, 0, "frame", b"(1.000) can0 " + raw, 1)
        posforce = engine.advance(sample(b"308#0000803F64001027"))
        self.assertEqual((posforce["kind"], posforce["speed_limit_rad_s"],
                          posforce["current_limit_per_unit"]), ("posforce", 1, 1))
        self.assertEqual(engine.advance(sample(b"008#FFFFFFFFFFFFFFFC"))["kind"], "enable")
        self.assertEqual(engine.advance(sample(b"7FF#0800330A00000000"))["kind"], "register_read")
        bad_echo = engine.advance(sample(b"018#1780008008002126"))
        self.assertEqual(bad_echo["quality"], "IDENTITY_MISMATCH")
        self.assertEqual(engine.report(0)["joints"][1]["response_count"], 0)

    def test_silent_and_pending_are_unknown(self):
        engine = Engine(load_profile(PROFILE), joint="GRP", loss_observable=True)
        self.assertEqual(exit_code(engine.report(0)["findings"]), 5)
        engine.advance(Sample(0, 0, "frame", b"(1.000) can0 008#8000800000800800", 1))
        self.assertEqual(exit_code(engine.report(49_000_000)["findings"]), 5)
        self.assertEqual(exit_code(engine.report(50_000_000)["findings"]), 1)

    def test_response_exactly_at_deadline_is_accepted(self):
        engine = Engine(load_profile(PROFILE), joint="GRP", loss_observable=True)
        engine.advance(Sample(0, 0, "frame", b"(1.000) can0 008#8000800000800800", 1))
        engine.advance(Sample(50_000_000, 0, "tick", b"", 2))
        engine.advance(Sample(50_000_000, 0, "frame", b"(1.050) can0 018#1880008008002126", 3))
        self.assertEqual(exit_code(engine.report(50_000_000)["findings"]), 0)

    def test_clock_regression_detected_preserving_raw(self):
        items = list(log_samples(io.BytesIO(b"(2.0) can0 123#A0\n(1.0) can1 321#B0\n")))
        self.assertEqual([s.elapsed_ns for s in items], [0, 0, 0])
        self.assertEqual([s.kind for s in items], ["frame", "clock_issue", "frame"])
        self.assertEqual(items[-1].raw, b"(1.0) can1 321#B0\n")

    def test_bus_state_and_exit_priority(self):
        bad = bus_findings("a", "can0", {"flags": ["UP"], "linkinfo": {"info_data": {"state": "BUS-OFF"}}})
        self.assertEqual(exit_code(bad), 1)
        passive = bus_findings("a", "can0", {"flags": ["UP"], "linkinfo": {"info_data": {"state": "ERROR-PASSIVE"}}})
        self.assertEqual(exit_code(passive), 4)
        self.assertEqual(exit_code(bus_findings("a", "can0", None)), 1)
        self.assertEqual(exit_code(bus_findings("a", "can0", {"unavailable": "not Linux"})), 5)

    def test_overlap_retains_distinct_triggers(self):
        events = [{"elapsed_ns": i, "label": str(i)} for i in (6, 0, 11, 80)]
        windows = windows_for(events, 3, 3)
        self.assertEqual([(w.start, w.end, len(w.triggers)) for w in windows], [(-3, 14, 3), (77, 83, 1)])


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.capture = self.path / "capture"

    def record(self, fixture=INCIDENT, *extra):
        return run("record", "--profile", PROFILE, "--input", fixture,
                   "--synthetic", "--output", self.capture, *extra)

    def test_record_analyze_replay_bundle_roundtrip(self):
        recorded = self.record(INCIDENT, "--pre-trigger", "0.15", "--post-trigger", "0.20")
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        self.assertIn("RECORDING PASSIVE", recorded.stderr)
        manifest = json.loads(recorded.stdout)
        bundle = Path(manifest["incidents"][0])
        incident = read_json(bundle / "manifest.json")
        self.assertTrue(incident["pre_truncated"])
        self.assertTrue(incident["post_truncated"])
        self.assertEqual({e["rule"] for e in incident["triggers"]}, {"DR-103", "DR-101", "DR-003"})
        self.assertTrue(all("available_pre_ns" in e for e in incident["triggers"]))
        report = analyze_capture(bundle)
        self.assertTrue(report["integrity"]["verified"])
        self.assertEqual(report["joints"][1]["closed_gaps"], 1)
        self.assertEqual([j["response_count"] for j in report["joints"]], [3, 2, 2])
        self.assertTrue(any(e["evidence"].get("event") == "fault_cleared" for e in report["events"]))
        self.assertEqual(run("analyze", bundle, "--format", "json").returncode, 1)
        self.assertEqual(run("report", bundle, "--joint", "GRP", "--format", "json").returncode, 1)
        raw = self.path / "raw.log"
        self.assertEqual(run("export", self.capture, "--output", raw).returncode, 0)
        self.assertEqual(raw.read_bytes(), INCIDENT.read_bytes())
        fast, paced = [], []
        a = replay_capture(bundle, speed=0, start=None, end=None, emit=fast.append)
        b = replay_capture(bundle, speed=10, start=None, end=None, emit=paced.append)
        self.assertEqual(a, b)
        self.assertEqual(
            [{k: v for k, v in e.items() if k != "replay_wall_ns"} for e in fast],
            [{k: v for k, v in e.items() if k != "replay_wall_ns"} for e in paced],
        )
        self.assertEqual(fast[2]["frame"]["fd"], True)
        self.assertFalse((self.capture / "marks").exists())

    def test_loss_does_not_confirm_timeout(self):
        result = self.record(LOSS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["incidents"], [])
        report = analyze_capture(self.capture)
        self.assertEqual(report["counts"]["reported_socket_drops"], 3)
        self.assertEqual(report["counts"]["clock_issues"], 1)
        self.assertTrue({"DR-104", "DR-105", "DATA-005", "CORE-108"} <= set(report["event_counts"]))
        timeout = next(e for e in report["events"] if e.get("rule") == "DR-101")
        self.assertEqual(timeout["status"], "UNKNOWN")
        self.assertEqual(report["joints"][1]["freshness"], "UNKNOWN")

    def test_untrusted_import_does_not_confirm_timeout(self):
        result = run("inspect", "--profile", PROFILE, "--input", INCIDENT,
                     "--joint", "GRP", "--interface", "can0", "--format", "json")
        report = json.loads(result.stdout)
        self.assertFalse(report["loss_observable"])
        self.assertEqual(result.returncode, 4)  # An unregistered CAN ID is still observed.
        self.assertFalse(any(e["status"] == "FAIL" for e in report["findings"]))

    def test_tampered_bundle_fails_before_analysis(self):
        result = self.record()
        bundle = Path(json.loads(result.stdout)["incidents"][0])
        with (bundle / "events.jsonl").open("ab") as file:
            file.write(b"{}\n")
        checked = run("analyze", bundle, "--format", "json")
        self.assertEqual(checked.returncode, 3)
        self.assertIn("checksum mismatch", checked.stderr)
        self.assertEqual(checked.stdout, "")

    def test_tampered_capture_database_fails_before_analysis(self):
        self.assertEqual(self.record().returncode, 0)
        with sqlite3.connect(self.capture / DB) as db:
            db.execute("UPDATE samples SET raw=? WHERE seq=1", (b"changed",))
        self.assertIn("SHA-256 mismatch", run("analyze", self.capture).stderr)

    def test_capacity_stop_preserves_committed_database(self):
        source = self.path / "large.log"
        source.write_bytes(INCIDENT.read_bytes().splitlines(keepends=True)[0] * 3000)
        result = self.record(source, "--max-bytes", 65536)
        manifest = json.loads(result.stdout)["manifest"]
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(manifest["status"], "failed")
        self.assertGreater(manifest["sample_count"], 0)
        self.assertLess(manifest["sample_count"], 3000)
        self.assertGreater(manifest["rejected_samples"], 0)
        self.assertLessEqual((self.capture / DB).stat().st_size, 65536)
        self.assertEqual(manifest["database_sha256"], file_hash(self.capture / DB))
        self.assertEqual(run("analyze", self.capture, "--format", "json").returncode, 3)

    def test_manual_marks_and_graceful_interrupt(self):
        slow = self.path / "slow.log"
        slow.write_bytes(b"".join(f"({i / 10 + 1:.6f}) can0 011#1180008008002327 R\n".encode()
                                  for i in range(25)))
        command = [sys.executable, "-m", "axops", "record", "--profile", str(PROFILE),
                   "--input", str(slow), "--output", str(self.capture), "--input-speed", "1",
                   "--progress", "0.2", "--no-auto-trigger"]
        with subprocess.Popen(command, cwd=ROOT, text=True, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as proc:
            try:
                deadline = time.monotonic() + 5
                while not (self.capture / "marks").is_dir() and proc.poll() is None:
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.02)
                for text in ("operator observed", "operator observed again"):
                    self.assertEqual(run("mark", self.capture, "--label", text).returncode, 0)
                proc.send_signal(signal.SIGINT)
                output, error = proc.communicate(timeout=10)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()
        self.assertEqual(proc.returncode, 130, error)
        report = json.loads(output)
        self.assertEqual(report["status"], "interrupted")
        bundle = read_json(Path(report["incidents"][0]) / "manifest.json")
        self.assertEqual([e["label"] for e in bundle["triggers"]],
                         ["operator observed", "operator observed again"])

    def test_inspect_monitor_and_doctor_cli(self):
        base = ("--profile", PROFILE, "--input", INCIDENT, "--synthetic", "--format", "json")
        result = run("inspect", *base, "--joint", "GRP")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["mode"], "OFFLINE")
        events = self.path / "events.jsonl"
        result = run("monitor", *base, "--interval", "0.03", "--events", events)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertGreaterEqual(len(result.stdout.splitlines()), 2)
        self.assertIn("response_resumed", events.read_text())
        result = run("doctor", "--profile", PROFILE, "--destination", self.path, "--format", "json")
        self.assertIn(result.returncode, (0, 1, 3, 4, 5))
        self.assertTrue(json.loads(result.stdout)["storage"]["writable"])
        self.assertEqual(run("inspect", *base, "--interface", "can2").returncode, 2)

    def test_live_receive_adapter_with_synthetic_child(self):
        script = self.path / "candump"
        script.write_text("#!/bin/sh\n"
                          "printf '%s\\n' '(17.000000) can0 011#1180008008002327 R'\n"
                          "exec /bin/sleep 5\n")
        script.chmod(0o700)
        self.assertEqual(candump_arguments(("can0", "can1")),
                         ["candump", "-L", "-d", "-x", "can0,0:0,#1FFFFFFF", "can1,0:0,#1FFFFFFF"])
        with patch.dict(os.environ, {"PATH": str(self.path)}), patch("axops.sources.platform.system", return_value="Linux"):
            result = list(live_samples(("can0",), duration_ns=1_200_000_000))
            self.assertTrue(any(sample.kind == "frame" for sample in result))
            self.assertEqual(result[-1].elapsed_ns, 1_200_000_000)
            script.write_text("#!/bin/sh\nexit 7\n")
            with self.assertRaisesRegex(CaptureError, "exited \\(7\\)"):
                list(live_samples(("can0",), duration_ns=1_200_000_000))

    def test_offline_paths_do_not_spawn_capture_or_bind_sockets(self):
        self.assertEqual(self.record().returncode, 0)
        with patch("axops.cli.live_samples", side_effect=AssertionError("live path invoked")), \
             patch("socket.socket", side_effect=AssertionError("socket opened")), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(cli.main(["replay", str(self.capture)]), 0)
            self.assertEqual(cli.main(["analyze", str(self.capture), "--format", "json"]), 1)


if __name__ == "__main__":
    unittest.main()
