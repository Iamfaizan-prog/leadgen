from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import uvicorn

from . import config, db, enrich, outreach, pipeline


def _resolve_campaign(conn, target: str):
    p = Path(target)
    if p.exists():
        return config.load_campaign(p)
    cand = config.CONFIG_DIR / f"campaign_{target}.yaml"
    if cand.exists():
        return config.load_campaign(cand)
    saved = db.get_campaign(conn, target)
    if saved:
        from .models import Campaign
        return Campaign(**saved)
    raise FileNotFoundError(f"Campaign '{target}' not found in config/ or DB")


def main(argv: list[str] | None = None) -> int:
    config.setup_logging()
    parser = argparse.ArgumentParser(prog="leadgen", description="Local B2B lead extraction & enrichment engine")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ui = sub.add_parser("ui", help="Start the local FastAPI + HTMX workbench")
    p_ui.add_argument("--host", default="127.0.0.1")
    p_ui.add_argument("--port", type=int, default=8000)

    p_disc = sub.add_parser("discover", help="Run discovery into SQLite")
    p_disc.add_argument("campaign")
    p_disc.add_argument("--provider", choices=["gmaps", "ddg", "osm", "google", "csv"], default="ddg")
    p_disc.add_argument("--csv", type=Path, default=None)
    p_disc.add_argument("--limit", type=int, default=None)

    p_crawl = sub.add_parser("crawl", help="Async single-pass crawl + base scoring")
    p_crawl.add_argument("campaign")
    p_crawl.add_argument("--retry-failed", action="store_true")

    p_enr = sub.add_parser("enrich", help="Enrich leads with Groq API (or --offline)")
    p_enr.add_argument("campaign")
    p_enr.add_argument("--limit", type=int, default=100)
    p_enr.add_argument("--max-calls", type=int, default=None)
    p_enr.add_argument("--offline", action="store_true")

    p_run = sub.add_parser("run", help="Run discover -> crawl -> enrich end-to-end")
    p_run.add_argument("campaign")
    p_run.add_argument("--provider", choices=["gmaps", "ddg", "osm", "google", "csv"], default="ddg")
    p_run.add_argument("--csv", type=Path, default=None)
    p_run.add_argument("--offline", action="store_true")

    p_ep = sub.add_parser("export-prompts", help="Generate Chatbot Bridge prompt bundle files")
    p_ep.add_argument("campaign")
    p_ep.add_argument("--limit", type=int, default=30)
    p_ep.add_argument("--batch-size", type=int, default=10)
    p_ep.add_argument("--include-no-site", action="store_true")
    p_ep.add_argument("--out-dir", type=Path, default=config.EXPORT_DIR / "prompts")

    p_imp = sub.add_parser("import-ai", help="Import JSON reply from a web chatbot")
    p_imp.add_argument("campaign")
    p_imp.add_argument("file", type=Path, help="Path to saved chatbot reply (.txt/.json), or '-' for stdin")

    p_exp = sub.add_parser("export", help="Export leads in JSON, Markdown AI dossier, or CSV")
    p_exp.add_argument("campaign")
    p_exp.add_argument("--format", choices=["csv", "json", "md"], default="json")
    p_exp.add_argument("--channel", choices=["all", "email", "phone", "form"], default="all")
    p_exp.add_argument("--stage", default="active")
    p_exp.add_argument("--min-score", type=int, default=0)
    p_exp.add_argument("--out", type=Path, default=None)

    args = parser.parse_args(argv)
    if args.cmd == "ui":
        uvicorn.run("leadgen.web:app", host=args.host, port=args.port, reload=False)
        return 0

    conn = db.connect()
    cache_conn = db.connect_cache()
    settings = config.load_settings()
    presets = config.load_presets()
    campaign = _resolve_campaign(conn, args.campaign)
    db.save_campaign(conn, campaign)

    if args.cmd == "discover":
        print(json.dumps(pipeline.run_discover(conn, campaign, settings, presets, provider=args.provider, csv_path=args.csv, limit=args.limit), indent=2))
    elif args.cmd == "crawl":
        print(json.dumps(pipeline.run_crawl(conn, cache_conn, campaign, settings, presets, retry_failed=args.retry_failed), indent=2))
    elif args.cmd == "enrich":
        print(json.dumps(pipeline.run_enrich(conn, cache_conn, campaign, settings, presets, limit=args.limit, max_calls=args.max_calls, offline=args.offline), indent=2))
    elif args.cmd == "run":
        d = pipeline.run_discover(conn, campaign, settings, presets, provider=args.provider, csv_path=args.csv)
        c = pipeline.run_crawl(conn, cache_conn, campaign, settings, presets)
        e = pipeline.run_enrich(conn, cache_conn, campaign, settings, presets, offline=args.offline)
        print(json.dumps({"discover": d, "crawl": c, "enrich": e}, indent=2))
    elif args.cmd == "export-prompts":
        bundles = enrich.build_prompt_bundles(
            conn,
            campaign,
            presets,
            limit=args.limit,
            batch_size=args.batch_size,
            require_site_text=not args.include_no_site,
        )
        args.out_dir.mkdir(parents=True, exist_ok=True)
        for b in bundles:
            out_file = args.out_dir / f"{campaign.id}_batch_{b['index']}.txt"
            out_file.write_text(b["text"], encoding="utf-8")
            print(f"Wrote {out_file} ({b['count']} leads)")
    elif args.cmd == "import-ai":
        raw = sys.stdin.read() if str(args.file) == "-" else args.file.read_text(encoding="utf-8")
        print(json.dumps(enrich.apply_manual_chatbot_import(conn, campaign, raw), indent=2))
    elif args.cmd == "export":
        rows, _ = db.query_leads(conn, campaign.id, stage=args.stage, min_score=args.min_score, limit=100_000, offset=0)
        if args.format == "json":
            content = outreach.export_leads_json(rows, campaign)
            ext = "json"
        elif args.format == "md":
            content = outreach.export_leads_markdown(rows, campaign)
            ext = "md"
        else:
            content = outreach.export_leads_csv(rows, channel=args.channel)
            ext = "csv"
        out_path = args.out or (config.EXPORT_DIR / f"{campaign.id}_{args.channel}.{ext}")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(content, encoding="utf-8")
        if args.stage == "approved":
            db.mark_exported(conn, [r["id"] for r in rows])
        print(f"Exported {len(rows)} leads to {out_path}")

    return 0
