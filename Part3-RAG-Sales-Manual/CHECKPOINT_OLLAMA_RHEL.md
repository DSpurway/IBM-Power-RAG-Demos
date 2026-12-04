# IBM Power Sales Manual Assistant - Checkpoint

Current state only. Older sessions are archived in [`checkpoint-history/`](checkpoint-history/) (read a file there only when you need that detail). Keep THIS file under ~120 lines: when a session ends, replace the "Latest session" section rather than appending.

## Current State (2026-12-04)

- **Live (deployed):** `http://spyre.aixncc.uk.ibm.com:8400/` (IBM network). Shared Spyre LPAR, rootless podman as `david`, containers `sa-opensearch`, `sa-rag-backend`, `sa-ui` on network `sales-assistant-net`. Backend is `127.0.0.1:8401` on the LPAR only. Do NOT touch Andrew's or Angela's services; do not edit the LPAR's `/etc/containers/policy.json`.
- **TechZone/OCP/Code Engine paths are historical** (TechZone unavailable). The Code Engine scraper (`ibm-docs-scraper-enhanced`) was verified working on 2026-11-25 and is used for periodic scans. See `checkpoint-history/techzone-historical.md`.
- **LLM:** shared Spyre Granite (`llm-1241b938ce`, model `ibm-granite/granite-4.1-8b-fp8`, OpenAI-compatible, about 8 tokens/s). `LLM_BASE_URL` is resolved from `sudo podman inspect llm-1241b938ce-llm` on each `up`. Watson is retired; intent extraction is `rag-backend/intent_extractor.py` (deterministic tokens + optional LLM).
- **Answer streaming (`/api/generate/stream`)**: DEPLOYED and live on the LPAR. Progress reasoning steps + progressive token streaming via SSE through unbuffered nginx reverse proxy (`location /api/generate/stream` with `proxy_buffering off;`).
- **Power Performance Engine & Explorer**: DEPLOYED and live on the LPAR.
  - Backend: `power_performance_service.py` (rPerf/CPW lookup, compare, sizing, explanations), endpoints `/api/performance` and `/api/performance/table`. 83 tests passing.
  - UI: `PerformancePage.jsx` (`#/performance` tab), filterable by generation/workload/search with visible credit to Stuart Cunliffe (IBM).
- **Data:** 27 Sales Manual families in OpenSearch (`rag_family_*`), plus announcement letters (hardware and software). Source corpus in `laptop-scraper/corpus/` (large; do not read or grep it).

## How to work (context discipline)

- `rag-backend/app.py` is about 4,100 lines (about 50k tokens), CRLF. NEVER read it whole: use `GetSymbolsOverview` / `FindSymbol`, or `read_file` with a line range.
- Never read or grep `laptop-scraper/corpus/`, `rag-backend/pdfs/` or the `archive-*` folders (`rag-backend/test_scrape_response.txt` and `e980_scraped_response.json` were deleted 2026-12-04; the old test scripts would recreate them: do not re-run them). `.bobignore` in the workspace root blocks `read_file` and the edit tools on them, but `grep` and shell commands are NOT filtered (verified 2026-12-04): always give `grep` a narrow `path` plus `include` (e.g. `rag-backend`, `*.py`), never the whole `Part3-RAG-Sales-Manual` folder.
- Scratch scripts in `Part3-RAG-Sales-Manual/*.py` (check_*, inspect_*, debug_*, etc.) are not part of the product; leave them out of commits.
- Save temp files and screenshots inside the workspace (e.g. `carbon-rag-ui/.shots/`, git-ignored), not `%TEMP%`.

## Deploy loop (LPAR)

- Everything is driven by `podman/deploy-lpar.sh` (`preflight|build [be|ui]|up|status|logs|down`) staged in `~/sales-assistant/` on the LPAR. Laptop helpers are in the git-ignored `.lpar/` (`lpar.py`: `run|script|put` over SSH; `deploy_sw.py`; `rebuild-all.sh`). The LPAR password is not stored: ask the user; it goes in env var `SPW`.
- Backend change: `put` changed files to `~/sales-assistant/rag-backend/`, then `deploy-lpar.sh build be && deploy-lpar.sh up` (about 1 min). UI change: `npm run build`, upload `build/` + rebuild `ui`. `deploy-lpar.sh` must be LF on the LPAR (the upload step runs `sed -i 's/\r$//'`).
- Backend `Dockerfile` must COPY any new Python module (e.g. `answer_stream.py`, `power_performance_service.py`).

## Latest session: 2026-12-04 - Answer streaming & Performance Explorer BUILT, TESTED, and DEPLOYED to Spyre LPAR

- **Answer Streaming (`/api/generate/stream`)**:
  - `rag-backend/answer_stream.py`: thread-local sink, progress steps, SSE event generator, token streaming via `post_llm`.
  - `rag-backend/app.py`: `POST /api/generate/stream` endpoint with worker thread, usage metrics, and checked final response payload.
  - `carbon-rag-ui/nginx.conf.tmpl`: unbuffered proxying for `/api/generate/stream` (`proxy_buffering off`).
  - `carbon-rag-ui/src/sseParser.js`, `customSendMessage.jsx`: SSE stream parser, Carbon reasoning steps display, progressive message chunk rendering, single-message fallback for non-LLM paths.
- **Power Performance Benchmarks Explorer**:
  - `rag-backend/power_performance_service.py`: added `get_table_data()` returning all configurations, per-core metrics, partition notes, and author credit. Added `GET /api/performance/table` and `GET /api/performance` in `app.py`.
  - `carbon-rag-ui/src/components/PerformancePage.jsx`: full interactive data table with Generation filter, Workload filter (rPerf / CPW), search filter, pagination, and visible credit banner to Stuart Cunliffe.
  - Navigation: added `Performance` tab in `HeaderNav.jsx` (`#/performance`) and cross-links in `SourcesPage.jsx`.
- **Validation**:
  - Backend: 83 tests passing (`test_power_performance_service`, `test_make_power_performance`, `test_answer_stream`).
  - Frontend: 18 tests passing, `npm run lint` clean, `npm run build` passing.
  - Live LPAR verification: tested streaming on ports 8401 and 8400 (nginx) over SSH with live token arrival timings and verified `/api/performance/table` endpoint.
- **Streaming UI fix (2026-12-04, deployed)**: `customSendMessage.jsx` sent a `complete_item` on every `answer_reset` (before each LLM call). Carbon AI Chat treats `complete_item` as the end of that item, so all later `answer_delta` chunks were hidden until the final response. Now `complete_item` is sent only when a retry follows streamed text, and the retry streams into a new item id (`answer-1`). Backend stream was fine (verified through nginx). LPAR helpers: `.lpar/deploy_ui.py` + `.lpar/ui-rebuild.sh` (UI-only deploy). Needs a browser check of the live answer streaming.



## Open items carried forward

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

## Starting a new task

> Continue the IBM Power Sales Manual Assistant. Read `Part3-RAG-Sales-Manual/CHECKPOINT_OLLAMA_RHEL.md` (it is short; do not read `checkpoint-history/` unless needed). Keep all temp files/screenshots inside the workspace. Do not read big files without line ranges (`app.py` is ~4,100 lines). LPAR password is not stored; ask me (env var `SPW`, helper `.lpar/lpar.py`).
