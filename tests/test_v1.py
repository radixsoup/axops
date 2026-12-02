"""Smoke-test the OpenArm 1.0 distribution against synthetic CAN traffic."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARM = ROOT / "profiles/openarm-v1-arm-only.json"
FOLLOWER = ROOT / "profiles/openarm-v1-follower.json"
NORMAL = ROOT / "fixtures/openarm-v1-normal.log"
FAULT = ROOT / "fixtures/openarm-v1-fault.log"


def run(*args):
    return subprocess.run([sys.executable, "-m", "axops", *map(str, args)],
                          cwd=ROOT, capture_output=True, text=True, timeout=10)


class OpenArmV1Test(unittest.TestCase):
    def inspect(self, profile, path, expected_exit):
        result = run("inspect", "--profile", profile, "--input", path, "--format", "json")
        self.assertEqual(result.returncode, expected_exit, result.stderr)
        return json.loads(result.stdout)

    def test_follower_profile_decodes_each_motor_type_and_gripper(self):
        report = self.inspect(FOLLOWER, NORMAL, 0)
        self.assertEqual(report["asset_id"], "REPLACE-WITH-ASSET-ID")
        self.assertEqual([joint["joint"] for joint in report["joints"]],
                         ["J1", "J2", "J3", "J4", "J5", "J6", "J7", "GRP"])
        joints = {joint["joint"]: joint for joint in report["joints"]}
        self.assertTrue(all(row["response_count"] == 1 for row in joints.values()))
        for name, model, vmax, torque in (("J1", "DM8009", 45, 54), ("J3", "DM4340", 10, 28),
                                         ("GRP", "DM4310", 30, 10)):
            with self.subTest(name=name):
                row = joints[name]
                observed = row["last_response"]
                self.assertEqual(row["motor_model"], model)
                self.assertAlmostEqual(observed["velocity_rad_s"], vmax * (2 * 3072 / 4095 - 1))
                self.assertAlmostEqual(observed["reported_torque_nm"], torque * (2 * 1024 / 4095 - 1))

    def test_arm_only_profile_does_not_expect_a_gripper(self):
        with tempfile.TemporaryDirectory() as root:
            trace = Path(root) / "arm.log"
            trace.write_bytes(b"".join(NORMAL.read_bytes().splitlines(keepends=True)[:-2]))
            report = self.inspect(ARM, trace, 0)
        self.assertEqual(len(report["joints"]), 7)
        self.assertTrue(all(row["freshness"] == "OBSERVED" for row in report["joints"]))

    def test_silent_axes_remain_unknown(self):
        with tempfile.TemporaryDirectory() as root:
            trace = Path(root) / "empty.log"
            trace.touch()
            report = self.inspect(FOLLOWER, trace, 5)
        self.assertTrue(all(row["response_count"] == 0 and row["last_response"] is None
                            for row in report["joints"]))
        self.assertTrue(all(item["status"] == "UNKNOWN" for item in report["findings"]))

    def test_unit_specific_can_interface_can_be_changed_in_profile(self):
        data = json.loads(FOLLOWER.read_text())
        data["interfaces"] = ["can2"]
        for motor in data["motors"]:
            motor["interface"] = "can2"
        with tempfile.TemporaryDirectory() as root:
            profile = Path(root) / "asset.json"
            profile.write_text(json.dumps(data))
            trace = Path(root) / "can2.log"
            trace.write_bytes(NORMAL.read_bytes().replace(b" can0 ", b" can2 "))
            report = self.inspect(profile, trace, 0)
        self.assertEqual(report["interfaces"], ["can2"])

    def test_record_can_and_canfd_then_export_identical_raw_log(self):
        with tempfile.TemporaryDirectory() as root:
            capture = Path(root) / "capture"
            result = run("record", "--profile", FOLLOWER, "--input", NORMAL, "--output", capture)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["manifest"]["sample_count"], 16)
            replay = run("replay", capture)
            self.assertEqual(replay.returncode, 0, replay.stderr)
            frames = [event["frame"] for event in map(json.loads, replay.stdout.splitlines())]
            self.assertEqual(sum(frame["fd"] for frame in frames), 2)
            output = Path(root) / "export.log"
            self.assertEqual(run("export", capture, "--output", output).returncode, 0)
            self.assertEqual(output.read_bytes(), NORMAL.read_bytes())

    def test_reported_gripper_fault_creates_verified_incident_without_synthetic_flag(self):
        with tempfile.TemporaryDirectory() as root:
            capture = Path(root) / "capture"
            result = run("record", "--profile", FOLLOWER, "--input", FAULT, "--output", capture,
                         "--pre-trigger", ".1s", "--post-trigger", ".1s")
            self.assertEqual(result.returncode, 0, result.stderr)
            bundles = json.loads(result.stdout)["incidents"]
            self.assertEqual(len(bundles), 1)
            analysis = run("analyze", bundles[0], "--format", "json")
            self.assertEqual(analysis.returncode, 1, analysis.stderr)
            report = json.loads(analysis.stdout)
            self.assertTrue(report["integrity"]["verified"])
            trigger, = report["incident"]["triggers"]
            self.assertEqual((trigger["rule"], trigger["joint"], trigger["evidence"]["name"]),
                             ("DR-103", "GRP", "UNDERVOLTAGE"))


if __name__ == "__main__":
    unittest.main()
