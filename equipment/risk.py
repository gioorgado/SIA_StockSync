"""Equipment risk score. Plain functions, no database code.

thresholds: {metric: (category, healthy, critical)}
weights:    {category: weight}
"""

DEFAULT_WEIGHTS = {"Hardware": 0.30, "Network": 0.20, "Peripherals": 0.20, "Stability": 0.20, "Age": 0.10}

DEFAULT_THRESHOLDS = {
    "cpuTempC": ("Hardware", 65, 90),
    "diskUsedPct": ("Hardware", 70, 95),
    "memoryUsedPct": ("Hardware", 75, 95),
    "latencyMs": ("Network", 50, 400),
    "packetLossPct": ("Network", 0.5, 5),
    "printerErrors24h": ("Peripherals", 0, 8),
    "scannerFailRatePct": ("Peripherals", 2, 15),
    "unplannedReboots7d": ("Stability", 0, 5),
    "transactionErrorPct": ("Stability", 0.5, 3),
    "agePct": ("Age", 60, 100),
}

CALCULATED = {"agePct"}  # never sent by devices
SENT_METRICS = [m for m in DEFAULT_THRESHOLDS if m not in CALCULATED]

LABELS = {
    "cpuTempC": "CPU temperature (°C)", "diskUsedPct": "Disk used (%)", "memoryUsedPct": "Memory used (%)",
    "latencyMs": "Network latency (ms)", "packetLossPct": "Packet loss (%)",
    "printerErrors24h": "Printer errors (24h)", "scannerFailRatePct": "Scanner fail rate (%)",
    "unplannedReboots7d": "Unplanned reboots (7d)", "transactionErrorPct": "Transaction errors (%)",
    "agePct": "Age (% of expected life)",
}

ACTIONS = {
    "cpuTempC": "Check ventilation and fans",
    "diskUsedPct": "Free up or replace the disk",
    "memoryUsedPct": "Close unused programs or add memory; restart the device",
    "latencyMs": "Check the network cable, switch, and router",
    "packetLossPct": "Check the network cable, switch, and router",
    "printerErrors24h": "Check the printer head, paper path, and cable",
    "scannerFailRatePct": "Clean the scanner window and check its cable",
    "unplannedReboots7d": "Check the power supply and system logs",
    "transactionErrorPct": "Check the POS software and its connection",
    "agePct": "Plan a replacement for this device",
}

LOW, MEDIUM, HIGH = "LOW", "MEDIUM", "HIGH"


def sub_score(value: float, healthy: float, critical: float) -> float:
    """0 at or below healthy, 100 at or above critical, a straight line in between."""
    if value <= healthy:
        return 0.0
    if value >= critical:
        return 100.0
    return (value - healthy) / (critical - healthy) * 100


def category_scores(values: dict, thresholds: dict) -> tuple[dict, dict]:
    """Return (sub-scores per metric, average sub-score per category). Categories without data are left out."""
    subs, grouped = {}, {}
    for metric, value in values.items():
        if metric not in thresholds or value is None:
            continue
        category, healthy, critical = thresholds[metric]
        subs[metric] = sub_score(value, healthy, critical)
        grouped.setdefault(category, []).append(subs[metric])
    cats = {c: sum(v) / len(v) for c, v in grouped.items()}
    return subs, cats


def scaled_weights(categories, weights: dict) -> dict:
    """Weights of the categories that have data, scaled up to add to 1."""
    total = sum(weights.get(c, 0) for c in categories)
    if total <= 0:
        return {c: 0.0 for c in categories}
    return {c: weights.get(c, 0) / total for c in categories}


def base_score(cats: dict, weights: dict) -> float:
    w = scaled_weights(cats.keys(), weights)
    return sum(w[c] * score for c, score in cats.items())


def trend_bonus(history: list[dict]) -> tuple[float, list[str]]:
    """history: category scores of the last scores, oldest first, including the current one.
    A category is rising if its average over the newest 3 is 5+ points above the 3 before.
    +5 per rising category, capped at 15. Fewer than 6 scores -> 0."""
    if len(history) < 6:
        return 0.0, []
    older, newer = history[-6:-3], history[-3:]
    rising = []
    for category in newer[-1]:
        old_vals = [h[category] for h in older if category in h]
        new_vals = [h[category] for h in newer if category in h]
        if len(old_vals) == 3 and len(new_vals) == 3:
            if sum(new_vals) / 3 - sum(old_vals) / 3 >= 5:
                rising.append(category)
    return float(min(15, 5 * len(rising))), rising


def final_score(base: float, trend: float, any_critical: bool) -> float:
    score = round(min(100.0, base + trend), 1)
    if any_critical:
        score = max(score, 70.0)
    return score


def level_for(score: float) -> str:
    if score >= 70:
        return HIGH
    if score >= 40:
        return MEDIUM
    return LOW


def top_factors(values: dict, subs: dict, thresholds: dict, weights: dict, n: int = 3) -> list[dict]:
    """The metrics that add the most points to the score."""
    counts = {}
    for metric in subs:
        counts[thresholds[metric][0]] = counts.get(thresholds[metric][0], 0) + 1
    w = scaled_weights(counts.keys(), weights)
    rows = []
    for metric, sub in subs.items():
        category = thresholds[metric][0]
        rows.append({"metric": metric, "label": LABELS.get(metric, metric), "value": values[metric],
                     "subScore": round(sub, 1), "points": round(sub * w[category] / counts[category], 1),
                     "action": ACTIONS.get(metric, "Inspect the device")})
    rows.sort(key=lambda r: (-r["points"], r["metric"]))
    return [r for r in rows if r["points"] > 0][:n]


def score_reading(values: dict, thresholds: dict, weights: dict, previous: list[dict]) -> dict:
    """values: metric values to use (current reading plus carried-forward ones, plus agePct).
    previous: category scores of earlier scores since baseline, oldest first.
    Returns score, level, and factors."""
    subs, cats = category_scores(values, thresholds)
    base = base_score(cats, weights)
    trend, rising = trend_bonus(previous + [cats])
    any_critical = any(s >= 100 for s in subs.values())
    score = final_score(base, trend, any_critical)
    used = {m: values[m] for m in subs}
    return {
        "score": score,
        "level": level_for(score),
        "factors": {
            "values": used,
            "subScores": {m: round(s, 1) for m, s in subs.items()},
            "categoryScores": {c: round(s, 1) for c, s in cats.items()},
            "base": round(base, 1),
            "trend": trend,
            "risingCategories": rising,
            "criticalFloor": any_critical,
            "top": top_factors(used, subs, thresholds, weights),
        },
    }
