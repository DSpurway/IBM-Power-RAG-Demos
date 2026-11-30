# Plan: Announcement Letters and Software Licences as new knowledge sources

Status: DECISIONS AGREED 2026-11-30 (see next section). Workstream A pilot code is in `laptop-scraper/`
(`scrape_announcements.py`, `announcement_letter.py`); nothing is ingested into the Spyre LPAR yet.
Findings below were verified on 2026-11-30 (laptop probes plus read-only checks on the Spyre LPAR).

## Decisions agreed (David, 2026-11-30)

- Letters are immutable once released. Bulk-load every letter on the index (it goes back to 2024, about 200),
  then only ever add NEW letters. No re-check of existing letters, no delete-and-reload by `announcement_id`.
- Letters go into the MTM (family) collections, not a general one.
- Software is treated like servers: ONE COLLECTION PER PRODUCT ID (David, 2026-11-30). A general collection is
  rejected because answers about one product could be found from another's text. A letter that names several
  Product IDs is sliced per Product ID (rows of "Program number" tables, plus its shared prose), exactly as
  hardware letters are sliced per family. `rag_power_announcements` is dropped from the design.
- Software Sales Manuals probably exist on the same site, with a different structure (not every hardware section
  applies). To investigate later; they would fill the same per-Product-ID collections.
- Added the two missing Sales Manuals: L1122 (9856-22H, family 9856-01) and L1124 (9856-42H, family 9856-02);
  scraped to the corpus, `sources.json` regenerated (29 sources). NOT yet ingested into the LPAR.
- 7965-S42 is a rack, not a server: ignore rows for it.
- Intended use beyond features: "When was {change} announced?" (for example withdrawals from marketing). Letters
  carry the AD id, published date and URL on every chunk for this.
- Daily scan for new letters is enough (same cadence as the Sales Manual refresh).
- Most changes flow into the Sales Manuals (feature codes, dates). The value of letters is the wider
  information around them, so keep prose and tables, not just dates.
- Licences: needs a list of Product IDs. Letters are a good PID source; others can be added by hand. Product IDs
  change over time and differ by edition (Standard vs Enterprise); users will not distinguish. Look up all
  matching IDs and reference each, noting when the answers agree.
- Interaction found while planning: the daily Sales Manual refresh calls `_index_chunks(replace=True)`, which
  deletes the whole family index. `_index_chunks` therefore has to carry `doc_type=announcement` chunks across a
  replace, otherwise every manual refresh would wipe the letters.
- Letter chunks use `section_type=content_section` (not a new type) plus `doc_type=announcement`, because
  retrieval's narrative pool filters on `content_section`; a new type would only compete in the feature-code
  dominated pool. Verify during retrieval testing.

Two independent workstreams. A (announcement letters) builds on what we have and goes first.
B (licences) is a new, small, structured source and can follow as its own task.

## What we verified

| Check | Result |
|---|---|
| Announcements index page (`/support/pages/ibm-power-announcements`) | The twisties are only show/hide wrappers. All years, quarters, months and links are in the served HTML, so no clicking is needed. Structure: `div.ibm-show-hide` (year) > `div.ibm-show-hide` (quarter) > `h2` month + `ul` > `a`. `AnnouncementScannerService.fetch_announcements_index()` already parses this (200 letters found earlier). |
| Letter URLs | `https://www.ibm.com/docs/en/announcements/AD26-1150` redirects (302) to the slug URL with `?region=US`. |
| Letter bodies | JS-rendered (a plain fetch returns only the title). The Sales Manual Selenium wait (`div.ibmdocs-content-container article.topic`) works, and `ibm_docs_tree.parse_page` gives a section tree plus `published`. |
| MTMs in letters | NOT in `9043-MRU` form. Letters use table columns `Machine Type` and `Model` (`9043` / `MRU`). AD26-1150 has zero matches for `MTM_REGEX`; `parse_page` returns no family and no mtms. The current regex-based `chunk_announcement` would tag it with no MTMs. |
| Spyre LPAR | `rag_power_announcements` index does NOT exist yet (the announcement endpoints never ran there). The backend container can reach `ibm.com` directly (terms page 200, announcements index 200). |
| Licence site | A Carbon app over JSON endpoints, reachable with plain `requests` once a session cookie is set by `GET /support/customer/csol/terms/`. Without the cookie the API answers `missing session`. |

## A. Announcement letters

### Goal
Answer questions such as "Is feature ECT9 withdrawn on the E1180, and when?", "What changed for the S1124
recently?" and "What is announced for IBM i 7.6 TR3?", with the letter cited.

### Design
1. **Scan** (exists): index page gives AD id, title, year/quarter/month and category per letter.
2. **Scrape**: letter bodies with Selenium on the laptop (same pattern as `laptop-scraper/scrape_all.py`), saved to
   `laptop-scraper/corpus/announcements/<AD id>.json` plus gzipped HTML. Daily deltas use the existing Code Engine
   scraper, like the Sales Manual refresh.
