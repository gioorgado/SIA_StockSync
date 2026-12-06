"""Equipment service (port 8004): devices, readings, risk scores, alerts, maintenance. API only."""
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta

from fastapi import BackgroundTasks, Depends, FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlmodel import select

from common.config import as_utc, env, iso, now
from common.db import Database
from common.middleware import CorrelationIdMiddleware, get_logger, log_change
from common.outbox import (EmailLog, ProcessedRequest, list_emails, queue_email, resend_email, send_email_now,
                           send_queued, start_loop)
from common.security import MANAGER, TECHNICIAN, ApiError, Caller, allow, api_caller, install_error_handlers
from equipment import risk
from equipment.models import (Alert, CategoryWeight, Device, MaintenanceLog, Reading, RiskScore, SettingsChange,
                              Threshold)

DB = Database(env("EQUIPMENT_DB", "data/equipment.db"),
              [Device, Reading, RiskScore, Alert, MaintenanceLog, Threshold, CategoryWeight, SettingsChange,
               ProcessedRequest, EmailLog])
log = get_logger("equipment")
auth = api_caller({"EQUIPMENT_API_KEY": "telemetry"})
STAFF = [TECHNICIAN, MANAGER]
DEVICE_TYPES = ["POS_TERMINAL", "RECEIPT_PRINTER", "BARCODE_SCANNER", "NETWORK_DEVICE"]
ACTIVE_ALERT = ["OPEN", "NOTIFIED", "ACKNOWLEDGED"]
EMAILING_ALERT = ["OPEN", "NOTIFIED"]


def create_default_settings():
    with DB.session() as s:
        if not s.exec(select(Threshold)).first():
            for metric, (category, healthy, critical) in risk.DEFAULT_THRESHOLDS.items():
                s.add(Threshold(metric=metric, category=category, healthy=healthy, critical=critical))
        if not s.exec(select(CategoryWeight)).first():
            for category, weight in risk.DEFAULT_WEIGHTS.items():
                s.add(CategoryWeight(category=category, weight=weight))
        s.commit()


def load_settings(s) -> tuple[dict, dict]:
    thresholds = {t.metric: (t.category, t.healthy, t.critical) for t in s.exec(select(Threshold)).all()}
    weights = {w.category: w.weight for w in s.exec(select(CategoryWeight)).all()}
    return thresholds, weights


def on_email_sent(session, email: EmailLog):
    if email.alert_id:
        alert = session.get(Alert, email.alert_id)
        if alert:
            alert.last_emailed_at = now()
            if alert.status == "OPEN":
                alert.status = "NOTIFIED"


def send_now(email_ids: list[int]):
    for email_id in email_ids:
        send_email_now(DB, email_id, on_email_sent)


def check_escalations() -> list[int]:
    """24-hour escalation: active alerts not acknowledged, with no email for over 24 hours."""
    email_ids = []
    with DB.session() as s:
        alerts = s.exec(select(Alert).where(Alert.status.in_(EMAILING_ALERT))).all()
        for alert in alerts:
            since = as_utc(alert.last_emailed_at or alert.created_at)
            if now() - since <= timedelta(hours=24):
                continue
            device = s.get(Device, alert.device_id)
            latest = latest_score(s, alert.device_id)
            to = ", ".join(a for a in [env("MAINTENANCE_EMAIL"), env("MANAGER_EMAIL")] if a)
            subject, body = alert_email(device, latest, escalation=True)
            email_ids.append(queue_email(s, to, subject, body, alert_id=alert.id).id)
            alert.last_emailed_at = now()
            log_change(log, "system", f"alert {alert.id} escalated to manager")
        s.commit()
    return email_ids


def background_job():
    check_escalations()
    send_queued(DB, on_email_sent)


@asynccontextmanager
async def lifespan(app):
    DB.create_tables()
    create_default_settings()
    task = start_loop(background_job, log)
    yield
    task.cancel()


app = FastAPI(title="StockSync Equipment", lifespan=lifespan)
app.add_middleware(CorrelationIdMiddleware)
install_error_handlers(app)


@app.get("/health")
def health():
    if not DB.ok():
        return JSONResponse({"status": "down", "service": "equipment"}, status_code=503)
    return {"status": "ok", "service": "equipment"}


