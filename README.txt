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

