# Intent registry and upgrade questions - plan (opened 2026-12-10)

## Why

Tester feedback (Rob Dent, Simon Armiger, 2026-12-10):
- Rob: the hard part is when upgrades are withdrawn, not when the server is. Are physical MES upgrades (e.g. a new CEC) withdrawn? When are permanent activations withdrawn?
- Simon: the nuances are hard; a generic question ("which Ethernet adapters for the Power11 model?") got a reply based on the S1122 only.
- The question classifier is rigid regex plus a closed-enum LLM extractor; people word the same question many ways (nobody says "MES"; the manual says no "CEC" either).

## Decisions

- **Orchestrate: not now.** NLP quality is the goal, not a showcase; SaaS adds per-use cost and every question would leave the box. A Cloud Satellite Connector may exist (details unknown) but we are not waiting on it. The earlier 2026-11 decision (cloud dependency, same failure mode as Watson) stands. Revisit only as a time-boxed spike behind the same `QueryClassifier.get_query_intent()` seam, scored against the golden question set.
- **Instead: a data-driven intent registry** feeding the existing local Granite extractor (`rag-backend/intent_extractor.py`). One entry per question type: name, description, example phrasings (including the jargon-free ones), required slots, handler. Adding a question type = adding an entry. No new cost.
- **"MES" / "CEC" / "upgrade" / "add capacity" means physical processors (and memory).** On the E980 the CEC is a 5U system node drawer and each processor feature (#EFP0-#EFP4, 24 to 48 core POWER9) comes with a drawer; on the E1180 the drawer is not mentioned (#EDQ0, #EDQ9, #EDQD). Adapters are small upgrades; processors are the big, important one.
- **Clarify, then route.** When the wording is ambiguous (MES, CEC, upgrade, add capacity) ask: add processors / add memory / turn on installed capacity (activations) / adapters-I/O. Reuse the existing `*_clarification_needed` pattern (`clarification_options` + `resolved` echoed back by the UI) with a new param `upgrade_kind`. Skip the question when the wording already says which. Routes: processors/memory -> physical handler (`app.py` ~2491, add a processor-only / memory-only filter), activations -> activation path, adapters -> RAG.
- **Where the dates live.** Withdrawal text is in the Feature Descriptions of the Sales Manual (`(No longer available as of January 12, 2024)`), same for processors and activations. The list near the top of Features has names and categories only, no dates. The manual publishes dates a few months ahead, so Rob's "future" question is answered from the manual; announcement letters are not needed for it.
- **Simon's case**: no server named ("Power11") falls through to `_learning_response` (`app.py` ~2681). Needs a generation scope slot and a fan-out over the Power11 family indexes.

## Done and DEPLOYED to the LPAR (2026-12-14), NOT committed

- **Three-state withdrawal fix** (`withdrawal_status.py`, used by `PhysicalFeature` and `ActivationFeature`; UI tag "Withdrawal announced").
- **Physical upgrade questions** ("can we still physically upgrade / add cores / MES / new CEC ..."), with or without jargon:
  - `intent_extractor.py`: new query type `physical_feature_lookup` and slots `upgrade_kind` (`physical` / `activation` / `adapters` / null) and `generation` (POWER9/10/11) in the Granite prompt; `find_generation()` for "Power10" / "P11".
  - `query_classifier.py`: `physical_upgrade_kind()` regexes (MES, CEC, "physically upgrade", add/more/extra/expand + processor/core/memory/node/drawer; plain "upgrade" with a server or generation = ask). Physical wording is checked BEFORE lifecycle wording. Activation words win over physical. OS / migration / adapter "upgrade" is not hardware.
  - `server_mtm_mapper.py`: `generation_of()`, `models_for_generation()` (by model number, tested against every model in `sources.json`).
  - `app.py` clarification chain: no server -> `server_clarification_needed` filtered to the generation (label "IBM Power E1080 (9080-HEX)": Hollywood name first, MTM second); bare S924 -> existing A/G MTM question; "upgrade" alone -> new `upgrade_clarification_needed` (physical / activation / adapters; param `upgrade_kind`, UI `responseMapper.js` maps it). `resolved` echoes `upgrade_kind`.
  - Physical handler was UNREACHABLE (only Watson set the type) and had two bugs, both fixed: its OpenSearch `must_not` on "activation" dropped the real processor chunks (they say "activations are applied per core"), and keyword categorisation put licence core counters, PowerVM, 5250 enablement and DIMMs under "Processors". Now `classify_description()` (core count + GHz + "processor"; capacity + DIMM/memory; activation/CBU/billing/licence words excluded), search size 1000, `component_filter()` (processors-only / memory-only), and a headline per group ("Processors: can no longer be ordered, all 6 withdrawn (latest January 12, 2024)").
- Tests: `test_upgrade_intent.py` (golden questions, generation, classification, headline) + `responseMapper.test.js` case. 191 backend tests pass locally (`test_answer_stream`, `test_usage_metrics` need Flask: not installed on the laptop).
- Verified live: E980 (processors all withdrawn, memory 11 of 22 orderable), E1080 / E1180 (all orderable), "Power10" / "Power11" -> model list, "upgrade the E980" -> kind question, S924 -> A/G then answer, "bulk up the E1080" and "grow their Power10 estate" understood by Granite.

## Findings to follow up

- **L1122**: the index has no processor feature lines (0 found); S1122 has 6. Check the scrape / chunking for that family.
- **2020 Power9 manuals (S914, S922, S924)** show processors as available with no withdrawal text, while the 2023 -G manuals show them withdrawn. The older pages may simply not carry the withdrawal dates; do not trust "available" for those without checking the manual.
- Memory counts include old CDIMM generations still listed in the manual (E980: 22). The headline counts features, not distinct sizes.
- `app.py` physical handler still runs the old "Features - Chargeable" category search; its result is no longer used (dead code).
- Drawer note (E980 / E1180 "each processor feature comes with a 5U node drawer") not added yet.

## Next

1. Commit and sync to GitHub.
2. Ask the testers (Rob, Simon) to try: "Can we still upgrade Power10?", "Have MES upgrades for the E980 been withdrawn?", "add memory to an S924".
3. Intent registry proper: move the question types and example phrasings into data and build the Granite prompt from it (the prompt is still hand-written in `_build_messages`).
4. Fan-out retrieval across a generation's families for generic RAG questions ("which Ethernet adapters for Power11", Simon). The generation list added above only covers upgrade / activation questions.
5. Golden question set against the live Granite (the current tests mock it): measure how often the free-wording questions route correctly.
