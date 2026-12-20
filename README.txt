================================================================================
LEADGEN (v0.2.0) — OPERATOR & SETUP GUIDE
================================================================================

Local, single-user B2B lead extraction, deterministic scoring, Groq / manual
chatbot enrichment, and export workbench. Never sends email automatically.

--------------------------------------------------------------------------------
1. QUICKSTART (5 MINUTES)
--------------------------------------------------------------------------------
1) Activate your virtualenv (adjust path if your .venv is one folder up):
   source ../.venv/bin/activate       # or: source .venv/bin/activate

2) Install dependencies (first time only):
   pip install -e ".[dev]"
   cp -n .env.example .env
   # Optional (needed only if Google Chrome/Chromium is missing on your machine):
   playwright install chromium

3) Set a real contact email in config/settings.yaml:
   user_agent: "leadgen-local/0.2 (you@yourdomain.com)"
   NOTE: Crawling is refused while SET-YOUR-CONTACT-EMAIL remains.

4) Optional AI API key in .env:
   GROQ_API_KEY=gsk_...
   NOTE: No API key is required. Without a key (or when Groq rate-limits),
   every lead is still crawled, scored deterministically, and ready for the
   Chatbot Bridge (copy-out / paste-back).

5) Check health & run tests:
   python -m leadgen doctor
   python -m pytest -q

6) Start the Web UI:
   python -m leadgen ui
   Open http://127.0.0.1:8000

--------------------------------------------------------------------------------
2. HOW THE PIPELINE WORKS
--------------------------------------------------------------------------------
Stage 1 — Discover (Top of Funnel)
  Sources:
    - gmaps  : Free live Google Maps scraper via Playwright (best local volume)
    - ddg    : Free multi-engine web search via ddgs (returns live websites)
    - csv    : Upload any scraped CSV (Google Maps, Apollo, directories)
    - osm    : Free OpenStreetMap / Overpass (thin/stale in US, better in EU/UK)
    - google : Optional paid Google Places API v1 (disabled by default)
  Built-in dedupe matches domain, normalized E.164 phone, and exact name.
  Big national chains/directories (Yelp, H&R Block, Baker Tilly, etc.) are
  filtered automatically.

Stage 2 — Crawl + Deterministic Base Score
  Async single-pass crawler (25 concurrent sites, polite per-host delay)
  fetches homepage + contact/about/services pages and extracts:
    - Contacts: emails (own-domain prioritized), phones, contact forms, socials
    - Signals: CMS (WordPress, Webflow, Wix, Shopify, Next.js), tools (HubSpot,
      Calendly, Intercom, Stripe, etc.), client portal, careers/hiring, PDFs,
      mobile viewport, SSL, load time
    - Clean PII-scrubbed site copy (~2,200 chars)
  Contact Gate: Lead must have email OR phone OR form to stay active.
  Base Score (0–100): Calculated immediately with ZERO AI calls from
  Reachability (35%), Site Signals (25%), Target Keyword Hits (25%), and
  Data Completeness (15%).

Stage 3 — Enrich (Groq API OR Offline Chatbot Bridge)
  - Online: Calls Groq first (with optional fallback to OpenRouter, DeepSeek,
    Gemini, or local Ollama).
  - Offline / API-off: Use the "Chatbot Bridge" tab to copy batch prompt
    bundles (10–15 leads each) into ChatGPT, Claude, Gemini, or DeepSeek web
    chat, then paste the JSON reply back in.
  Total Score (0–100) = 60% Base Score + 40% AI Fit.
  NOTE: An AI failure NEVER deletes your base score or drafts.

Stage 4 — Review, Flag, Export, & Track
  - Flag winners, add tags/personal notes, verify any numeric/result claims
    (unverified claim sentences are stripped on approval), and approve drafts.
  - Export ALL filtered/selected leads as:
      * All Leads JSON (full raw data + copy + signals for any external AI)
      * AI Dossier (.md) (clean Markdown ready to paste/upload to an LLM)
      * Master Spreadsheet (.csv) (all columns)
      * Channel CSVs (Cold Email, Cold Call, Contact Form)
      * Printable A4 PDF/Call Sheet (/print)

