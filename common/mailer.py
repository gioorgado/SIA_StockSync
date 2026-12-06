"""Send one email with smtplib. With no SMTP_HOST, print it to the console instead."""
import smtplib
from email.message import EmailMessage

from common.config import env


def send_email(to: str, subject: str, body: str):
    """`to` may hold several addresses separated by commas. Raises on failure."""
    host = env("SMTP_HOST")
    if not host:
        print(f"\n--- EMAIL (console mode) ---\nTo: {to}\nSubject: {subject}\n\n{body}\n--- END EMAIL ---\n", flush=True)
        return
    msg = EmailMessage()
    msg["From"] = env("SMTP_FROM", "stocksync@localhost")
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    port = int(env("SMTP_PORT", "587"))
    with smtplib.SMTP(host, port, timeout=10) as smtp:
        if env("SMTP_USE_TLS", "true").lower() == "true":
            smtp.starttls()
        if env("SMTP_USER"):
            smtp.login(env("SMTP_USER"), env("SMTP_PASSWORD"))
        smtp.send_message(msg)