3. **Parse (new, table-aware)**: a letter parser built on `ibm_docs_tree` that
   - joins `Machine Type` + `Model` columns into `9043-MRU`, and reads `Feature code` / `Feature number`;
   - keeps the sentence above a table (for example "Effective 27 November 2026, IBM will withdraw ...") as the
     row's date context, because withdrawal letters have several effective dates;
   - falls back to prose MTMs, and to model names (E1180) via the existing `server_mtm_mapper`.
4. **Route into collections** (your idea, refined): one letter often names many MTMs. Slice the letter by family:
   each family collection (`rag_family_*`, via `MTM_FAMILY_MAP`) receives only the rows and text for its own MTMs,
   plus the letter header (title, AD id, published date, category, URL). Letters with no MTM (IBM i, AIX,
   software, services) go to `rag_power_announcements`.
5. **Chunk metadata**: `doc_type=announcement`, `section_type=announcement` (so the existing narrative/feature
   filters and table lookups keep behaving as today), `announcement_id`, `published`, `category`, `mtms`, `url`.
   Re-ingest deletes by `announcement_id` first (letters get revised), instead of relying on index-wide `replace`.
6. **Answering**: the family index is already what an MTM question searches, so letters become retrievable
   with no UI change. Add to the prompt: cite the AD id and date, and say when a letter is newer than the Sales
   Manual. Phase 2: a deterministic "withdrawal lookup" (feature code x MTM -> effective date) in the style of
   `table_lookup_service`, no LLM.
7. **Refresh**: extend the daily LPAR timer (`manual_refresh.py`): scan the index (reachable from the LPAR),
   ingest only AD ids not yet present.

### Replace / rework
The current `chunk_announcement` and `/api/announcements/ingest` are regex-based, use one flat collection and call
the Code Engine scraper. Keep `/api/announcements/scan` and the index parser; replace the rest.

### Steps
1. Pilot parser on three letters: AD26-1150 (withdrawal table), AD26-1209 (enhancement with MT/Model table),
   and one no-MTM letter (IBM i 7.6 TR3, AD26-0879). Check extracted MTMs and rows by eye.
2. Scrape the last ~24 months of hardware-related letters to the laptop corpus (category from the title).
3. Ingest to the Spyre backend via `/api/ingest-chunks`; check family counts and `rag_power_announcements`.
4. Ask the pilot questions through the UI; tune retrieval and prompt.
5. Add the delta check to the daily refresh timer.

### Risks
- Letter layouts vary (tables, prose, "Power10" only). Unmatched letters go to the general collection and are
  logged, not dropped.
- Withdrawal date association is the hardest part; verify against several letters before trusting it.
- Letters can contradict the Sales Manual until the manual refreshes; the date in the answer matters.

## B. Software licences (transfer between machines)

### Goal
Answer "Can this software be moved between servers in an enterprise?" from the licence, with the clause quoted.

### Verified API flow (laptop, `requests` + session cookie)
- `POST /support/customer/csol/terms/getDocumentBySearchText` with
  `{"countryList":["uk","zzeu","zzemea"],"languageList":["en"],"doctypeList":[],"entrytext":"<Product ID>"}`
  returns every licence document for that Product ID: `id` (L-xxxx), `doctype`, `status`, `web_effective_date`,
  `date_version`, `htmlfile`. The list includes old versions (for example a 2017 GA licence), so pick
  `status=active`, `language=en`, newest `web_effective_date`.
- `GET .../terms/details/getLicensePrograms/<_id>` lists the Product IDs one licence covers (L-TNWH-QRBXGM covers
  5765-H39, 5765-H43 and 5765-H7S), so one licence can serve several PIDs.
- Licence text: `.../terms/details/getLicenseDocument/?path=<htmlfile>&docid=<_id>`. NOT yet verified with a
  session cookie; the rendered page does contain "1.0 Transfer of Program Rights and Obligations".
- `announcementbylegalid/<L-id>` returned an empty list for the sample, so do not rely on it to link to letters.

### Design
1. Small structured record per Product ID: `pid`, `program_name`, `licence_id`, `version`, `effective_date`,
   `transfer_clause` (verbatim), `transfer_class`, `source_url`.
2. `transfer_class` by deterministic rules on the clause text: "may move the Program ... to another machine
   within Licensee's Enterprise" -> `movable_within_enterprise`; "may not transfer / move" -> `not_movable`;
   anything else -> `needs_review` (never guessed). If a licence has no replacement clause, the General Terms
   (Part 1, section 7) apply; fetch and store those once, separately.
