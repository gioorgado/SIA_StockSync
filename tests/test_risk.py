"""Tests 1-4: the risk score (pure functions, no database)."""
from equipment import risk

W = risk.DEFAULT_WEIGHTS
T = risk.DEFAULT_THRESHOLDS


def test_1_worked_example_gives_73_6_high():
    cats = {"Hardware": 72, "Network": 40, "Peripherals": 85, "Stability": 60, "Age": 50}
    base = risk.base_score(cats, W)
    assert round(base, 1) == 63.6
    score = risk.final_score(base, 10, any_critical=False)
    assert score == 73.6
    assert risk.level_for(score) == "HIGH"


def test_2_sub_score_line():
    assert risk.sub_score(65, 65, 90) == 0
    assert risk.sub_score(40, 65, 90) == 0
    assert risk.sub_score(90, 65, 90) == 100
    assert risk.sub_score(120, 65, 90) == 100
    assert risk.sub_score(77.5, 65, 90) == 50


def test_3_critical_floor_and_level_splits():
    # only one metric at critical: base alone would be low, the floor lifts it to 70
    result = risk.score_reading({"printerErrors24h": 8, "cpuTempC": 50}, T, W, [])
    assert result["factors"]["base"] < 70
    assert result["score"] >= 70 and result["level"] == "HIGH"
    assert risk.level_for(39.9) == "LOW"
    assert risk.level_for(40) == "MEDIUM"
    assert risk.level_for(69.9) == "MEDIUM"
    assert risk.level_for(70) == "HIGH"


def test_4_trend_bonus():
    flat = {"Hardware": 10, "Network": 10, "Peripherals": 10, "Stability": 10, "Age": 10}
    assert risk.trend_bonus([flat] * 5) == (0.0, [])  # fewer than 6 scores

    def history(rising: list[str]):
        rows = []
        for i in range(6):
            row = dict(flat)
            for c in rising:
                row[c] = 10 if i < 3 else 20  # newest 3 average 10 points above the 3 before
            rows.append(row)
        return rows

    assert risk.trend_bonus(history(["Hardware", "Network"]))[0] == 10
    assert risk.trend_bonus(history(["Hardware", "Network", "Peripherals", "Stability"]))[0] == 15  # capped
