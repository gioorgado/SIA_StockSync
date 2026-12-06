"""API key check, role check, and JSON error responses for the four services."""
from dataclasses import dataclass

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from common.config import env

CASHIER = "Cashier"
STOCK_CLERK = "Stock Clerk"
TECHNICIAN = "Technician"
MANAGER = "Manager"
ROLES = [MANAGER, CASHIER, STOCK_CLERK, TECHNICIAN]


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message


@dataclass
class Caller:
    kind: str          # "user" (through the Portal) or "service"
    name: str          # username or calling service name
    role: str | None   # set for users only


def api_caller(accepted: dict[str, str]):
    """FastAPI dependency. `accepted` maps an env key name to the caller it identifies,
    e.g. {"INVENTORY_API_KEY": "pos"}. The Portal key is always accepted."""

    def dependency(request: Request) -> Caller:
        key = request.headers.get("X-API-Key", "")
        portal_key = env("PORTAL_API_KEY")
        if key and portal_key and key == portal_key:
            user = request.headers.get("X-User", "")
            role = request.headers.get("X-Role", "")
            if not user or role not in ROLES:
                raise ApiError(401, "Portal calls must include X-User and X-Role")
            return Caller("user", user, role)
        for env_name, caller_name in accepted.items():
            expected = env(env_name)
            if key and expected and key == expected:
                return Caller("service", caller_name, None)
        raise ApiError(401, "Missing or invalid API key")

    return dependency


def allow(caller: Caller, roles=(), services=()):
    if caller.kind == "user" and caller.role in roles:
        return
    if caller.kind == "service" and caller.name in services:
        return
    raise ApiError(403, "Not allowed")


def install_error_handlers(app: FastAPI):
    @app.exception_handler(ApiError)
    async def api_error(request, exc: ApiError):
        return JSONResponse({"error": exc.message}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def bad_input(request, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", []) if p != "body")
        return JSONResponse({"error": f"Bad input: {where} {first.get('msg', '')}".strip()}, status_code=400)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, exc: StarletteHTTPException):
        return JSONResponse({"error": str(exc.detail)}, status_code=exc.status_code)
