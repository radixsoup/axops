"""Compile and compare against a local checkout of the pinned OpenArm C++ codec."""
import math
import os
import subprocess
import platform
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from axops import UPSTREAM
from axops.profile import MOTOR_LIMITS
from axops.protocol import command, state


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: python3 tools/upstream_parity.py /path/to/openarm_can")
    upstream = Path(sys.argv[1]).resolve()
    commit = subprocess.check_output(["git", "-C", upstream, "rev-parse", "HEAD"], text=True).strip()
    if commit != UPSTREAM:
        raise SystemExit(f"Expected OpenArm commit {UPSTREAM}, found {commit}")
    if subprocess.check_output(["git", "-C", upstream, "status", "--porcelain", "--untracked-files=no"]):
        raise SystemExit("The upstream checkout has tracked modifications")
    with tempfile.TemporaryDirectory() as path:
        exe = Path(path) / "codec-oracle"
        includes = ["-I", upstream / "include"]
        if platform.system() != "Linux":
            # The codec header includes linux/can.h but the selected sources use no Linux CAN types.
            shim = Path(path) / "linux"
            shim.mkdir()
            (shim / "can.h").write_text("#pragma once\n", encoding="ascii")
            includes.extend(["-I", Path(path)])
        src = upstream / "src/openarm/damiao_motor"
        subprocess.run([
            os.environ.get("CXX", "c++"), "-std=c++17", "-O2", *includes,
            ROOT / "tests/oracle.cpp", src / "dm_motor.cpp", src / "dm_motor_control.cpp", "-o", exe,
        ], check=True)
        output = subprocess.check_output([exe], text=True)
    models = list(MOTOR_LIMITS)
    compared = {"S": 0, "M": 0}
    for line in output.splitlines():
        kind, index, *record = line.split()
        motor = SimpleNamespace(limits=MOTOR_LIMITS[models[int(index)]], limits_source="upstream")
        if kind == "S":
            code, q, v, torque = map(int, record[:4])
            payload = bytes([code << 4 | 1, q >> 8, q & 255, v >> 4,
                             (v & 15) << 4 | torque >> 8, torque & 255, 37, 46])
            actual = state(payload, motor)
            for key, expected in zip(("position_rad", "velocity_rad_s", "reported_torque_nm"), record[4:7]):
                assert math.isclose(actual[key], float(expected), rel_tol=1e-13, abs_tol=1e-13), line
            assert (actual["mosfet_c"], actual["motor_c"], actual["status_code"], actual["status"]) == (
                int(record[7]), int(record[8]), int(record[9]), record[10]), line
        else:
            payload = bytes(map(int, record[1:9]))
            actual = command(payload, "mit", motor)
            limits = tuple(map(float, record[14:17]))
            assert limits == motor.limits and record[0] == "1", line
            quanta = (2 * limits[0] / 65535, 2 * limits[1] / 4095,
                      2 * limits[2] / 4095, 500 / 4095, 5 / 4095)
            keys = "position_rad", "velocity_rad_s", "torque_nm", "kp", "kd"
            # The official encoder truncates during quantization.
            for key, expected, quantum in zip(keys, map(float, record[9:14]), quanta):
                assert abs(actual[key] - expected) <= quantum + 1e-10, line
        compared[kind] += 1
    assert compared == {"S": 6240, "M": 91}, compared
    print(f"{commit}: {compared['S']} state and {compared['M']} MIT vectors matched")


if __name__ == "__main__":
    main()
