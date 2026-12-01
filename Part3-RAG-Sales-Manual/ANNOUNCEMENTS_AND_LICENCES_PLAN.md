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
- **Software: how a question finds its Product ID (David, 2026-11-30).** Users type a product name or part of it
  ("PowerHA"), rarely a version. Handle it like servers with several MTMs: match the typed text against a catalogue of
  program names and, if more than one Program Number matches, ask the user to pick from the full Program Names, for
  example "IBM PowerHA SystemMirror for AIX Standard Edition 7.2.10 (5765-H39)", "IBM PowerHA SystemMirror V7.2 Standard
  Edition Monthly Term Licensed Program (5765-H7S)", "... Subscription (5765-H43)". The pick gives the Program Number, which
  selects the per-Product-ID collection (letters) and the licence record. Several Program Numbers can share one licence.
  Catalogue source (verified 2026-11-30): the IBM Terms search (`getDocumentBySearchText`, then
  `details/getLicensePrograms/<_id>`) returns `licr_programs[]` with `ibmterms_programid` + `ibmterms_programname` for each
  licence version, so names are authoritative; take the newest version's name per Program Number. Letters supply the seed
  list of Program Numbers (417 found in the 124 letters; 305 have a name in a "Program number | Program name" table, but
  some names are poor, for example "S&S 1 year Registration / Renewal").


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

### Licence decisions 2026-11-30 (David)
- **Support products have no licence file and are out of scope** (e.g. 5639-RIS Red Hat AI Inference Server: support for
  open-source software). Same for support, registration and billing SKUs.
- **Subscription/term SKUs share the base program's licence.** The first digits encode the duration, the last three
  characters identify the program: 5771-S2S to 5775-S2S (1-5 years) -> 5765-S2S "IBM PowerSC 2.3 Subscription"
  (licence L-ZNFS-GGQ4Z5). Implemented in `build_software_catalogue.py` (`attach_duration_variants`): prefixes 5771-5777,
  base in 5765/5639 with the same 3-character suffix, exactly one match. Result: 59 duration SKUs attached to 11 base
  programs, 272 Program Numbers left without a licence. Look-alikes are deliberately not joined (5771-AC1 cloud savings
  plan vs 5733-AC1 ARCAD). Not covered yet: 5660-5667-RDW -> 5733-RDW (Rational Developer subscriptions).
- **Answer order for a licence question (for example "can I move it to another server?"):** 1. the Program's own licence
  file, if it has the clause; 2. otherwise the standard terms: Product Attachment for Programs Z126-6556 (linked from the
  CRA Z126-6548): Programs are for use within the Client's Enterprise only and may not be sublicensed, assigned or
  transferred unless a TD / the licence expressly permits it or IBM agrees in writing. So "not in the licence file" means
  "no transfer", and the answer must say which document it came from. Stored in `corpus/software/default_terms.json`.
