# IBM Power Sales Manual Assistant - Checkpoint

Current state only. Older sessions are archived in [`checkpoint-history/`](checkpoint-history/) (read a file there only when you need that detail). Keep THIS file under ~120 lines: when a session ends, replace the "Latest session" section rather than appending.

## Current State (2026-12-10)

- **Live (deployed):** `http://spyre.aixncc.uk.ibm.com:8400/` (IBM network). Shared Spyre LPAR, rootless podman as `david`, containers `sa-opensearch`, `sa-rag-backend`, `sa-ui` on network `sales-assistant-net`. Backend is `127.0.0.1:8401` on the LPAR only. Do NOT touch Andrew's or Angela's services; do not edit the LPAR's `/etc/containers/policy.json`.
- **TechZone/OCP/Code Engine paths are historical** (TechZone unavailable). The Code Engine scraper (`ibm-docs-scraper-enhanced`) was verified working on 2026-11-25 and is used for periodic scans. See `checkpoint-history/techzone-historical.md`.
- **LLM:** shared Spyre Granite (`llm-1241b938ce`, model `ibm-granite/granite-4.1-8b-fp8`, OpenAI-compatible, about 8 tokens/s). `LLM_BASE_URL` is resolved from `sudo podman inspect llm-1241b938ce-llm` on each `up`. Watson is retired; intent extraction is `rag-backend/intent_extractor.py` (deterministic tokens + optional LLM).
- **Answer streaming (`/api/generate/stream`)** and **Power Performance Engine & Explorer**: DEPLOYED and live (details in `checkpoint-history/2026-12-04.md`).
- **Data:** 27 Sales Manual families in OpenSearch (`rag_family_*`), plus announcement letters (hardware and software). Source corpus in `laptop-scraper/corpus/` (large; do not read or grep it).
- **DEPLOYED BUT NOT COMMITTED (2026-12-14):** three-state withdrawal fix and physical-upgrade questions (see Latest session). Git still shows them as local changes.

## How to work (context discipline)

- `rag-backend/app.py` is about 4,100 lines (about 50k tokens), CRLF. NEVER read it whole: use `GetSymbolsOverview` / `FindSymbol`, or `read_file` with a line range.
- Never read or grep `laptop-scraper/corpus/`, `rag-backend/pdfs/` or the `archive-*` folders (`rag-backend/test_scrape_response.txt` and `e980_scraped_response.json` were deleted 2026-12-04; the old test scripts would recreate them: do not re-run them). `.bobignore` in the workspace root blocks `read_file` and the edit tools on them, but `grep` and shell commands are NOT filtered (verified 2026-12-04): always give `grep` a narrow `path` plus `include` (e.g. `rag-backend`, `*.py`), never the whole `Part3-RAG-Sales-Manual` folder.
- Scratch scripts in `Part3-RAG-Sales-Manual/*.py` (check_*, inspect_*, debug_*, etc.) are not part of the product; leave them out of commits.
- Save temp files and screenshots inside the workspace (e.g. `carbon-rag-ui/.shots/`, git-ignored), not `%TEMP%`.
- Tool quirk (CRLF files): `search_and_replace` on multi-line text and `insert_content` can silently misbehave (extra blank line, no match). Use `apply_diff` with an exact block and check `git diff` afterwards.

## Deploy loop (LPAR)

- Everything is driven by `podman/deploy-lpar.sh` (`preflight|build [be|ui]|up|status|logs|down`) staged in `~/sales-assistant/` on the LPAR. Laptop helpers are in the git-ignored `.lpar/` (`lpar.py`: `run|script|put` over SSH; `deploy_sw.py`; `rebuild-all.sh`). The LPAR password is not stored: ask the user; it goes in env var `SPW`.
- Backend change: `put` changed files to `~/sales-assistant/rag-backend/`, then `deploy-lpar.sh build be && deploy-lpar.sh up` (about 1 min). UI change: `npm run build`, upload `build/` + rebuild `ui`. `deploy-lpar.sh` must be LF on the LPAR (the upload step runs `sed -i 's/\r$//'`).
- Backend `Dockerfile` must COPY any new Python module (e.g. `answer_stream.py`, `power_performance_service.py`, `withdrawal_status.py`).
- **SSH unblocked (2026-12-14):** earlier "Not allowed at this time" banner (2026-12-10) cleared once the user logged into the IBM firewall and the server-specific firewall. If it recurs, ask the user to re-authenticate on both firewalls; do not retry in a loop.

## Latest session: 2026-12-14 (later) - RPQ lookup (scraper + backend DEPLOYED and verified live)

