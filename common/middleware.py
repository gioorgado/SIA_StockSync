"""Request ID (correlation ID) middleware and one-line change logging."""
import contextvars
import logging
import uuid

from starlette.middleware.base import BaseHTTPMiddleware

correlation_id: contextvars.ContextVar[str] = contextvars.ContextVar("correlation_id", default="-")


class _AddCorrelationId(logging.Filter):
    def filter(self, record):
        record.cid = correlation_id.get()
        return True


def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(f"stocksync.{name}")
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter(f"%(asctime)s [{name}] cid=%(cid)s %(message)s"))
        handler.addFilter(_AddCorrelationId())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


def log_change(logger: logging.Logger, who: str, what: str):
    logger.info("by=%s %s", who, what)


class CorrelationIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        cid = request.headers.get("X-Correlation-ID") or uuid.uuid4().hex[:12]
        token = correlation_id.set(cid)
        try:
            response = await call_next(request)
        finally:
            correlation_id.reset(token)
        response.headers["X-Correlation-ID"] = cid
        return response