# ---------- helpers ----------

def latest_score(s, device_id: str) -> RiskScore | None:
    """The score of the newest reading (by recordedAt), not the newest arrival."""
    return s.exec(select(RiskScore).join(Reading, Reading.id == RiskScore.reading_id)
                  .where(RiskScore.device_id == device_id)
                  .order_by(Reading.recorded_at.desc(), RiskScore.id.desc())).first()


def score_json(s, rs: RiskScore | None) -> dict | None:
    if not rs:
        return None
    reading = s.get(Reading, rs.reading_id)
    return {"score": rs.score, "level": rs.level, "factors": rs.factors, "readingId": f"R-{rs.reading_id}",
            "recordedAt": iso(reading.recorded_at) if reading else None, "createdAt": iso(rs.created_at)}


def device_json(d: Device) -> dict:
    today = now().date()
    return {"id": d.id, "name": d.name, "type": d.type, "serialNo": d.serial_no, "location": d.location,
            "installDate": d.install_date.isoformat(), "expectedLifeMonths": d.expected_life_months,
            "warrantyEnd": d.warranty_end.isoformat() if d.warranty_end else None,
            "inWarranty": bool(d.warranty_end and d.warranty_end >= today), "status": d.status,
            "baselineAt": iso(d.baseline_at)}


def alert_json(a: Alert, device: Device | None = None) -> dict:
    return {"id": a.id, "deviceId": a.device_id, "deviceName": device.name if device else None, "score": a.score,
            "status": a.status, "createdAt": iso(a.created_at), "lastEmailedAt": iso(a.last_emailed_at),
            "lastEmailedScore": a.last_emailed_score, "acknowledgedBy": a.acknowledged_by,
            "acknowledgedAt": iso(a.acknowledged_at), "resolvedAt": iso(a.resolved_at)}


def age_pct(d: Device) -> float | None:
    if not d.install_date or not d.expected_life_months:
        return None
    months = (now().date() - d.install_date).days / 30.44
    return round(months / d.expected_life_months * 100, 1)


def alert_email(device: Device, rs: RiskScore | None, escalation: bool = False) -> tuple[str, str]:
    score = rs.score if rs else 0
    level = rs.level if rs else risk.HIGH
    top = rs.factors.get("top", []) if rs else []
    prefix = "ESCALATION (24h unresolved): " if escalation else ""
    subject = f"{prefix}HIGH risk: {device.name} ({device.id}) score {score}"
    lines = [f"{prefix}Device needs attention.", "",
             f"Device:   {device.name}", f"ID:       {device.id}", f"Location: {device.location}",
             f"Score:    {score}", f"Level:    {level}", "", "Top factors:"]
    for f in top:
        lines.append(f"  - {f['label']}: {f['value']} (sub-score {f['subScore']})")
    if top:
        lines += ["", f"Suggested action: {top[0]['action']}"]
    lines += ["", "Acknowledge the alert in the StockSync Portal, then record the maintenance when done."]
    return subject, "\n".join(lines) + "\n"


def get_device(s, device_id: str) -> Device:
    device = s.get(Device, device_id)
    if not device:
        raise ApiError(404, f"Device {device_id} not found")
    return device


def parse_time(text: str) -> datetime:
    try:
        dt = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        raise ApiError(400, "recordedAt must be an ISO date-time")
    return as_utc(dt)


# ---------- devices ----------

class DeviceIn(BaseModel):
    id: str
    name: str
    type: str
    serialNo: str
    location: str
    installDate: date
    warrantyEnd: date | None = None
    expectedLifeMonths: int = 60


