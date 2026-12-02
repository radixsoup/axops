"""Feed a sustained synthetic log into the actual recorder and check every row."""
import argparse
import json
import os
import platform
import resource
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--rate", default=20_000, type=int)
    cli.add_argument("--seconds", default=5, type=int)
    cli.add_argument("--paced", action="store_true")
    args = cli.parse_args()
    if args.rate <= 0 or args.seconds <= 0:
        cli.error("rate and seconds must be positive")
    expected = args.rate * args.seconds
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        input_log = root / "synthetic.log"
        capture = root / "capture"
        with input_log.open("wb") as stream:
            for i in range(expected):
                second, usec = divmod(i * 1_000_000 // args.rate, 1_000_000)
                ix = i % 2
                frame = "011##51180008008002327 R" if ix else "011#1180008008002327 R"
                stream.write(f"({1796100000 + second}.{usec:06}) can{ix} {frame}\n".encode())
        start = time.monotonic()
        child = subprocess.run([
            sys.executable, "-m", "axops", "record", "--profile", ROOT / "fixtures/synthetic-dual.json",
            "--input", input_log, "--output", capture, "--synthetic",
            "--input-speed", "1" if args.paced else "0",
        ], cwd=ROOT, capture_output=True, text=True, check=True)
        total = time.monotonic() - start
        manifest = json.loads(child.stdout)["manifest"]
        with sqlite3.connect(capture / "capture.sqlite3") as db:
            count = db.execute("SELECT count(*) FROM samples WHERE kind='frame'").fetchone()[0]
        assert count == manifest["sample_count"] == expected and manifest["rejected_samples"] == 0
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        acquisition = manifest["acquisition_wall_duration_ns"] / 1e9
        print(json.dumps({
            "platform": platform.system() + "/" + platform.machine(),
            "requested_sample_rate": args.rate, "recorded": count, "rejected": manifest["rejected_samples"],
            "source_seconds": args.seconds, "paced": args.paced,
            "acquisition_seconds": round(acquisition, 3),
            "acquisition_frames_per_second": round(count / acquisition),
            "end_to_end_seconds": round(total, 3), "end_to_end_frames_per_second": round(count / total),
            "cpu_seconds": round(usage.ru_utime + usage.ru_stime, 3),
            "peak_child_rss_mib": round(usage.ru_maxrss / (1024**2 if platform.system() == "Darwin" else 1024), 1),
            "database_bytes": os.stat(capture / "capture.sqlite3").st_size,
        }))


if __name__ == "__main__":
    main()