--------------------------------------------------------------------------------
3. HOW TO CHANGE LOCATION, NICHE, CAMPAIGN, OR TARGETING
--------------------------------------------------------------------------------
Option A — In the Web UI (Easiest)
  - Click the "+" button next to the campaign dropdown in the top header to
    create a brand-new campaign (ID, Niche, Country, Region, Offer).
  - Open the "Settings" tab to edit:
      * Region & Radius (km)
      * Niche & Offer Pitch
      * Target Signals (comma-separated keywords matched against crawled copy)
      * Custom Search Query:
          For Google Maps (gmaps), separate multiple neighborhood/suburb
          queries with a semicolon (;) to pull 100+ fresh leads:
          Example: "accounting firm West Loop Chicago; bookkeeper Lincoln Park Chicago; CPA Oak Brook IL"
      * Exclude Domains / Exclude Name Keywords
      * Max Businesses / Max AI Calls
      * Sender Name, Business, Email, Postal Address (required before approval)
  - After changing Target Signals, click "Re-score Stored Leads" on Settings
    to re-evaluate all already-crawled site copy instantly (zero network).

Option B — By YAML File (config/campaign_<id>.yaml)
  Copy config/campaign_example.yaml to config/campaign_my_target.yaml:
    id: austin_hvac_01
    niche: home_services
    region: "Austin, Texas, United States"
    radius_km: 20
    country: US
    offer: "Automated dispatch scheduling and quote follow-up"
    target_signals: ["dispatch", "emergency", "financing", "estimate", "hiring"]
    google_query: "HVAC contractor Austin TX; air conditioning repair Round Rock TX"
    exclude_domains: ["yelp.com", "angi.com"]
    exclude_name_keywords: ["franchise"]
    max_businesses: 150
    max_ai_calls: 100
    sender:
      name: "Your Name"
      business: "Your Business"
      email: "you@yourdomain.com"
      postal_address: "123 Congress Ave, Austin, TX 78701"

  Starter niche presets live in config/presets.yaml (accounting, legal, dental,
  aesthetic_clinic, home_services, real_estate). You can also type any custom
  niche name directly in a campaign.

--------------------------------------------------------------------------------
4. CLI COMMAND REFERENCE
--------------------------------------------------------------------------------
  python -m leadgen doctor
  python -m leadgen ui --port 8000
  python -m leadgen discover <campaign_id> --provider gmaps
  python -m leadgen discover <campaign_id> --provider ddg
  python -m leadgen discover <campaign_id> --provider csv --csv path/to/file.csv
  python -m leadgen crawl <campaign_id> [--retry-failed]
  python -m leadgen enrich <campaign_id> [--offline] [--limit 100]
  python -m leadgen run <campaign_id> --provider gmaps [--offline]
  python -m leadgen export-prompts <campaign_id> --limit 30 --batch-size 10
  python -m leadgen import-ai <campaign_id> reply.txt
  python -m leadgen export <campaign_id> --format json --stage active
  python -m leadgen export <campaign_id> --format md --stage active
  python -m leadgen export <campaign_id> --format csv --channel email

--------------------------------------------------------------------------------
5. TROUBLESHOOTING
--------------------------------------------------------------------------------
- ModuleNotFoundError (pydantic / leadgen):
  You ran system python3 instead of the virtualenv. Activate .venv / ../.venv
  or run: ../.venv/bin/python -m leadgen ui

- gmaps says Playwright browser binary missing:
  gmaps tries Playwright Chromium -> ~/.cache/ms-playwright -> system Chrome
  (/usr/bin/google-chrome, /usr/bin/chromium). If none exist, run:
  playwright install chromium

- Google Maps shows cookie consent or gets fewer results:
  Split your region using semicolons in "Custom Search Query" (e.g., 3-5
  neighborhoods/suburbs). To watch the browser visually, set
  crawl.gmaps_headless: false in config/settings.yaml.

- Reset HTTP or AI cache without losing leads:
  Settings tab -> Clear HTTP / Clear AI.

- Full database reset (destroys all leads):
  rm -f data/leads.db data/leads.db-wal data/leads.db-shm