@app.post("/api/v1/equipment", status_code=201)
def register_device(data: DeviceIn, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    if data.type not in DEVICE_TYPES:
        raise ApiError(400, f"Type must be one of {', '.join(DEVICE_TYPES)}")
    if not data.id.strip() or not data.name.strip() or not data.serialNo.strip() or data.expectedLifeMonths < 1:
        raise ApiError(400, "ID, name, serial number, and an expected life of 1+ months are required")
    with DB.session() as s:
        if s.get(Device, data.id.strip()):
            raise ApiError(409, f"Device {data.id} already exists")
        if s.exec(select(Device).where(Device.serial_no == data.serialNo.strip())).first():
            raise ApiError(409, f"Serial number {data.serialNo} is already registered")
        device = Device(id=data.id.strip(), name=data.name.strip(), type=data.type, serial_no=data.serialNo.strip(),
                        location=data.location.strip(), install_date=data.installDate,
                        warranty_end=data.warrantyEnd, expected_life_months=data.expectedLifeMonths)
        s.add(device)
        s.commit()
        result = device_json(device)
    log_change(log, caller.name, f"device {result['id']} registered")
    return result


# Fixed paths are declared before the /{device_id} paths so they are not taken as device IDs.
@app.get("/api/v1/equipment/risk-summary")
def risk_summary(caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    with DB.session() as s:
        result = []
        for d in s.exec(select(Device).order_by(Device.id)).all():
            row = device_json(d)
            row["risk"] = score_json(s, latest_score(s, d.id))
            active = s.exec(select(Alert).where(Alert.device_id == d.id, Alert.status.in_(ACTIVE_ALERT))).first()
            row["activeAlert"] = alert_json(active) if active else None
            result.append(row)
        return result


def settings_json(s) -> dict:
    thresholds = s.exec(select(Threshold)).all()
    order = list(risk.DEFAULT_THRESHOLDS)
    thresholds.sort(key=lambda t: order.index(t.metric) if t.metric in order else 99)
    weights = s.exec(select(CategoryWeight)).all()
    history = s.exec(select(SettingsChange).order_by(SettingsChange.id.desc()).limit(100)).all()
    return {"thresholds": [{"metric": t.metric, "label": risk.LABELS.get(t.metric, t.metric), "category": t.category,
                            "healthy": t.healthy, "critical": t.critical} for t in thresholds],
            "weights": {w.category: w.weight for w in weights},
            "history": [{"what": h.what, "oldValue": h.old_value, "newValue": h.new_value,
                         "changedBy": h.changed_by, "changedAt": iso(h.changed_at)} for h in history]}


@app.get("/api/v1/equipment/settings")
def get_settings(caller: Caller = Depends(auth)):
    allow(caller, [MANAGER])
    with DB.session() as s:
        return settings_json(s)


class ThresholdIn(BaseModel):
    metric: str
    healthy: float
    critical: float


class SettingsIn(BaseModel):
    thresholds: list[ThresholdIn] = []
    weights: dict[str, float] = {}


@app.put("/api/v1/equipment/settings")
def put_settings(data: SettingsIn, caller: Caller = Depends(auth)):
    allow(caller, [MANAGER])
    with DB.session() as s:
        if data.weights:
            current = {w.category for w in s.exec(select(CategoryWeight)).all()}
            if set(data.weights) != current:
                raise ApiError(400, f"Weights must be given for exactly: {', '.join(sorted(current))}")
            if any(w < 0 for w in data.weights.values()) or abs(sum(data.weights.values()) - 1.0) > 0.001:
                raise ApiError(400, "Weights must be 0 or more and add up to 1.0")
        for t in data.thresholds:
            if not s.get(Threshold, t.metric):
                raise ApiError(400, f"Unknown metric {t.metric}")
            if t.healthy >= t.critical:
                raise ApiError(400, f"{t.metric}: healthy must be below critical")
        changes = []
        for t in data.thresholds:
            row = s.get(Threshold, t.metric)
            for field in ("healthy", "critical"):
                old, new = getattr(row, field), getattr(t, field)
                if old != new:
                    setattr(row, field, new)
                    changes.append(SettingsChange(what=f"{t.metric}.{field}", old_value=str(old), new_value=str(new),
                                                  changed_by=caller.name))
        for category, weight in data.weights.items():
            row = s.get(CategoryWeight, category)
            if row.weight != weight:
                changes.append(SettingsChange(what=f"weight.{category}", old_value=str(row.weight),
                                              new_value=str(weight), changed_by=caller.name))
                row.weight = weight
        for c in changes:
            s.add(c)
        s.commit()
        result = settings_json(s)
    for c in changes:
        log_change(log, caller.name, f"setting {c.what}: {c.old_value} -> {c.new_value}")
    return result


@app.get("/api/v1/equipment/{device_id}")
def device_detail(device_id: str, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    with DB.session() as s:
        device = get_device(s, device_id)
        result = device_json(device)
        result["agePct"] = age_pct(device)
        result["risk"] = score_json(s, latest_score(s, device_id))
        scores = s.exec(select(RiskScore).join(Reading, Reading.id == RiskScore.reading_id)
                        .where(RiskScore.device_id == device_id)
                        .order_by(Reading.recorded_at.desc(), RiskScore.id.desc()).limit(20)).all()
        result["scores"] = [score_json(s, rs) for rs in scores]
        alerts = s.exec(select(Alert).where(Alert.device_id == device_id).order_by(Alert.id.desc())).all()
        result["alerts"] = [alert_json(a, device) for a in alerts]
        logs = s.exec(select(MaintenanceLog).where(MaintenanceLog.device_id == device_id)
                      .order_by(MaintenanceLog.id.desc())).all()
        result["maintenance"] = [{"id": m.id, "action": m.action, "technician": m.technician,
                                  "performedAt": iso(m.performed_at), "alertId": m.alert_id} for m in logs]
        return result


# ---------- telemetry ----------

class TelemetryIn(BaseModel):
    recordedAt: str
    metrics: dict


@app.post("/api/v1/equipment/{device_id}/telemetry", status_code=202)
def telemetry(device_id: str, data: TelemetryIn, tasks: BackgroundTasks, caller: Caller = Depends(auth),
              idempotency_key: str = Header(...)):
    allow(caller, services=["telemetry"])
    recorded_at = parse_time(data.recordedAt)
    if not data.metrics:
        raise ApiError(400, "At least one metric is required")
    for name, value in data.metrics.items():
        if name not in risk.SENT_METRICS:
            raise ApiError(400, f"Unknown metric {name}")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ApiError(400, f"Metric {name} must be a number of 0 or more")
    email_ids = []
    with DB.session() as s:
        device = get_device(s, device_id)
        existing = s.exec(select(Reading).where(Reading.idempotency_key == idempotency_key)).first()
        if existing:
            return JSONResponse({"status": "accepted", "readingId": f"R-{existing.id}"}, status_code=200)
        reading = Reading(device_id=device_id, recorded_at=recorded_at, metrics=data.metrics,
                          idempotency_key=idempotency_key)
        s.add(reading)
        s.flush()
        result = {"status": "accepted", "readingId": f"R-{reading.id}"}

        latest = latest_score(s, device_id)
        latest_reading = s.get(Reading, latest.reading_id) if latest else None
        if latest_reading and recorded_at < as_utc(latest_reading.recorded_at):
            s.commit()  # a late, older reading: saved but not scored
            log_change(log, caller.name, f"late reading {result['readingId']} for {device_id} saved, not scored")
            return JSONResponse(result, status_code=202)

        # values: this reading, plus the last known value of each missing metric since baseline_at
        q = select(Reading).where(Reading.device_id == device_id, Reading.recorded_at <= recorded_at,
                                  Reading.id != reading.id).order_by(Reading.recorded_at.desc())
        if device.baseline_at:
            q = q.where(Reading.recorded_at >= device.baseline_at)
        values = dict(data.metrics)
        for older in s.exec(q.limit(200)).all():
            for name, value in (older.metrics or {}).items():
                values.setdefault(name, value)
        age = age_pct(device)
        if age is not None:
            values["agePct"] = age

        hq = select(RiskScore).join(Reading, Reading.id == RiskScore.reading_id).where(
            RiskScore.device_id == device_id).order_by(Reading.recorded_at.desc(), RiskScore.id.desc())
        if device.baseline_at:
            hq = hq.where(Reading.recorded_at >= device.baseline_at)
        previous = [rs.factors["categoryScores"] for rs in reversed(s.exec(hq.limit(5)).all())]

        thresholds, weights = load_settings(s)
        scored = risk.score_reading(values, thresholds, weights, previous)
        rs = RiskScore(device_id=device_id, reading_id=reading.id, score=scored["score"], level=scored["level"],
                       factors=scored["factors"])
        s.add(rs)
        s.flush()

        if scored["level"] == risk.HIGH:
            email_ids = handle_high(s, device, rs)
        s.commit()
    log_change(log, caller.name, f"{device_id} reading {result['readingId']}: {scored['score']} {scored['level']}")
    tasks.add_task(send_now, email_ids)
    return JSONResponse(result, status_code=202)


def handle_high(s, device: Device, rs: RiskScore) -> list[int]:
    active = s.exec(select(Alert).where(Alert.device_id == device.id, Alert.status.in_(ACTIVE_ALERT))).first()
    if not active:
        alert = Alert(device_id=device.id, score=rs.score, last_emailed_score=rs.score)
        s.add(alert)
        s.flush()
        subject, body = alert_email(device, rs)
        log_change(log, "system", f"alert {alert.id} opened for {device.id} at {rs.score}")
        return [queue_email(s, env("MAINTENANCE_EMAIL"), subject, body, alert_id=alert.id).id]
    active.score = rs.score
    if active.status in EMAILING_ALERT and rs.score >= (active.last_emailed_score or 0) + 10:
        active.last_emailed_score = rs.score
        subject, body = alert_email(device, rs)
        log_change(log, "system", f"alert {active.id} score rose to {rs.score}, emailing again")
        return [queue_email(s, env("MAINTENANCE_EMAIL"), subject, body, alert_id=active.id).id]
    return []


@app.get("/api/v1/equipment/{device_id}/risk")
def device_risk(device_id: str, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    with DB.session() as s:
        get_device(s, device_id)
        latest = score_json(s, latest_score(s, device_id))
        if not latest:
            raise ApiError(404, f"No score yet for {device_id}")
        return {"deviceId": device_id, **latest}


class MaintenanceIn(BaseModel):
    action: str


@app.post("/api/v1/equipment/{device_id}/maintenance-logs", status_code=201)
def record_maintenance(device_id: str, data: MaintenanceIn, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    if not data.action.strip():
        raise ApiError(400, "Describe the maintenance that was done")
    with DB.session() as s:
        device = get_device(s, device_id)
        active = s.exec(select(Alert).where(Alert.device_id == device_id, Alert.status.in_(ACTIVE_ALERT))).first()
        entry = MaintenanceLog(device_id=device_id, action=data.action.strip(), technician=caller.name,
                               alert_id=active.id if active else None)
        s.add(entry)
        device.baseline_at = now()
        if active:
            active.status, active.resolved_at = "RESOLVED", now()
        s.commit()
        result = {"id": entry.id, "deviceId": device_id, "action": entry.action, "technician": entry.technician,
                  "performedAt": iso(entry.performed_at), "alertId": entry.alert_id,
                  "resolvedAlert": active.id if active else None}
    log_change(log, caller.name, f"maintenance on {device_id}: {data.action}; alert resolved: {result['resolvedAlert']}")
    return result


# ---------- alerts ----------

@app.get("/api/v1/alerts")
def list_alerts(status: str | None = None, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    with DB.session() as s:
        devices = {d.id: d for d in s.exec(select(Device)).all()}
        q = select(Alert).order_by(Alert.id.desc())
        if status:
            q = q.where(Alert.status == status)
        return [alert_json(a, devices.get(a.device_id)) for a in s.exec(q.limit(200)).all()]


@app.post("/api/v1/alerts/{alert_id}/acknowledge")
def acknowledge(alert_id: int, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    with DB.session() as s:
        alert = s.get(Alert, alert_id)
        if not alert:
            raise ApiError(404, "Alert not found")
        if alert.status in ("ACKNOWLEDGED", "RESOLVED"):
            raise ApiError(409, f"Alert is already {alert.status}")
        alert.status, alert.acknowledged_by, alert.acknowledged_at = "ACKNOWLEDGED", caller.name, now()
        s.commit()
        result = alert_json(alert, s.get(Device, alert.device_id))
    log_change(log, caller.name, f"alert {alert_id} acknowledged")
    return result


@app.get("/api/v1/emails")
def emails(status: str | None = None, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    return list_emails(DB, status)


@app.post("/api/v1/emails/{email_id}/resend")
def resend(email_id: int, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    status = resend_email(DB, email_id, on_email_sent)
    if status is None:
        raise ApiError(404, "Email not found")
    log_change(log, caller.name, f"resent email {email_id}: {status}")
    return {"id": email_id, "status": status}
