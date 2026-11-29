"""Browser interface for the dispatcher, backed by the application service."""

from __future__ import annotations

import hmac
import hashlib
import json
import os
import secrets
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from supplier.application.service import (
    ApplicationError,
    ApplicationService,
)
from supplier.domain.errors import ScenarioValidationError
from supplier.storage.json_store import JsonStore


MAX_SCENARIO_BYTES = 1_048_576
CSRF_COOKIE = "supplier_csrf"
templates = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))
app = FastAPI(title="Supplier", version="0.1.0")
app.state.service = ApplicationService(JsonStore(os.environ.get("SUPPLIER_DATA_DIR", "./data")))
app.state.csrf_secret = secrets.token_bytes(32)


def _new_csrf_token(request: Request) -> str:
    nonce = secrets.token_urlsafe(32)
    signature = hmac.new(request.app.state.csrf_secret, nonce.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{nonce}.{signature}"


def _valid_csrf_token(request: Request, token: str) -> bool:
    try:
        nonce, signature = token.rsplit(".", 1)
    except ValueError:
        return False
    expected = hmac.new(request.app.state.csrf_secret, nonce.encode("ascii"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature, expected)


def _csrf(request: Request) -> str:
    token = request.cookies.get(CSRF_COOKIE)
    if not token or len(token) > 256 or not _valid_csrf_token(request, token):
        token = _new_csrf_token(request)
    request.state.csrf = token
    return token


@app.middleware("http")
async def csrf_and_request_size(request: Request, call_next):
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        length = request.headers.get("content-length")
        if length:
            try:
                if int(length) > MAX_SCENARIO_BYTES + 16_384:
                    return JSONResponse({"error": "REQUEST_TOO_LARGE", "message": "Запрос превышает допустимый размер."}, status_code=413)
            except ValueError:
                return JSONResponse({"error": "INVALID_CONTENT_LENGTH", "message": "Некорректный размер запроса."}, status_code=400)
        cookie = request.cookies.get(CSRF_COOKIE, "")
        supplied = request.headers.get("x-csrf-token", "")
        if request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
            form = await request.form()
            supplied = str(form.get("csrf_token", ""))
            request.state.parsed_form = form
        if not cookie or not supplied or not hmac.compare_digest(cookie, supplied) or not _valid_csrf_token(request, cookie):
            return JSONResponse({"error": "CSRF_FAILED", "message": "Проверка запроса не пройдена. Обновите страницу."}, status_code=403)
    response = await call_next(request)
    if request.method == "GET" and not request.cookies.get(CSRF_COOKIE):
        response.set_cookie(CSRF_COOKIE, _csrf(request), httponly=True, samesite="strict", secure=request.url.scheme == "https", path="/")
    return response


def _render(request: Request, *, error: str | None = None, field_errors: list[dict[str, str]] | None = None, status_code: int = 200):
    service: ApplicationService = request.app.state.service
    scenario = service.get_scenario()
    try:
        plan = service.get_plan() if scenario else None
    except ApplicationError:
        plan = None
    response = templates.TemplateResponse(
        request=request,
        name="index.html",
        context={"scenario": scenario, "plan": plan, "csrf_token": _csrf(request), "error": error,
                 "field_errors": field_errors or [], "scenario_json": json.dumps(scenario, ensure_ascii=False, indent=2) if scenario else ""},
        status_code=status_code,
    )
    if not request.cookies.get(CSRF_COOKIE):
        response.set_cookie(CSRF_COOKIE, request.state.csrf, httponly=True, samesite="strict", secure=request.url.scheme == "https", path="/")
    return response


def _field_errors(exc: ScenarioValidationError) -> list[dict[str, str]]:
    return [{"path": issue.path, "message": f"{issue.code}: {issue.message}"} for issue in exc.issues]


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return _render(request)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/scenario", response_class=HTMLResponse)
async def save_scenario(request: Request):
    form = getattr(request.state, "parsed_form", None) or await request.form()
    raw = str(form.get("scenario_json", ""))
    if len(raw.encode("utf-8")) > MAX_SCENARIO_BYTES:
        return _render(request, error=f"Размер сценария больше {MAX_SCENARIO_BYTES // 1024} КиБ.", status_code=413)
    try:
        scenario: Any = json.loads(raw)
    except json.JSONDecodeError as exc:
        return _render(request, field_errors=[{"path": f"строка {exc.lineno}, столбец {exc.colno}", "message": "Некорректный JSON."}], status_code=422)
    if not isinstance(scenario, dict):
        return _render(request, field_errors=[{"path": "$", "message": "Ожидается JSON-объект сценария."}], status_code=422)
    service: ApplicationService = request.app.state.service
    try:
        if service.get_scenario() is None:
            service.create_scenario(scenario)
        else:
            expected = int(str(form.get("expected_version", "")))
            service.edit_scenario(scenario, expected_version=expected)
    except ScenarioValidationError as exc:
        return _render(request, field_errors=_field_errors(exc), status_code=422)
    except (ApplicationError, ValueError) as exc:
        return _render(request, error=str(exc), status_code=409)
    return RedirectResponse("/", status_code=303)


@app.post("/calculate")
async def calculate(request: Request):
    try:
        request.app.state.service.calculate()
    except ScenarioValidationError as exc:
        return _render(request, field_errors=_field_errors(exc), status_code=422)
    except ApplicationError as exc:
        return _render(request, error=str(exc), status_code=409)
    return RedirectResponse("/", status_code=303)


@app.post("/approve")
async def approve(request: Request):
    try:
        request.app.state.service.approve_plan()
    except ApplicationError as exc:
        return _render(request, error=str(exc), status_code=409)
    return RedirectResponse("/", status_code=303)


@app.get("/export/plan.json")
async def export_plan(request: Request):
    try:
        plan = request.app.state.service.export_plan()
    except ApplicationError as exc:
        return JSONResponse({"error": exc.code, "message": str(exc)}, status_code=409)
    return JSONResponse(plan, headers={"Content-Disposition": 'attachment; filename="supplier-plan.json"'})


@app.post("/export/plan")
async def export_plan_action(request: Request):
    try:
        request.app.state.service.export_plan()
    except ApplicationError as exc:
        return _render(request, error=str(exc), status_code=409)
    return RedirectResponse("/export/plan.json", status_code=303)


@app.get("/print", response_class=HTMLResponse)
async def print_plan(request: Request):
    try:
        plan = request.app.state.service.export_plan()
    except ApplicationError as exc:
        return _render(request, error=str(exc), status_code=409)
    return templates.TemplateResponse(request=request, name="print.html", context={"plan": plan, "scenario": request.app.state.service.get_scenario()})
