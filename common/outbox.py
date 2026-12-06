"""Generic reliability helpers shared by the services:
- ProcessedRequest: safe repeats (idempotency)
- PendingCall: save a call first, send it later if the other service is down
- EmailLog: every email, with retries and a Resend option
No business rules live here; services pass callbacks for what happens on success."""
import asyncio
from datetime import datetime

from sqlalchemy import Column, JSON
from sqlmodel import Field, Session, SQLModel, select

from common import http, mailer
from common.config import iso, now
from common.middleware import correlation_id

FINAL_ERRORS = {400, 401, 403, 404, 409, 422}
MAX_EMAIL_TRIES = 5


class ProcessedRequest(SQLModel, table=True):
    key: str = Field(primary_key=True)
    response: dict = Field(sa_column=Column(JSON))
    created_at: datetime = Field(default_factory=now)


class PendingCall(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    method: str
    url: str
    body: dict = Field(sa_column=Column(JSON))
    idempotency_key: str
    correlation_id: str
    attempts: int = 0
    last_error: str | None = None
    status: str = "PENDING"  # PENDING, SENT, FAILED
    created_at: datetime = Field(default_factory=now)


class EmailLog(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    to: str
    subject: str
    body: str
    status: str = "QUEUED"  # QUEUED, SENT, FAILED
    attempts: int = 0
    last_error: str | None = None
    created_at: datetime = Field(default_factory=now)
    sent_at: datetime | None = None
    po_id: int | None = None
    alert_id: int | None = None


# ---------- safe repeats ----------

def seen(session: Session, key: str) -> dict | None:
    row = session.get(ProcessedRequest, key)
    return row.response if row else None


def remember(session: Session, key: str, response: dict):
    """Add to the current transaction; the caller commits together with its change."""
    session.add(ProcessedRequest(key=key, response=response))


# ---------- pending calls ----------

def add_call(session: Session, method: str, url: str, body: dict, idempotency_key: str) -> PendingCall:
    call = PendingCall(method=method, url=url, body=body, idempotency_key=idempotency_key,
                       correlation_id=correlation_id.get())
    session.add(call)
    session.flush()
    return call


def deliver(db, call_id: int, api_key: str, on_success=None) -> str:
    """Try to send one PENDING call. Returns its status afterwards."""
    with db.session() as s:
        call = s.get(PendingCall, call_id)
        if call is None or call.status != "PENDING":
            return call.status if call else "MISSING"
        headers = {"X-API-Key": api_key, "Idempotency-Key": call.idempotency_key,
                   "X-Correlation-ID": call.correlation_id}
        call.attempts += 1
        try:
            status, data = http.send(call.method, call.url, call.body, headers)
        except Exception as exc:  # service unreachable: keep PENDING
            call.last_error = f"unreachable: {exc}"[:300]
            s.commit()
            return call.status
        if 200 <= status < 300:
            call.status = "SENT"
            call.last_error = None
            if on_success:
                on_success(s, call, data)
        elif status in FINAL_ERRORS:
            call.status = "FAILED"
            call.last_error = f"{status}: {data}"[:300]
        else:
            call.last_error = f"{status}: {data}"[:300]
        s.commit()
        return call.status


def deliver_pending(db, api_key: str, on_success=None):
    with db.session() as s:
        ids = s.exec(select(PendingCall.id).where(PendingCall.status == "PENDING").order_by(PendingCall.id)).all()
    for call_id in ids:
        deliver(db, call_id, api_key, on_success)


def retry_call(db, call_id: int, api_key: str, on_success=None) -> str | None:
    with db.session() as s:
        call = s.get(PendingCall, call_id)
        if call is None:
            return None
        call.status = "PENDING"
        s.commit()
    return deliver(db, call_id, api_key, on_success)


def list_calls(db, status: str | None):
    with db.session() as s:
        q = select(PendingCall).order_by(PendingCall.id.desc())
        if status:
            q = q.where(PendingCall.status == status)
        return [call_json(c) for c in s.exec(q).all()]


def call_json(c: PendingCall) -> dict:
    return {"id": c.id, "method": c.method, "url": c.url, "body": c.body, "idempotencyKey": c.idempotency_key,
            "correlationId": c.correlation_id, "attempts": c.attempts, "lastError": c.last_error,
            "status": c.status, "createdAt": iso(c.created_at)}


# ---------- emails ----------

def queue_email(session: Session, to: str, subject: str, body: str, po_id=None, alert_id=None) -> EmailLog:
    email = EmailLog(to=to, subject=subject, body=body, po_id=po_id, alert_id=alert_id)
    session.add(email)
    session.flush()
    return email


def send_email_now(db, email_id: int, on_sent=None) -> str:
    with db.session() as s:
        email = s.get(EmailLog, email_id)
        if email is None or email.status != "QUEUED":
            return email.status if email else "MISSING"
        email.attempts += 1
        try:
            mailer.send_email(email.to, email.subject, email.body)
        except Exception as exc:
            email.last_error = str(exc)[:300]
            if email.attempts >= MAX_EMAIL_TRIES:
                email.status = "FAILED"
            s.commit()
            return email.status
        email.status = "SENT"
        email.sent_at = now()
        email.last_error = None
        if on_sent:
            on_sent(s, email)
        s.commit()
        return email.status


def send_queued(db, on_sent=None):
    with db.session() as s:
        ids = s.exec(select(EmailLog.id).where(EmailLog.status == "QUEUED").order_by(EmailLog.id)).all()
    for email_id in ids:
        send_email_now(db, email_id, on_sent)


def resend_email(db, email_id: int, on_sent=None) -> str | None:
    with db.session() as s:
        email = s.get(EmailLog, email_id)
        if email is None:
            return None
        email.status = "QUEUED"
        email.attempts = 0
        s.commit()
    return send_email_now(db, email_id, on_sent)


def list_emails(db, status: str | None = None, po_id=None, alert_id=None):
    with db.session() as s:
        q = select(EmailLog).order_by(EmailLog.id.desc())
        if status:
            q = q.where(EmailLog.status == status)
        if po_id is not None:
            q = q.where(EmailLog.po_id == po_id)
        if alert_id is not None:
            q = q.where(EmailLog.alert_id == alert_id)
        return [email_json(e) for e in s.exec(q).all()]


def email_json(e: EmailLog) -> dict:
    return {"id": e.id, "to": e.to, "subject": e.subject, "body": e.body, "status": e.status,
            "attempts": e.attempts, "lastError": e.last_error, "createdAt": iso(e.created_at),
            "sentAt": iso(e.sent_at), "poId": e.po_id, "alertId": e.alert_id}


# ---------- background loop ----------

def start_loop(job, logger, seconds: int = 10) -> asyncio.Task:
    """Run `job()` (a normal function) every `seconds` in a worker thread."""

    async def loop():
        while True:
            await asyncio.sleep(seconds)
            try:
                await asyncio.to_thread(job)
            except Exception as exc:
                logger.error("background job failed: %s", exc)

    return asyncio.create_task(loop())