- Verified: licence text comes from `GET .../terms/details/getLicenseDocument/?path=<htmlfile>&docid=<_id>` (works with
  the session cookie; PowerSC 2.3 Subscription is 5.8 KB, no transfer section). The Z126 documents are PDFs with an empty
  `htmlfile`; they download from `GET .../terms/api/download/<_id>` (found in the site's `common.js`).
- **Default terms stored in full (David's suggestion):** `laptop-scraper/fetch_default_terms.py` saves Z126-6556 as
  `corpus/software/default_terms/Z126-6556.pdf` and `.txt` (3 pages, 16 KB; pypdf `layout` mode, because the plain mode
  splits words such as "Program s"). Section 1.b is the transfer clause; the same document also covers warranty,
  verification, term-based licences and support, so it serves other questions. Index the .txt as its own collection
  (one chunk per numbered section) when the licence index is built. `default_terms.json` points at it.
- Z126-6556 section 1 says all Programs are governed by the International Program License Agreement (i125-3301), and the
  PowerSC licence says the IPLA applies when no other terms were agreed. FETCHED (David agreed):
  `default_terms/i125-3301.pdf` and `.txt` (version 15, 10-2021; 50 KB). Its transfer clause is Part 1, 7.h and says the
  same in substance as Z126-6556 1.b (may not sublicense, assign or transfer unless expressly permitted in a TD or agreed
  by IBM), without the "Enterprise only" sentence, so the two do not conflict. Fallback chain for any clause: Program
  licence file -> Z126-6556 -> IPLA. Part 2 (country required terms, about 3/4 of the text, from line 217) is long and
  country specific: index it with country metadata or leave it out of general retrieval.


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

## Progress 2026-11-30 (afternoon)
- Scrape complete: all 124 letters are in `laptop-scraper/corpus/announcements/`.
- `laptop-scraper/ingest_announcements.py`: one POST per (letter, family) to `/api/ingest-chunks` (replace=false); ledger
  `corpus/announcements/_ingested.json` (a letter is recorded only when all its families posted; reruns send only new
  letters; chunk ids are stable, so clearing the ledger and rerunning overwrites). Letters with no family are skipped.
- INGESTED on the LPAR: 54 hardware letters, 4920 chunks, into the family indexes. The other 70 letters
  (software/services) wait for the per-Product-ID slicer.
- `announcement_letter.py` 1.1.0: chunks carry "Applies to: S1124 (9824-42A)", because letters only say "9824 | 42A" and
  Granite otherwise did not link the letter to the S1124.
- `app.py` (DEPLOYED): the feature-code direct lookup also fetches up to 3 `doc_type=announcement` chunks naming the code.
  Verified live: "Is feature code ECT9 withdrawn on the E1180, and when?" -> yes, AD26-1150, effective 27 November 2026.
  A narrative question ("What did the November 2026 hardware withdrawal announcement say about adapters for the S1124?")
  retrieves the letter chunks through normal RAG and answers correctly.
- Known: "Which feature codes are being withdrawn from the S1124 ...?" is classified as a lifecycle `table_lookup`
  (Sales Manual marketing-withdrawal date) and never reaches the letters. Needs a classifier tweak.
- Software catalogue built: `laptop-scraper/build_software_catalogue.py` -> `corpus/software/software_programs.json`
  (86 Program Numbers with a licence file, 61 distinct licences; each has name, licence id, effective date, `also_covers`)
  and `corpus/software/no_licence.txt` (331 Program Numbers). Terms responses are cached in `corpus/software/cache/`
  (reruns are free; add Program Numbers by hand in `corpus/software/software_pids_extra.txt`). The no-licence list is
  mostly support, subscription-billing, term and registration SKUs ("Concert Subs for Power 3Y", "CMC 36-month Subs
  Billing"), as expected, but a few are real products whose subscription number simply has no entry of its own on the
  Terms site (e.g. 5639-RIS Red Hat AI Inference Server, 5771-S2S PowerSC Subscription 1Y). Decide whether those should
  fall back to the base product's licence by name.

- NOT committed to git yet.

## Progress 2026-11-30 (evening) - software letters INGESTED per Product ID
- `announcement_letter.py` 1.2.0 (`chunk_letter(letter, pid=...)`, `software_collection(pid)`, `pid_names`): a letter with no
  Sales Manual family is sliced per Product ID into collection `rag_software_<pid>` (for example `rag_software_5765_j20`).
  Rules per Product ID: table rows only if the row names the PID; prose that names PIDs only goes to those PIDs; prose that
  names no PID is shared with every PID of the letter; a section built around program tables with no row for this PID is
  dropped whole (its shared prose would wrongly suggest the program is affected); a table with no PIDs at all (feature
  numbers) goes only to a PID named in its section or lead-in. Each chunk says "Applies to: <name> (<pid>)" (name from the
  IBM Terms catalogue, else the letter's Program name cell) and has metadata `product_id`, `product_name`, `collection`.
  `product_ids()` no longer returns machine types such as 5838-S51 (Power Subscription) that sit in a Machine Type | Model table.
- `ingest_announcements.py` now posts software letters (`collection_name`, `replace=false`; ledger entry per collection).
  INGESTED on the LPAR: 52 software letters, 6,937 chunks, 361 collections. Ledger now has 106 letters (54 hardware + 52
  software). Spot-checked: `5765-J20` gets only its own rows (marketing withdrawal 15 January 2027, end of support 30 September 2028).
- 2,895 of the 6,937 chunks come from one letter, AD25-0031 (IBM i 7.6 portfolio, 65 Product IDs): its prose is shared, so it
  is stored in all 65 collections. Accepted for now (each collection is searched alone, so no duplicates inside one).
- NOT sliced, 18 letters with neither a family nor a Product ID: services (Expert Labs AD26-0742, AD26-1025, Software Support
  Services AD25-0048), Power Virtual Server / Power Subscription (5838-PS1/PS5, S51..S75: AD25-0019, 0055, 0897, 0971, 1116,
  1146, 1219, 1529, 1594), price action AD25-1142, console kits AD25-0125, AD25-1665, statements of direction / versioning
  AD25-1483, AD26-0895, and AD26-1253 (IBM i 7.5 TR9 / 7.6 TR3 availability change; names no Product ID). Decide where they go
  (a general collection, or per product name).
- NOT yet usable from the UI: nothing queries `rag_software_*` yet (step 3 below: product name -> Program Numbers -> pick).
- Known cosmetic: the scraped letters contain "�" where IBM wrote a registered mark ("VM Recovery Manager� HA"); a scrape
  encoding issue, harmless for retrieval.
- `announcement_letter.py` carries a stray BOM at the start of the file; harmless.
- NOT committed to git yet.

## Next steps (updated 2026-11-30 evening)
1. Backend: map a typed product name to Program Numbers (catalogue `software_programs.json` plus the letters' names), ask the
   user to pick when several match, then search that PID's `rag_software_*` collection. Without this the 361 collections
   cannot be reached from the UI.
2. Classifier: route "withdrawn / announced / what changed" questions that name a letter or a period to full RAG.
3. Decide on the 18 letters without a Product ID.
4. Daily scan for new letters on the LPAR timer (index fetch works there; new letters need Selenium).
5. Workstream B (licences).
6. Commit and sync to GitHub.

## Progress 2026-11-30 (late) - software Sales Manuals scraped; licence/version decisions
- `laptop-scraper/scrape_software_manuals.py` (Selenium, laptop). IBM Docs search API
  `/docs/api/v1/search/announcements?query=<pid>&type=salesManual` answers 403 to plain HTTP, so it is called with `fetch()` from inside
  a loaded docs page. A hit has `urlKey`, `fullurl`, `product.key` (S5770SS1), `date`, and a `pids` tag list. The URL slug is no help
  (`i-operating-system-75` is the 7.6 manual), so every Program Number is looked up.
- Result: 87 of 417 seed Program Numbers have a manual (49 distinct manuals, all scraped to `corpus/software/manuals/<urlKey>.json`
  + `.html.gz`; index `corpus/software/software_manuals_index.json`). 56 of the 86 licensed programs have one; 29 of the other 30 have
  NO software Sales Manual (search returns nothing: for example 5770-JV1, DG1, QU1, TC1, TS1, XW1, NAE, DFH, JS1; HMC 5765-HMD/HMU).
  The API's `pids` tags are incomplete (BRMS manual tagged 5770-BR1 only, page covers 5770-BR2), so `--link` also attaches a Program
  Number to a manual whose page names it (2 attached).
- Manuals parse with the existing `ibm_docs_tree.parse_page` unchanged; all 49 have a "Product life cycle dates" table (319 rows):
  `Program Number | VRM | Announced | Available | Marketing Withdrawn | Service Discontinued`. Median manual 9.6 KB, total 0.94 MB;
  the big ones are AIX (100 KB), XL C/C++ and XL Fortran (65-70 KB), PowerHA (65 KB). No feature codes.
- "Last Updated" in the search result is NOT reliable (Db2 Mirror manual 2024-10-22 already lists 7.6 of 2025-04-08; PowerHA table has 7.2.9
  but is stamped 2023). So manuals are scraped once and `--refresh` re-scrapes all and reports changed html hashes.
- Dates cells can carry a note ("2025-10-01 usage and known defect", BRMS 7.4/7.5): a parser must take the leading ISO date and keep the note.
  "-" or blank = no date announced.
- Freshness order of sources: announcement letters (newest, immutable) > Sales Manual life cycle table (can lag: the 5765-J20 manual of
  2022 does not know the withdrawal of 15 January 2027 in letter AD26-0420) > Terms licence status. The Terms site lists
  ALL 71 licences of 5770-SS1 (V7R2 .. 7.6) as "active", but the life cycle table says 7.4, 7.3, 7.2, 7.1 have Service Discontinued dates
  (7.4: marketing withdrawn 2026-04-30, service ended 2026-09-30). "Active" at Terms therefore does not mean current or supported.
- Decisions (user, 2026-11-30): keep only licences with status active; keep IBM i options (SS1 option 41 ...) as separate entries
  (IBM publishes a separate licence for each); persistent -> subscription-only change for IBM i is relevant to licence questions.
- Design for "what is current" (NOT built yet): per (Program Number, VRM) take the life cycle row, let a later letter override its
  dates, and join the Terms licence of that release (V7R5 / 7.6 parsed from the licence short name). Status per version:
  current (on sale) / withdrawn but supported / service ended. An IBM i LPP release cannot outlive its SS1 release, so the OS row bounds
  the LPP rows whose own table lags (5770-HAS 7.4 shows no dates while SS1 7.4 service ended 2026-09-30).
- Next: chunker for software manuals into `rag_software_<pid>` (one chunk per section, life cycle table kept whole and repeated in the
  header facts, `doc_type=software_sales_manual`), version-aware licence catalogue, then the backend product-name lookup.
- NOT committed to git: `scrape_software_manuals.py`, `corpus/software/manuals/`, `corpus/software/cache_manuals/`.

## Progress 2026-12-01 - Software Lifecycle direct table lookup (DEPLOYED, TESTED)
- **`rag-backend/software_lifecycle_service.py`** (new): deterministic lifecycle lookup from `rag_software_<pid>` collections.
  - Parses Markdown lifecycle tables (`Program Number`, `VRM`, `Announced`, `Available`, `Marketing Withdrawn`, `Service Discontinued`).
  - Matches requested version/VRM (e.g. `7.4`, `7.6`, `v7r4`, `07.04.00`) and field (`withdrawn`, `announced`, `available`, `discontinued` / `end of support`).
  - Calculates support status (`supported`, `marketing withdrawn`, `service discontinued`) with historical vs scheduled date comparison.
  - Queries announcement letter chunks (`doc_type=announcement`) for later marketing withdrawal or support discontinuance dates (e.g. 5765-J20 from AD26-0420).
  - Returns `table_data` (clean Markdown table) so the UI displays the Carbon `@carbon/react` Table card.
  - Responses take ~5 ms in backend instead of ~60 s LLM decode.
- **`rag-backend/app.py`**: wired `SoftwareLifecycleService` into `/api/generate` for software queries before the software RAG path.
- **Live verification on Spyre LPAR**:
  - `What is the life cycle of 5770-SS1?` -> 5770-SS1 table with all versions from 7.1 to 7.6 + Carbon table card.
  - `When is IBM i 7.4 withdrawn from marketing?` -> `IBM i 7.6 (5770-SS1) version 07.04.00 was withdrawn from marketing on 2026-04-30.` + Carbon table card.
  - `When does service discontinue for IBM i 7.4?` -> `Service discontinuation (end of support) for IBM i 7.6 (5770-SS1) version 07.04.00 is 2026-09-30 (marketing withdrawal was 2026-04-30).` + Carbon table card.
  - `Is IBM i 7.3 supported?` -> `Service for IBM i 7.6 (5770-SS1) version 07.03.00 discontinued on 2023-09-30 (marketing withdrawal was 2023-04-28).`
  - `When is 5765-J20 withdrawn from marketing?` -> Sales Manual versions + Announcement update (`Marketing withdrawal effective 15 January 2027 (Announcement AD26-0420, published 14 July 2026)`).
  - PowerHA clarification -> selection -> 5765-H37 filtered table rows.
  - Zero regression on hardware queries (E980 withdrawal, ECT9 on E1180).
