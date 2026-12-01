"""Stream simulated band windows to a MomCare API, as her phone would.

Signs in as a test patient in mobile token mode (``X-Client-Type: mobile``),
pairs a band by serial number, then uploads the scenario's five-minute windows
to ``POST /api/my-device/windows/`` in the order her phone would send them
(gzip-compressed with ``--gzip``), and finishes with ``GET /api/my-device/``.

Local or throwaway servers only -- it writes readings and can raise alerts:

    # once: register, hand over and pair the band (backdated, so the
    # windows below fall inside her custody of it)
    uv run python manage.py simulate_band --email mother@apicheck.test --serial SIM-BAND-1 \\
        --windows 36 --setup-only

    MOMCARE_PASSWORD=ApiCheck!2026 uv run python scripts/band_simulator.py \\
        --base-url http://127.0.0.1:8000 --email mother@apicheck.test --serial SIM-BAND-1 \\
        --scenario gradual_hypertension --windows 36 --gzip

The password is read from the environment (``--password-env``), never from
the command line. Only the standard library is used.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Framework-free: importing it does not start Django.
from momcare_platform.modules.pregnancy.vitals import simulator  # noqa: E402


def call(base_url: str, method: str, path: str, *, token: str | None = None, body=None, compress=False):
    headers = {"X-Client-Type": "mobile", "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
        if compress:
            data = gzip.compress(data)
            headers["Content-Encoding"] = "gzip"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 -- the operator's own server
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"null")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--email", required=True)
    parser.add_argument("--password-env", default="MOMCARE_PASSWORD")
    parser.add_argument("--serial", required=True)
    parser.add_argument("--scenario", choices=simulator.SCENARIOS, default="normal")
    parser.add_argument("--windows", type=int, default=12)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--gzip", action="store_true", help="send each batch gzip-compressed")
    args = parser.parse_args()
    base_url = args.base_url.rstrip("/")
    password = os.environ.get(args.password_env)
    if not password:
        parser.error(f"set the password in the environment variable {args.password_env}")

    code, body = call(base_url, "POST", "/api/auth/login/", body={"email": args.email, "password": password})
    if code != 200:
        print(f"login failed ({code}): {body}")
        return 1
    token = body["access"]

    code, body = call(base_url, "POST", "/api/my-device/pair/", token=token, body={"serial_number": args.serial})
    print(f"pair: {code} {body.get('detail') or body.get('device', {}).get('serial_number')}")
    if code != 200:
        return 1

    windows = simulator.generate(args.scenario, args.windows, seed=args.seed)
    totals = {"created": 0, "duplicate": 0, "rejected": 0}
    for number, batch in enumerate(simulator.upload_plan(args.scenario, windows, seed=args.seed), start=1):
        code, body = call(
            base_url, "POST", "/api/my-device/windows/", token=token, body={"windows": batch}, compress=args.gzip
        )
        if code not in (200, 201):
            print(f"batch {number}: {code} {body}")
            return 1
        levels = [r["final_risk_level"] or "-" for r in body["results"]]
        for result in body["results"]:
            totals[result["status"]] += 1
            if result["status"] == "rejected":
                print(f"  rejected {result['window_start']}: {result['reason']}")
        print(f"batch {number}: {code} created={body['created']} duplicates={body['duplicates']} levels={levels}")

    code, body = call(base_url, "GET", "/api/my-device/", token=token)
    print(f"done: {totals}; notices={[n['type'] for n in body.get('notices', [])]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
