from __future__ import annotations

import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from . import config, db, discover, enrich, outreach
from .models import Campaign, Country, LeadInput, Sender

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

app = FastAPI(title="leadgen")

PRESET_TAGS = ["Hot lead", "Has portal", "Call first", "Follow up", "Verify manually", "Bad fit"]


@contextmanager
def _db_pair():
    conn = db.connect()
    cache_conn = db.connect_cache()
    try:
        yield conn, cache_conn
    finally:
        conn.close()
        cache_conn.close()


def _campaigns_index(conn) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for path in config.campaign_files():
        try:
            c = config.load_campaign(path)
            if not db.get_campaign(conn, c.id):
                db.save_campaign(conn, c)
            else:
                c = Campaign(**db.get_campaign(conn, c.id))
            seen[c.id] = {"campaign": c, "label": f"{c.id} ({path.name})"}
        except Exception:
            continue
    for row in db.list_campaigns(conn):
        cid = row.get("id")
        if cid and cid not in seen:
            try:
                c = Campaign(**row)
                seen[cid] = {"campaign": c, "label": f"{cid} (db)"}
            except Exception:
                continue
    return list(seen.values())


