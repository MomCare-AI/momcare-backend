"""The flag-rate measurement reads both CSV layouts and never invents values."""

from __future__ import annotations

from momcare_model.flag_rate import flag_rate, read_rows


def test_uci_layout_converts_mmol_and_counts_levels(tmp_path):
    path = tmp_path / "uci.csv"
    path.write_text(
        "﻿Age,SystolicBP,DiastolicBP,BS,BodyTemp,HeartRate,RiskLevel\n"
        "25,120,80,5.0,98,80,low risk\n"  # 90 mg/dL random: all Low
        "35,165,95,7.0,98,80,high risk\n"  # SBP >= 160: High
        "30,120,95,7.0,98,80,mid risk\n",  # DBP 90-109: one Medium
        encoding="utf-8",
    )
    layout, rows = read_rows(path)
    assert layout == "uci"
    assert rows[0]["blood_glucose"] == 90.1
    assert rows[1]["label"] == "high"

    result = flag_rate(rows)
    assert result["counts"] == {"low": 1, "medium": 1, "high": 1, "not_assessed": 0}
    assert result["flagged_percent"] == 66.7
    assert result["by_label"]["high"]["high"] == 1
    assert result["drivers"]["systolic_bp:severe_high"] == 1


def test_momcare_layout_and_missing_values(tmp_path):
    path = tmp_path / "momcare.csv"
    path.write_text(
        "age,systolic_bp,diastolic_bp,body_temp_f,heart_rate,hemoglobin,blood_glucose,stress_score,"
        "phys_activity_score,risk_level\n"
        "28,118,76,98.2,82,12.1,92,3,6,0\n"
        ",,,,,,,5,5,1\n",
        encoding="utf-8",
    )
    layout, rows = read_rows(path)
    assert layout == "momcare"
    result = flag_rate(rows)
    # A row with nothing the net checks is "not assessed", never Low.
    assert result["counts"]["not_assessed"] == 1
    assert result["counts"]["low"] == 1
