"""Give the Postman collections test scripts that save the ids each request returns.

Without them, a Get/Update/Delete after a Create runs with an empty
``{{x_id}}`` and answers 404, so neither a person clicking through Postman nor
``scripts/api_check/run.py`` can exercise the folder in order. Idempotent: it
replaces the scripts it owns (marked with ``// chain-ids``) and leaves any
other test script alone. Run it after adding requests:

    uv run python scripts/api_check/chain_ids.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.postman import Collection  # noqa: E402

MARK = "// chain-ids"

# request name -> list of (variable, JS expression on `b`, the parsed JSON body)
CREATES: dict[str, list[tuple[str, str]]] = {
    "Create Location": [("target_location_id", "b.id")],
    "Invite Staff": [("staff_id", "b.id")],
    "Create Secondary Provider": [("secondary_provider_id", "b.id")],
    "Create Patient Status": [("status_id", "b.id")],
    "Register a Device": [("device_id", "b.id")],
    "Create Device Model": [("device_model_id", "b.id")],
    "Create Clinical Tag — Org-Level": [("tag_id", "b.id")],
    "Create Monitoring Session": [("session_id", "b.id || (b.session && b.session.id)")],
    "Create Monitoring Note": [("note_id", "b.id || (b.note && b.note.id)")],
    "Create Combined (Session + Note + Tags)": [
        ("session_id", "b.session && b.session.id"),
        ("note_id", "b.note && b.note.id"),
    ],
    "Create Note Template — Org-Level": [("note_template_id", "b.id")],
    "Create Status Label — Org-Level": [("label_id", "b.id")],
    "Create Platform Summary Template": [("template_id", "b.id")],
    "Create Care Plan Adjustment": [("adjustment_id", "b.id")],
    "Create Care Plan Medication": [
        (
            "care_plan_medication_id",
            "b.medications && b.medications.length && b.medications[b.medications.length - 1].id",
        )
    ],
    "Create Care Plan Note": [("care_plan_note_id", "b.notes && b.notes.length && b.notes[b.notes.length - 1].id")],
    "Send Request to Hospital": [("patient_request_id", "b.id")],
    # Phase 6: documents, pre-fill jobs, lab reviews.
    "Upload Patient Document": [("document_id", "b.id")],
    "Create Extraction — Onboarding Pre-fill": [("extraction_id", "b.extraction && b.extraction.id")],
    "Create Extraction — Pregnancy Pre-fill": [("extraction_id", "b.extraction && b.extraction.id")],
    "Upload Lab Report for Patient": [("lab_review_id", "b.id")],
    "Upload Lab Report": [("my_document_id", "b.id")],
    "Create Extraction - ID Document": [("my_extraction_id", "b.extraction && b.extraction.id")],
    # Phase 7: emergency contacts (web, then her app).
    "Create Emergency Contact": [("emergency_contact_id", "b.id")],
    "Create My Emergency Contact": [("my_emergency_contact_id", "b.id")],
    # Phase 8: slots, appointments, instructions (web); symptom reports and
    # appointments (her app).
    "Create Slot": [("slot_id", "b.id")],
    "Book Appointment for Patient": [("appointment_id", "b.id")],
    "Reschedule Appointment": [("appointment_id", "b.id")],
    "Create Instruction": [("instruction_id", "b.id")],
    "Create Symptom Report": [("my_symptom_report_id", "b.id")],
    "Book Appointment": [("my_appointment_id", "b.id")],
    "Reschedule My Appointment": [("my_appointment_id", "b.id")],
    # Phase 10A: the NGO portal's members and service areas.
    "Invite Member": [("ngo_member_id", "b.id")],
    # Phase 21: NGO field work (the field app's clock, a member's copy for an
    # edit, the drafts the folders go on to publish / open).
    "Get Field Bootstrap": [("field_since", "b.server_time")],
    "Get Community Member": [("community_member_updated_at", "b.updated_at")],
    "Create Visit Checklist": [("new_checklist_id", "b.id")],
    "Create Survey": [("new_survey_id", "b.id")],
    "Add Service Area": [("ngo_service_area_id", "b.id")],
    # Phase 22: the item, shift and training record their folders go on to
    # read, change and retire / cancel / withdraw.
    "Create Supply Item": [("new_supply_item_id", "b.id")],
    "Create Crew Shift": [("crew_shift_id", "b.id")],
    "Create Training Record": [("training_record_id", "b.id")],
    # Phase 10B: fleet, camps, programmes, beneficiaries, the hospital's own request.
    "Create Ambulance": [("ambulance_id", "b.id")],
    "Create Crew Member": [("crew_member_id", "b.id")],
    "Create Camp": [("camp_id", "b.id")],
    "Create Programme": [("programme_id", "b.id")],
    "Enrol Beneficiary": [("beneficiary_id", "b.id")],
    "Request Ambulance for Patient": [("hospital_emergency_case_id", "b.id")],
    # Phase 11: the transfer the folder itself requests (accepted later in it).
    "Request Patient Transfer": [("transfer_id", "b.id")],
    # Phase 12: the export Get Export polls.
    "Create Export": [("report_export_id", "b.id")],
    # Phase 13: her data export and closure request (Get polls the latest; the
    # ids are only informative).
    "Request My Data Export": [("my_data_export_id", "b.id")],
    "Request Account Closure": [("my_account_closure_id", "b.id")],
    # Phase 14: her food entry and the meal photo she confirms.
    "Create My Food Entry": [("my_food_entry_id", "b.id")],
    "Upload Meal Photo": [("meal_photo_id", "b.id")],
    # Phase 15: a cuff calibration check and a model validation.
    "Create Calibration Check": [("calibration_check_id", "b.id")],
    "Create Device Model Validation": [("device_model_validation_id", "b.id")],
    # Phase 16: the antenatal visit Get/Update Visit read.
    "Create Pregnancy Visit": [("visit_id", "b.id")],
    # Phase 18: printouts (web, then her app).
    "Create Printout": [("printout_id", "b.id")],
    "Request My Printout": [("my_printout_id", "b.id")],
    # Phase 19: her family invitation (then get, update, re-send, revoke it).
    "Invite Family Member": [("my_family_grant_id", "b.id")],
    # Phase 17: a task and a draft handover for their Get/Update/Complete/Submit.
    "Create Task": [("task_id", "b.id")],
    "Create Handover": [("handover_id", "b.id")],
    # Phase 20: the console's content versions and announcement, and the
    # support requests the hospital and NGO folders open.
    "Create Content Version": [("content_version_id", "b.id")],
    "Create Content Version to Reject": [("reject_content_version_id", "b.id")],
    "Create Consent Text Version": [("consent_version_id", "b.id")],
    "Create Announcement": [("console_announcement_id", "b.id")],
    "Create Support Request": [("support_ticket_id", "b.id")],
    "Create NGO Support Request": [("ngo_support_ticket_id", "b.id")],
    # Phase 23: the console's own plan, invoice and IP rule, and the import the
    # hospital folder uploads (Get Import keeps reading the seed's).
    "Create Plan": [("new_plan_id", "b.id")],
    "Create Invoice": [("console_invoice_id", "b.id")],
    "Create IP Rule": [("ip_rule_id", "b.id")],
    "Upload Import": [("uploaded_import_id", "b.id")],
    # Phase 9: a two-factor login hands back an mfa_token for Verify Two-Factor Code.
    "Login": [("mfa_token", "b.mfa_token")],
    # Always overwritten (a session id from another account would only be a
    # 404), preferring a session other than the one running the collection.
    "List My Sessions": [
        (
            "auth_session_id",
            "((b.results || []).filter(r => !r.is_current)[0] || (b.results || [])[0] || {}).id",
        )
    ],
}
# List requests that fill an id only when it is still empty (first row).
LISTS: dict[str, list[tuple[str, str]]] = {
    "List Notifications": [("notification_id", "b.results && b.results[0] && b.results[0].id")],
    "List My Notifications": [("my_notification_id", "b.results && b.results[0] && b.results[0].id")],
    "Requests From Patients": [("patient_request_id", "b.results && b.results[0] && b.results[0].id")],
    "List Care Plans": [("care_plan_id", "b.results && b.results[0] && b.results[0].id")],
    "List Lab Reviews": [("lab_review_id", "b.results && b.results[0] && b.results[0].id")],
    "List My Documents": [("my_document_id", "b.results && b.results[0] && b.results[0].id")],
    "List My Care Plans": [("care_plan_id", "b.results && b.results[0] && b.results[0].id")],
    "List Hospital Preferences": [("preference_id", "b.results && b.results[0] && b.results[0].id")],
    "List Symptom Reports": [("symptom_report_id", "b.results && b.results[0] && b.results[0].id")],
    "List Today's Doses": [("dose_id", "b.doses && b.doses[0] && b.doses[0].id")],
    "Get My Exercise": [("exercise_item_key", "b.items && b.items[0] && b.items[0].item_key")],
    "List My Instructions": [("my_instruction_id", "b.results && b.results[0] && b.results[0].id")],
    # Phase 10A: ids the seed did not provide.
    "List NGO Applications": [("ngo_review_id", "b.results && b.results[0] && b.results[0].id")],
    "List Band Applications": [("band_application_id", "b.results && b.results[0] && b.results[0].id")],
    "List Tasks": [("ngo_task_id", "b.results && b.results[0] && b.results[0].id")],
    # Phase 10B: the NGO member's own feed.
    "List NGO Notifications": [("ngo_notification_id", "b.results && b.results[0] && b.results[0].id")],
    # Phase 11: the sender's history copy, made by Accept Transfer.
    "List Transferred Patients": [("transferred_patient_id", "b.results && b.results[0] && b.results[0].id")],
    # Phase 9: the console's ids, when the seed did not provide them.
    "List Hospitals": [("pending_hospital_id", "b.results && b.results[0] && b.results[0].id")],
    "List Deactivation Requests": [
        ("deactivation_request_id", "b.results && b.results[0] && b.results[0].id"),
    ],
    # Phase 20: the platform admin's own feed (support notifications).
    "List Platform Notifications": [
        ("platform_notification_id", "b.results && b.results[0] && b.results[0].id"),
    ],
    "List Platform Summary Templates": [
        ("template_id", "(b.results || b)[0] && (b.results || b)[0].id"),
    ],
}


def script(pairs: list[tuple[str, str]], only_if_empty: bool) -> list[str]:
    lines = [
        MARK + " (generated by scripts/api_check/chain_ids.py; saves ids for the requests after this one)",
        "if (pm.response.code >= 200 && pm.response.code < 300) {",
        "  let b = {};",
        "  try { b = pm.response.json(); } catch (e) {}",
    ]
    for var, expr in pairs:
        guard = f" && !pm.variables.get('{var}')" if only_if_empty else ""
        lines += [
            f"  const v_{var} = {expr};",
            f"  if (v_{var}{guard}) {{",
            f"    pm.collectionVariables.set('{var}', v_{var});",
            f"    try {{ pm.environment.set('{var}', v_{var}); }} catch (e) {{}}",
            "  }",
        ]
    lines.append("}")
    return lines


def apply(collection: Collection) -> int:
    changed = 0

    def walk(items: list) -> None:
        nonlocal changed
        for item in items:
            if "item" in item:
                walk(item["item"])
                continue
            pairs, only_if_empty = CREATES.get(item["name"]), False
            if pairs is None:
                pairs, only_if_empty = LISTS.get(item["name"]), True
            if pairs is None:
                continue
            events = [
                e
                for e in item.get("event", [])
                if not (e.get("listen") == "test" and MARK in "\n".join(e["script"].get("exec", [])))
            ]
            events.append(
                {"listen": "test", "script": {"type": "text/javascript", "exec": script(pairs, only_if_empty)}}
            )
            item["event"] = events
            changed += 1

    walk(collection.data["item"])
    known = {v["key"] for v in collection.data.get("variable", [])}
    for pairs in [*CREATES.values(), *LISTS.values()]:
        for var, _ in pairs:
            if var not in known:
                collection.data.setdefault("variable", []).append({"key": var, "value": ""})
                known.add(var)
    return changed


if __name__ == "__main__":
    for c in (Collection.web(), Collection.mobile()):
        n = apply(c)
        c.save()
        print(f"{c.path.name}: {n} request(s) chained")
