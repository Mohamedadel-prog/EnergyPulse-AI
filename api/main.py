"""Serve the EnergyPulse workspace and model API."""

import io
import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from fastapi import Cookie, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import service as S

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(exist_ok=True)
WORKSPACE_DB = DATA_DIR / "workspaces.sqlite3"
DEMO_ONLY = os.environ.get("ENERGYPULSE_DEMO_ONLY") == "1"
SECURE_COOKIE = DEMO_ONLY or os.environ.get("ENERGYPULSE_SECURE_COOKIE") == "1"
COOKIE_NAME = "ep_workspace"
WORKSPACE_TTL = 7 * 24 * 60 * 60
MAX_UPLOAD_MB = 20

app = FastAPI(title="EnergyPulse AI", version="1.0")
model = S.Model()
lock = threading.Lock()
WorkspaceCookie = Cookie(default=None, alias=COOKIE_NAME)

with closing(sqlite3.connect(WORKSPACE_DB)) as db, db:
    db.execute("""
        CREATE TABLE IF NOT EXISTS workspaces (
            id TEXT PRIMARY KEY, dataset TEXT NOT NULL, meter_name TEXT NOT NULL,
            readings TEXT, decisions TEXT NOT NULL, expires INTEGER NOT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS workspace_expiry ON workspaces (expires)")


def workspace(db, workspace_id):
    if not workspace_id:
        return None
    db.row_factory = sqlite3.Row
    return db.execute(
        "SELECT * FROM workspaces WHERE id = ? AND expires > ?",
        (workspace_id, int(time.time())),
    ).fetchone()


def set_meter(response, workspace_id, dataset, meter_name, readings=None):
    now = int(time.time())
    with lock, closing(sqlite3.connect(WORKSPACE_DB)) as db, db:
        existing = workspace(db, workspace_id)
        workspace_id = existing["id"] if existing else uuid.uuid4().hex
        db.execute("DELETE FROM workspaces WHERE expires <= ?", (now,))
        db.execute(
            "INSERT OR REPLACE INTO workspaces VALUES (?, ?, ?, ?, '{}', ?)",
            (workspace_id, dataset, meter_name, readings, now + WORKSPACE_TTL),
        )
    response.set_cookie(
        COOKIE_NAME, workspace_id, max_age=WORKSPACE_TTL, httponly=True,
        secure=SECURE_COOKIE, samesite="lax",
    )


def check_sensitivity(sensitivity):
    """Reject anomaly sensitivities other than the three levels the UI offers."""
    if sensitivity not in (2.5, 3.0, 4.0):
        raise HTTPException(422, "sensitivity must be 2.5, 3 or 4")


@lru_cache(maxsize=8)
def analyze_meter(dataset, meter_name, readings, sensitivity):
    if dataset == "demo":
        meter_id = S.DEMO_METER
        y = model.meters[meter_id].loc[:S.DEMO_NOW - S.pd.Timedelta(hours=1)]
    else:
        meter_id = "UPLOAD"
        y = S.pd.read_json(io.StringIO(readings), typ="series", orient="split").astype(float)
        y.index = S.pd.to_datetime(y.index)
    return S.analyze(
        model, y, meter_id=meter_id, meter_name=meter_name,
        dataset=dataset, multiplier=sensitivity,
    )


def analysis_for(record, sensitivity):
    return analyze_meter(record["dataset"], record["meter_name"], record["readings"], sensitivity)


@app.middleware("http")
async def api_cache_control(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/health")
def health():
    return {
        "status": "ok", "model": "XGBoost", "trees": model.meta["trees"],
        "features": model.features,
    }


@app.get("/api/dashboard")
def dashboard(sensitivity: float = 3.0, workspace_id: str | None = WorkspaceCookie):
    """Get the current workspace, including the empty state for a new visitor."""
    check_sensitivity(sensitivity)
    with lock, closing(sqlite3.connect(WORKSPACE_DB)) as db:
        record = workspace(db, workspace_id)
        if not record:
            return {"dataset": None, "demoOnly": DEMO_ONLY}
        result = analysis_for(record, sensitivity)
        decisions = json.loads(record["decisions"])
        return {
            **result,
            "demoOnly": DEMO_ONLY,
            "alerts": [{**alert, **decisions.get(alert["id"], {})} for alert in result["alerts"]],
        }


@app.post("/api/demo")
@app.post("/api/reset", include_in_schema=False)
def start_demo(response: Response, workspace_id: str | None = WorkspaceCookie):
    """Open the historical meter and start a fresh review queue."""
    set_meter(response, workspace_id, "demo", "Main meter")
    return {"meter": S.DEMO_METER}


@app.post("/api/upload")
def upload(
    response: Response, file: UploadFile = File(...), meter_name: str = Form("My meter"),
    workspace_id: str | None = WorkspaceCookie,
):
    """Validate a CSV and open it in this browser's workspace."""
    if DEMO_ONLY:
        raise HTTPException(403, "Uploads are available in the local workspace.")
    raw = file.file.read(MAX_UPLOAD_MB * 1024 * 1024 + 1)
    if len(raw) > MAX_UPLOAD_MB * 1024 * 1024:
        return JSONResponse({"errors": [f"Split files larger than {MAX_UPLOAD_MB} MB into shorter periods."]}, 422)
    name = meter_name.strip()[:40] or "My meter"
    y, errors, warnings, summary = S.read_upload(raw, file.filename or "file")
    if errors:
        return JSONResponse({"errors": errors, "warnings": warnings}, 422)
    dataset = "u" + uuid.uuid4().hex
    readings = y.to_json(orient="split", date_format="iso", double_precision=15)
    with lock:
        analyze_meter(dataset, name, readings, 3.0)
    set_meter(response, workspace_id, dataset, name, readings)
    return {"summary": summary, "warnings": warnings, "meter": name}


class Decision(BaseModel):
    status: str = Field(pattern="^(expected|investigate)$")
    note: str = Field("", max_length=280)


def change_decision(workspace_id, alert_id, sensitivity, decision=None):
    check_sensitivity(sensitivity)
    with lock, closing(sqlite3.connect(WORKSPACE_DB)) as db, db:
        record = workspace(db, workspace_id)
        if not record or not any(a["id"] == alert_id for a in analysis_for(record, sensitivity)["alerts"]):
            raise HTTPException(404, "This alert is unavailable in the current workspace.")
        decisions = json.loads(record["decisions"])
        if decision:
            decisions[alert_id] = decision
        else:
            decisions.pop(alert_id, None)
        db.execute("UPDATE workspaces SET decisions = ? WHERE id = ?", (json.dumps(decisions), record["id"]))


@app.post("/api/alerts/{alert_id}/decision")
def decide(alert_id: str, body: Decision, sensitivity: float = 3.0, workspace_id: str | None = WorkspaceCookie):
    if body.status == "investigate" and len(body.note.strip()) < 3:
        raise HTTPException(422, "Add a note so the person who follows up knows what to check.")
    decision = {"status": body.status, "note": body.note.strip()}
    change_decision(workspace_id, alert_id, sensitivity, decision)
    return {"id": alert_id, **decision}


@app.delete("/api/alerts/{alert_id}/decision")
def undo(alert_id: str, sensitivity: float = 3.0, workspace_id: str | None = WorkspaceCookie):
    change_decision(workspace_id, alert_id, sensitivity)
    return {"id": alert_id, "status": "needs_review"}


@app.delete("/api/decisions")
def clear_decisions(workspace_id: str | None = WorkspaceCookie):
    with lock, closing(sqlite3.connect(WORKSPACE_DB)) as db, db:
        record = workspace(db, workspace_id)
        if record:
            db.execute("UPDATE workspaces SET decisions = '{}' WHERE id = ?", (record["id"],))
    return {"cleared": True}


@app.get("/")
def home():
    return RedirectResponse("/index.html")


app.mount("/", StaticFiles(directory=ROOT / "ui", html=True), name="ui")