3. Store in its own index `rag_software_licences` (not tied to an MTM), with the full licence text chunked for
   later clause questions (sub-capacity, support, and so on).
4. Query path: a new intent in `query_classifier` (move / transfer / another server, LPAR, machine + a PID or
   product name) -> direct lookup -> answer with quote, licence id, effective date and link, no LLM needed.
   Ambiguous product name -> ask which Product ID.
5. Where PIDs come from: scan the Sales Manual corpus and the announcement letters for `57xx-xxx` /
   `56xx-xxx` IDs to build the seed list; resolve names through the same search endpoint.
6. Runs on the backend (LPAR can reach the host) and refreshes on the daily timer. No Code Engine needed.

### Steps
1. Laptop probe: full flow for 3 PIDs (the PowerHA one above, an AIX one, an IBM i one); confirm text access and
   the clause patterns.
2. Build the PID seed list from the corpus; see how many PIDs and distinct licences that is.
3. Loader + classifier + index; unit tests on saved clause samples.
4. Intent + lookup + UI check on the LPAR.

### Risks
- Session/bot protection (Akamai cookies) worked from the laptop; confirm from the LPAR.
- Automated access to the IBM Terms site: keep it low-rate and cache results.
- The answer reflects IBM's standard licence only. Negotiated contracts or Passport Advantage terms can differ,
  so say so in the answer.

## Suggested order
1. A, steps 1-4 (pilot, then ingest). 2. B, steps 1-2 (cheap probe to size it). 3. B build. 4. Daily refresh for both.
Keep each as its own task and checkpoint, per the content-file-size rule.

## Decisions needed
1. Letters into family collections plus a general announcements collection (recommended above), or one separate
   announcements collection only?
2. How far back should the first letter ingest go (24 months proposed), and hardware only first?
3. For licences, is a fixed seed list of Product IDs enough, or must any Product ID typed by a user work live?

## Status after the pilot (2026-11-30)

Built (laptop, nothing ingested into Spyre yet):
- `laptop-scraper/scrape_announcements.py`: reads the index (124 letters today, back to 2024), scrapes only letters
  not already in `corpus/announcements/` (`--list`, `--ids`, `--new`). No `--force`: letters never change.
- `laptop-scraper/announcement_letter.py`: table-aware MTM extraction (Machine Type + Model columns, "Machine Type
  Model", and Model-only tables using the machine type in the line above), per-family slicing that keeps each
  table's "Effective <date>" lead-in, ISO dates added next to written dates, Product ID extraction.
- `rag-backend/app.py` `_index_chunks`: on `replace=True` (the daily Sales Manual refresh) it now carries
  `metadata.doc_type=announcement` chunks into the new index, and abandons the replace if that fails.
  NOT yet deployed to the LPAR, NOT yet tested against OpenSearch.

Pilot results (6 letters scraped: AD26-1150, 1209, 0879, 0446, 0913, 0918): all chunks <= 1500 chars; AD26-1150
(withdrawal) fans out to 8 families and all 32 mapped rows land in exactly one family with the right effective date;
software letters have no MTM (4 to 10 Product IDs each, none mistaken for MTMs).

Open points:
- RESOLVED: 9856-22H/42H are now sources; 7965-S42 (rack) is ignored.
- RESOLVED: no-MTM letters go to per-Product-ID collections (see decisions). `announcement_letter.py` still emits
  these as one whole-letter slice (family=None); it needs a per-Product-ID slicer before software letters are ingested.
- Open: collection naming and how to find the right Product ID(s) for a user's question (editions, renamed IDs).
- Index lists 124 letters, not ~200 as an earlier note said.

## Next steps (in order)
0. DONE 2026-11-30: two new Sales Manuals ingested; `_index_chunks` carry-over deployed and tested on the LPAR;
   Power11 feature-code chunking bug fixed (see CHECKPOINT_OLLAMA_RHEL.md, 2026-11-30).
1. IN PROGRESS: `py -3.10 scrape_announcements.py --new` (118 letters, about 15 s each, run in the background).
2. Run `announcement_letter.py --all`; review unmapped MTMs and any letter that finds no family unexpectedly.
3. Add a per-Product-ID slicer to `announcement_letter.py` (software letters), then write
   `ingest_announcements.py`: one POST per (letter, family or Product ID) to `/api/ingest-chunks` with `replace`
   false, and a local ledger of what has been posted, so reruns only send new letters.
4. Deploy the `_index_chunks` change to the LPAR; test the carry-over on a scratch collection, then ingest.
5. Ask pilot questions in the UI; check letters surface (chunks use `section_type=content_section`) and tune.
6. Daily scan on the LPAR timer: index fetch works from the LPAR; new letters need Selenium (laptop or Code Engine).
7. Workstream B (licences): seed Product IDs from `announcement_letter.product_ids()` across the corpus.
