"""Run the Postman collections in docs/api/ against a server, with newman.

Two modes:

* ``--mode full`` (local or a throwaway server only): seeds a complete test
  hospital with ``manage.py seed_api_check``, logs in as the right role for
  each folder, and runs every request except the Auth folder (whose Logout /
  Change Password would end the run's own sessions). Creates and changes data.

* ``--mode read-only`` (safe against the live API): runs only GET requests,
  with the login given by ``--email`` and the password read from the
  environment variable named by ``--password-env`` (never on the command line,
  so it does not land in shell history or logs). IDs come from ``--var``.

Examples:

    uv run python scripts/api_check/run.py --mode full --base-url http://localhost:8100
    API_CHECK_PASSWORD=... uv run python scripts/api_check/run.py --mode read-only \\
        --base-url https://api.momcare.solutions --email someone@example.com --role hospital_admin

Needs ``newman`` on PATH (``npm i -g newman``). Prints one line per request and
exits non-zero if any request returned 5xx (or, in full mode, an unexpected 4xx
is listed for a human to read: some 4xx are correct answers, such as a 404 for
an id that a previous request deleted).
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COLLECTIONS = {
    "web": ROOT / "docs" / "api" / "MomCare Platform.postman_collection.json",
    "mobile": ROOT / "docs" / "api" / "MomCare Mobile.postman_collection.json",
}

# Which account runs each folder. Anything not listed runs as the hospital admin
# (web) or the patient (mobile).
FOLDER_ROLE = {
    "web": {
        # Phase 9: every console folder runs as the platform admin.
        "Platform Admin — AI Config": "platform_admin",
        "Platform Admin — Overview": "platform_admin",
        "Platform Admin — Hospitals": "platform_admin",
        "Platform Admin — Deactivation Requests": "platform_admin",
        "Platform Admin — Organizations": "platform_admin",
        "Platform Admin — Activity": "platform_admin",
        "Platform Admin — Users": "platform_admin",
        "Platform Admin — Device Models": "platform_admin",
        "Platform Admin — Safety Net Reference": "platform_admin",
        "Platform Admin — System Health": "platform_admin",
        # Phase 10A: the console's NGO review, and the NGO portal as its admin.
        "Platform Admin — NGO Applications": "platform_admin",
        # Phase 13: closures of accounts no hospital ever had.
        "Platform Admin — Account Closures": "platform_admin",
        "NGO — Dashboard": "ngo_admin",
        "NGO — Members": "ngo_admin",
        "NGO — Service Areas": "ngo_admin",
        "NGO — Bands": "ngo_admin",
        "NGO — Band Applications": "ngo_admin",
        "NGO — Tasks": "ngo_admin",
        # Phase 10B: the NGO's emergency work and outreach, as its admin.
        "NGO — Emergencies": "ngo_admin",
        "NGO — Ambulances": "ngo_admin",
        "NGO — Health Camps": "ngo_admin",
        "NGO — Programmes": "ngo_admin",
        "NGO — Beneficiaries": "ngo_admin",
        "NGO — Reports": "ngo_admin",
        "NGO — Settings": "ngo_admin",
        "NGO — Notifications": "ngo_admin",
        "Alerts": "provider",
        "Readings & Risk": "provider",
        "Care Plans": "provider",
        "Monitoring": "provider",
        # Phase 6: reviewing a lab report is clinical work.
        "Lab Reviews": "provider",
        # Phase 8: a medicine's schedule is a provider's to write; an
        # instruction is a clinician's.
        "Medication Adherence": "provider",
        "Patient Instructions": "provider",
        # Phase 15: a cuff calibration check is clinical work (admins read only).
        "Device Calibration": "provider",
        # Phase 16: feature switches are the console's; a visit is clinical work.
        "Platform Admin — Feature Switches": "platform_admin",
        "Pregnancy Visits": "provider",
        # Phase 17: reminders are acted on by clinicians; the nurse writes tasks
        # and handovers (and acknowledges the seed's handover addressed to her).
        "Clinical Reminders": "provider",
        "Tasks": "nurse",
        "Handovers": "nurse",
        # Phase 18: the birth, postnatal visits, discharge and screenings are
        # clinicians' work; printouts are any staff role's (the nurse: the
        # administrator's session is signed out by the Sessions folder before it).
        "Delivery & Postnatal": "provider",
        "Mental Health Screening": "provider",
        "Printouts": "nurse",
        # Phase 19: the birth plan's review is a clinician's (staff all read).
        "Birth Plan & Companion Logs": "provider",
        # Phase 20: the content console, announcements and the support desk are
        # the platform admin's; the hospital's support requests and its
        # announcements as the nurse (the administrator's session is signed
        # out by the Sessions folder before them); the NGO's as its admin.
        "Platform Admin — Content": "platform_admin",
        "Platform Admin — Announcements": "platform_admin",
        "Platform Admin — Support": "platform_admin",
        "Support": "nurse",
        "Announcements": "nurse",
        "NGO — Support": "ngo_admin",
        # Phase 21: the NGO's field work as its admin; the receiving hospital's
        # referral inbox as the care manager (who works referrals; the
        # administrator's session is signed out by the Sessions folder before).
        "NGO — Field Workers": "ngo_admin",
        "NGO — Community Members": "ngo_admin",
        "NGO — Home Visits": "ngo_admin",
        "NGO — Visit Checklists": "ngo_admin",
        "NGO — Referrals": "ngo_admin",
        "NGO — Feedback": "ngo_admin",
        "Community Referrals": "care_manager",
        # Phase 22: the NGO's operations as its admin.
        "NGO — Supplies": "ngo_admin",
        "NGO — Rota": "ngo_admin",
        "NGO — Training": "ngo_admin",
        "NGO — Impact Report": "ngo_admin",
        # Phase 23: billing, AI usage, the security centre and compliance are
        # the console's; Bulk Onboarding runs as the hospital admin (default).
        "Platform Admin — Plans & Billing": "platform_admin",
        "Platform Admin — AI Usage": "platform_admin",
        "Platform Admin — Security": "platform_admin",
        "Platform Admin — Compliance": "platform_admin",
    },
    # Phase 18: her birth record is read as the seed's mother after her birth
    # (the run's main mother is still pregnant: the web folders record her
    # antenatal visits). Phase 19: the family app as the seed's husband.
    # Phase 21: the NGO field app as the seed's field worker.
    "mobile": {
        "My Birth Record": "postnatal_mother",
        "Family — Access": "family_member",
        "NGO Field — Sync": "field_worker",
        "NGO Field — Members": "field_worker",
        "NGO Field — Referrals": "field_worker",
        # Phase 22: the crew's app, as the seed's field worker (the driver of
        # the dispatched API-AMB-02).
        "NGO Field — Ambulance": "field_worker",
    },
}
SKIP_FOLDERS = {"Auth", "Patient Signup"}
# Single requests that need a different role from their folder's.
REQUEST_ROLE = {
    "Create Clinical Tag — Org-Level": "hospital_admin",
    "Create Clinical Tag — Location-Level": "hospital_admin",
    "Update Clinical Tag": "hospital_admin",
    "Delete Clinical Tag": "hospital_admin",
    # Phase 11: the receiving hospital's side of a transfer, as the seed's
    # second hospital (the sender's requests run as the folder's hospital_admin).
    "List Incoming Transfers": "receiving_admin",
    "Decline Transfer": "receiving_admin",
    "Accept Transfer": "receiving_admin",
    # Phase 12: the population insight is a clinician's own (admins get 403).
    "Get Population Insight": "provider",
    # Phase 19: a video call's link is its own clinician's (the seed's provider).
    "Get Join Link": "provider",
}


def chunks(folder: dict, role: str) -> list[tuple[str, dict]]:
    """Split a folder into runs of consecutive requests that share a role, keeping their order."""
    out: list[tuple[str, dict]] = []
    for item in folder.get("item", []):
        item_role = REQUEST_ROLE.get(item.get("name", ""), role)
        if out and out[-1][0] == item_role:
            out[-1][1]["item"].append(item)
        else:
            out.append((item_role, {**folder, "item": [item]}))
    return out


def login(base_url: str, email: str, password: str) -> str:
    request = urllib.request.Request(
        f"{base_url}/api/auth/login/",
        data=json.dumps({"email": email, "password": password}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 -- URL is the operator's own
        return json.loads(response.read())["access"]


def only_gets(items: list) -> list:
    kept = []
    for item in items:
        if "item" in item:
            sub = only_gets(item["item"])
            if sub:
                kept.append({**item, "item": sub})
        elif item["request"]["method"] == "GET":
            kept.append(item)
    return kept


def run_folder(collection: dict, folder: dict, env: dict[str, str]) -> list[dict]:
    """Run one folder; ids its test scripts save are written back into ``env``."""
    single = copy.deepcopy(collection)
    single["item"] = [folder]
    with tempfile.TemporaryDirectory() as tmp:
        coll_path = Path(tmp) / "c.json"
        report = Path(tmp) / "r.json"
        exported = Path(tmp) / "env.json"
        coll_path.write_text(json.dumps(single))
        cmd = [
            "newman",
            "run",
            str(coll_path),
            "--reporters",
            "json",
            "--reporter-json-export",
            str(report),
            "--export-environment",
            str(exported),
        ]
        for key, value in env.items():
            cmd += ["--env-var", f"{key}={value}"]
        subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603
        if not report.exists():
            return [{"name": folder["name"], "method": "?", "status": "newman failed", "code": 0}]
        data = json.loads(report.read_text())
        if exported.exists():
            for value in json.loads(exported.read_text()).get("values", []):
                if value.get("key") not in ("access_token", "base_url") and value.get("value"):
                    env[value["key"]] = value["value"]
    rows = []
    for execution in data["run"]["executions"]:
        response = execution.get("response") or {}
        stream = (response.get("stream") or {}).get("data") or []
        body = bytes(stream).decode("utf-8", "replace") if isinstance(stream, list) else ""
        rows.append(
            {
                "name": execution["item"]["name"],
                "method": execution["request"]["method"],
                "code": response.get("code", 0),
                "status": response.get("status", execution.get("requestError", {}).get("message", "no response")),
                "body": body,
            }
        )
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=["full", "read-only"], required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--collection", choices=["web", "mobile", "both"], default="both")
    parser.add_argument("--email", help="read-only mode: the account to sign in as")
    parser.add_argument("--role", default="hospital_admin", help="read-only mode: that account's role")
    parser.add_argument("--password-env", default="API_CHECK_PASSWORD")
    parser.add_argument("--var", action="append", default=[], help="KEY=VALUE collection variable (repeatable)")
    parser.add_argument("--show-errors", action="store_true", help="print the body of every non-2xx response")
    args = parser.parse_args()
    base_url = args.base_url.rstrip("/")

    variables: dict[str, str] = dict(v.split("=", 1) for v in args.var)
    tokens: dict[str, str] = {}
    if args.mode == "full":
        seed = subprocess.run(  # noqa: S603
            ["uv", "run", "python", "manage.py", "seed_api_check"],  # noqa: S607
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        seed_data = json.loads(seed[seed.index("{") :])
        variables = {**seed_data["vars"], **variables}
        for role, email in seed_data["logins"].items():
            tokens[role] = login(base_url, email, seed_data["password"])
    else:
        if not args.email:
            parser.error("--email is required in read-only mode")
        password = os.environ.get(args.password_env)
        if not password:
            parser.error(f"set the password in the environment variable {args.password_env}")
        tokens[args.role] = login(base_url, args.email, password)

    failures = 0
    names = ["web", "mobile"] if args.collection == "both" else [args.collection]
    for name in names:
        collection = json.loads(COLLECTIONS[name].read_text(encoding="utf-8"))
        default_role = "patient" if name == "mobile" else "hospital_admin"
        print(f"\n=== {collection['info']['name']} ({args.mode}) against {base_url}")
        for folder in collection["item"]:
            if folder["name"] in SKIP_FOLDERS:
                continue
            role = FOLDER_ROLE[name].get(folder["name"], default_role)
            if role not in tokens:
                print(f"--- {folder['name']}: skipped (no {role} login)")
                continue
            if args.mode == "read-only":
                kept = only_gets(folder.get("item", []))
                if not kept:
                    continue
                folder = {**folder, "item": kept}
            print(f"--- {folder['name']} (as {role})")
            rows = []
            for chunk_role, chunk in chunks(folder, role):
                if chunk_role not in tokens:
                    continue
                env = {"base_url": base_url, "access_token": tokens[chunk_role], **variables}
                rows += run_folder(collection, chunk, env)
                variables.update({k: v for k, v in env.items() if k not in ("access_token", "base_url")})
            for row in rows:
                code = row["code"]
                mark = "ok " if 200 <= code < 300 else ("ERR" if code >= 500 or code == 0 else "4xx")
                failures += mark == "ERR"
                print(f"  {mark} {code:>3} {row['method']:<6} {row['name']}")
                if mark != "ok " and args.show_errors:
                    print(f"        {row['body'][:300]}")
    print(f"\n{failures} request(s) with a server error or no response.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
