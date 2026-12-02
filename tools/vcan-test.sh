#!/bin/sh
# Run only against freshly created vcan devices in a disposable Linux network namespace.
set -eu
command -v unshare >/dev/null
cd "$(dirname "$0")/.."
exec unshare --user --map-root-user --net sh -eu -c '
    test "$(uname -s)" = Linux
    for program in ip candump cansend python3; do command -v "$program" >/dev/null; done
    ip link add can0 type vcan
    ip link add can1 type vcan
    ip link set can0 up
    ip link set can1 up
    ip -json -details link show | python3 -c "
import json, sys
found = {x[\"ifname\"]: (x.get(\"linkinfo\") or {}).get(\"info_kind\") for x in json.load(sys.stdin)}
assert found == {\"lo\": None, \"can0\": \"vcan\", \"can1\": \"vcan\"}, found
"
    scratch=$(mktemp -d)
    observer=
    recorder=
    cleanup() {
        if [ -n "$recorder" ]; then kill -TERM "$recorder" 2>/dev/null || true; fi
        if [ -n "$observer" ]; then kill -TERM "$observer" 2>/dev/null || true; fi
        rm -rf -- "$scratch"
    }
    trap cleanup EXIT
    candump -L can0 can1 >"$scratch/observer" &
    observer=$!
    PYTHONDONTWRITEBYTECODE=1 python3 -m axops record --profile fixtures/synthetic-dual.json \
        --duration 4s --output "$scratch/session" >"$scratch/result" &
    recorder=$!
    sleep 1
    cansend can0 011#1180008008002327
    cansend can1 011##51180008008002428
    wait "$recorder"
    recorder=
    kill -INT "$observer"
    wait "$observer" || true
    observer=
    PYTHONDONTWRITEBYTECODE=1 python3 -m axops replay "$scratch/session" >"$scratch/replay"
    python3 -c "
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
frames = [e[\"frame\"] for e in map(json.loads, (root / \"replay\").open()) if e[\"kind\"] == \"frame\"]
assert sorted((f[\"interface\"], f[\"fd\"]) for f in frames) == [(\"can0\", False), (\"can1\", True)], frames
assert len((root / \"observer\").read_text().splitlines()) == 2
print(\"vcan: two fixture frames captured, no extra bus traffic observed\")
" "$scratch"
'