- **DEPLOYED 2026-12-14 (evening):** backend uploaded with `.lpar/deploy_rpq.py` and rebuilt with `rebuild-be.sh`; health OK; `SCRAPER_URL` is set in `sa-rag-backend`. Verified live with `.lpar/ask_rpq.py`: "rpq 8A2966" gives 8A2966 (S1112 32 GB DDR5 DIMM) in 16 s; "Is there an RPQ for a DIMM on the S1112?" gives 8A2966, 8A2965, 8A2950 ... in 6 s. Ignore "NOT DONE (next step 1)" below: it is done. The one-line deploy and check is `SPW=... python .lpar/deploy_rpq.py; python .lpar/lpar.py script .lpar/rebuild-be.sh; python .lpar/ask_rpq.py`.

- **Feedback:** Tonny asked "rpq 8A2966"; RPQs (Request for Price Quotation) were never handled and the model produced "!!!!". RPQs are IBM announcement letters on IBM Docs (not the Power Announcements page), 12,827 in all, so they are NOT ingested: the answer is the top of IBM Docs' own announcement search (top results only, externally visible RPQs only; user agreed).
- **Why via the scraper:** plain HTTP to IBM Docs gets 403 (Akamai; `/docs/api` is also disallowed by `robots.txt`, so we do not use it). The scraper renders the human search page `https://www.ibm.com/docs/en/search/<term>?type=announcement`. (`/support/pages/...`, used by `announcement_service.py`, works with plain HTTP.)
- **Done:** `rag-backend/rpq_service.py` (detect RPQ word or `[89]x####` number; search term = number, or `RPQ` + option words + server; answer = up to 8 RPQs with number, link, machines, I/P-listed, lead time, revised, withdrawn flag; no LLM; link-only fallback if the scraper fails; 1 h cache), route in `app.py` (before the performance route, `query_type=rpq_lookup`), `rpq_service.py` COPY lines in both Dockerfile stages, `rag-backend/test_rpq_service.py` (22 tests pass: `python -m unittest test_rpq_service` from `rag-backend/`). Scraper endpoint `GET /rpq-search?q=` in `build_scraper_temp/enhanced_chromium_scraper.py`.
- **DEPLOYED:** Code Engine scraper (project `scraper-service`, rebuilt with `ibmcloud ce application update --name ibm-docs-scraper-enhanced --build-source . --build-strategy dockerfile --build-size medium` from `build_scraper_temp/`; needs `ibmcloud ce project select -n scraper-service` after login). Verified live: `/rpq-search?q=8A2966` and `RPQ DIMM S1112`; `rpq_service.handle_query` against it gave the right answer from the laptop.
- **NOT DONE (next step 1):** deploy the backend to the LPAR. `.lpar/deploy_rpq.py` uploads `app.py`, `rpq_service.py`, `test_rpq_service.py`, `Dockerfile` (needs `SPW`), then `python .lpar/lpar.py script .lpar/rebuild-be.sh`. Confirm `SCRAPER_URL` is set in `sa-rag-backend` (`deploy-lpar.sh` sets it), then ask "rpq 8A2966" and "Is there an RPQ for a DIMM on the S1112?" with `.lpar/ask.py` (or the UI). Expect about 15 s per uncached query. Then commit: `rpq_service.py`, `test_rpq_service.py`, `app.py`, `Dockerfile`, `build_scraper_temp/enhanced_chromium_scraper.py`.
- **Lessons:** `py_compile` does not catch an undefined name: an import edit to the scraper was lost once (NameError on `quote`, fixed and redeployed); check with `pyflakes`. `/rpq-search` has no unit test (needs flask/selenium, not installed locally); its parser was checked against the real rendered page.
- **Possible follow-ups:** UI could show RPQ cards instead of markdown; "RPQ for E1180" with no option words searches `RPQ E1180` (check quality); RPQ questions that name a server in the clarification flow are not asked to pick an MTM.

## Earlier session: 2026-12-14 - three-state withdrawal fix + physical-upgrade questions (deployed)

- **Done and live:** a seller can ask "Can we still upgrade Power10?" / "Have MES upgrades for the E980 been withdrawn?" / "bulk up the E1080". Chain: Granite (or regex) classifies it as `physical_feature_lookup` -> no server: pick a model of that generation (Hollywood name first, MTM in brackets) -> bare S924: A or G MTM -> "upgrade" alone: ask physical / activation / adapters (`upgrade_kind`) -> physical handler answers with a headline ("Processors: can no longer be ordered, all 6 withdrawn (latest January 12, 2024)"). Full detail, findings and next steps: [`INTENT_REGISTRY_PLAN.md`](INTENT_REGISTRY_PLAN.md).
- **Fixed on the way:** the physical handler was unreachable (only Watson selected it) and returned wrong "Processors" (licence counters, DIMMs, PowerVM) and dropped real processors (OpenSearch `must_not` on "activation").
- **Not fixed (see plan "Findings"):** L1122 has no processor chunks; 2020 Power9 manuals (S914/S922/S924) show no withdrawal text; generic RAG questions with no server ("Ethernet adapters for Power11") still need the family fan-out.
- **Verify / debug on the LPAR:** `python .lpar/ask_withdrawal.py "<question>" [server_model=E1080 upgrade_kind=physical ...]` asks like the UI; `.lpar/diag_phys.sh` counts processors and memory per model (copies the files into the container; deploy first with `.lpar/deploy_withdrawal.py`, which now uploads `app.py`, `intent_extractor.py`, `query_classifier.py`, `server_mtm_mapper.py`, `physical_feature_service.py`, `withdrawal_status.py`, `activation_feature_service.py`, `Dockerfile`).

## Earlier session: 2026-12-10 - tester feedback, intent registry plan, three-state withdrawal fix

- **Feedback** (Rob Dent, Simon Armiger): are physical MES upgrades (new CEC) and permanent activations withdrawn? Generic "Ethernet adapters for Power11" only got an S1122-based answer. Full analysis, decisions and next steps are in [`INTENT_REGISTRY_PLAN.md`](INTENT_REGISTRY_PLAN.md) (read that, not this file, to continue).
- **Decisions:** do NOT move the classifier to watsonx Orchestrate (cost, data leaves the box; NLP quality is the goal). Build a data-driven intent registry feeding the local Granite extractor. "MES / CEC / upgrade" means physical processors (and memory); ask a clarifying question (`upgrade_kind`), then route to the physical / activation handlers.
- **Built locally (NOT deployed, NOT committed):** `rag-backend/withdrawal_status.py` (available / announced / withdrawn against today's date), used by `physical_feature_service.py` and `activation_feature_service.py`; `ChatBlocks.jsx` shows a "Withdrawal announced" tag; Dockerfile COPY lines (both stages); `rag-backend/test_withdrawal_status.py` (12 tests). 47 tests pass (`test_withdrawal_status test_activation_llm test_intent_extractor test_answer_guard`; run from `rag-backend/`). Fixes a bug: a future "No longer available as of <date>" was shown as Discontinued.
- **DEPLOYED 2026-12-14** (backend + UI, health OK). Verified live: "What is feature code #EFP0 on the E980?" says withdrawn as of January 12, 2024; activation lookup says all 71 discontinued. Generic RAG questions ("What processor feature codes are available on the E980?") still list #EFP0-#EFP4 with no withdrawal note (plain RAG path, no withdrawal data) - to be handled by the intent registry work. Helper `.lpar/ask_withdrawal.py "<q>" ...` asks questions against the LPAR.

## Open items carried forward

- Commit and sync the withdrawal and physical-upgrade changes to GitHub (deployed, not yet committed).
- Next in `INTENT_REGISTRY_PLAN.md`: tester try-out, intent registry as data, generation fan-out for generic RAG questions (Simon), golden questions against the live Granite.
- Verify live performance queries in the browser on the LPAR (from 2026-12-02).
- Repo history still contains the dead Watson key (commits `70c9859`, `3d94b9a`); the key is deleted. Rewriting history is the user's decision. Also ask whether to delete the replacement Watson key in IBM Cloud, and whether to keep committed `laptop-scraper/corpus/*.html.gz` if the repo is public.
- `app.py` still hard-codes `ai_services_used: ['watsonx_assistant']` / `processing_method: 'nlp_intent_detection'` in some responses (UI hides the tag).
- `podman/deploy.sh`, `manage.sh` and the OCP scripts still reference the old Next.js UI (not used now).
- Legacy `start_bulk_ingestion` server list in `app.py` has the wrong S1112 MTM (`9028-21N`); fix or remove rather than use.

## Archive index (`checkpoint-history/`)

| File | Covers |
|---|---|
| `techzone-historical.md` | Sep 2026 TechZone RHEL VM, scraper 403 bug history, old index state |
| `2026-11.md` | 25-30 Nov: Spyre LPAR pivot, UI rebuild, Watson retired, LPAR deployment, RAG retrieval fixes, OS-level lookups, daily change check, announcement letters |
| `2026-12-early.md` | 1-2 Dec: software Sales Manual chunker/ingest, software lifecycle and licence lookups, usage/feedback, Power Performance Engine |
| `2026-12-04.md` | 4 Dec: answer streaming, Performance Explorer, streaming UI fix |

## Starting a new task

> Continue the IBM Power Sales Manual Assistant. Read `Part3-RAG-Sales-Manual/CHECKPOINT_OLLAMA_RHEL.md` (it is short; do not read `checkpoint-history/` unless needed). First task: deploy the RPQ lookup backend to the LPAR (see "Latest session": scraper already deployed, backend not yet) and verify "rpq 8A2966" live. Then `INTENT_REGISTRY_PLAN.md` for the current workstream. Keep all temp files/screenshots inside the workspace (never `%TEMP%`: it causes extra approvals). Do not read big files without line ranges (`app.py` is ~4,100 lines). I will give you the LPAR password for env var `SPW` (helper `.lpar/lpar.py`); SSH to the LPAR worked on 2026-12-14. The withdrawal fix and the RPQ work are not yet committed.
