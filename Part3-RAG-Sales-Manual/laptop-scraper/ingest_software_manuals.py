"""
Ingest software Sales Manuals into the RAG backend.

For each of the 49 scraped manuals, one POST per PID into collection rag_software_<pid>.
A local ledger (corpus/software/_ingested_manuals.json) records what was posted so reruns are free.
Manuals are mutable (they can be refreshed), so --force re-ingests even if the ledger says done.

  python ingest_software_manuals.py --backend-url http://spyre.aixncc.uk.ibm.com:8400 --dry-run
  python ingest_software_manuals.py --backend-url http://spyre.aixncc.uk.ibm.com:8400
  python ingest_software_manuals.py --backend-url http://spyre.aixncc.uk.ibm.com:8400 --force
  python ingest_software_manuals.py --backend-url http://spyre.aixncc.uk.ibm.com:8400 --pids 5770-SS1 5765-H39
"""
import argparse
import json
import pathlib

import requests

import re
import sys

# Import ADMIN_PIDS from the scraper so the two are always in sync
try:
    from scrape_software_manuals import ADMIN_PIDS
except ImportError:
    # Standalone fallback if not run from the laptop-scraper directory
    ADMIN_PIDS = frozenset({"5733-ITL", "5733-NKY"})

from chunk_software_manual import chunk_software_manual, software_collection

_PID_RE = re.compile(r"^\d{4}-[A-Z0-9]{2,4}$", re.IGNORECASE)


def _valid_pid(pid: str) -> bool:
    """A real IBM Program Number looks like 5765-SC2 or 5770-SS1; not an administrative meta-PID."""
    return bool(_PID_RE.match(pid)) and pid.upper() not in ADMIN_PIDS

HERE = pathlib.Path(__file__).resolve().parent
MANUALS_DIR = HERE / "corpus" / "software" / "manuals"
INDEX_FILE = HERE / "corpus" / "software" / "software_manuals_index.json"
LEDGER_FILE = HERE / "corpus" / "software" / "_ingested_manuals.json"


def _ledger() -> dict:
    return json.loads(LEDGER_FILE.read_text(encoding="utf-8")) if LEDGER_FILE.exists() else {}


def _save_ledger(ledger: dict):
    LEDGER_FILE.write_text(json.dumps(ledger, indent=1, sort_keys=True), encoding="utf-8")


def _all_manual_files() -> dict:
    """Returns {urlKey: path} for every .json manual in the manuals dir."""
    return {p.stem: p for p in MANUALS_DIR.glob("*.json")}


def _load_page(path: pathlib.Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _pids_for_manual(page: dict, index: dict) -> list:
    """Return the PIDs to ingest for this manual page.
    Use page["pids"] (set by the scraper from the IBM Docs search API).
    Fall back to any index entries that point at this urlKey."""
    pids = list(page.get("pids") or [])
    if not pids:
        url_key = page.get("id", "")
        for pid, entry in index.items():
            if entry and entry.get("urlKey") == url_key:
                if pid not in pids:
                    pids.append(pid)
    return pids


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend-url", default="http://localhost:8081")
    ap.add_argument("--pids", nargs="*", help="only ingest manuals containing these PIDs")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="re-ingest even if already in ledger")
    args = ap.parse_args()

    index = json.loads(INDEX_FILE.read_text(encoding="utf-8")) if INDEX_FILE.exists() else {}
    manual_files = _all_manual_files()
    ledger = _ledger()
    endpoint = f"{args.backend_url.rstrip('/')}/api/ingest-chunks"

    # Build a set of target PIDs if --pids was given
    target_pids = set(args.pids) if args.pids else None

    sent = skipped = failed = 0

    for url_key, path in sorted(manual_files.items()):
        page = _load_page(path)
        pids = _pids_for_manual(page, index)
        if not pids:
            print(f"{url_key}: no PIDs found, skipping")
            skipped += 1
            continue

        # Drop any invalid PIDs (e.g. "N/A-" scraped by mistake)
        pids = [p for p in pids if _valid_pid(p)]
        if not pids:
            print(f"{url_key}: no valid PIDs after filtering, skipping")
            skipped += 1
            continue

        # Filter to requested PIDs if --pids was given
        if target_pids:
            pids = [p for p in pids if p in target_pids]
            if not pids:
                continue

        for pid in pids:
            ledger_key = f"{url_key}::{pid}"
            if ledger_key in ledger and not args.force:
                continue

            chunks = chunk_software_manual(page, pid)
            if not chunks:
                print(f"{url_key} [{pid}]: 0 chunks, skipping")
                continue

            col = software_collection(pid)
            if args.dry_run:
                print(f"{url_key} [{pid}] -> {col}: {len(chunks)} chunks (dry run)")
                continue

            payload = {
                "collection_name": col,
                "server_name": page.get("page_title", pid),
                "url": page.get("url", ""),
                "published": page.get("published", ""),
                "replace": False,
                "chunks": chunks,
            }
            try:
                resp = requests.post(endpoint, json=payload, timeout=300)
            except Exception as e:
                print(f"{url_key} [{pid}]: ERROR {e}")
                failed += 1
                continue

            if resp.status_code != 200:
                print(f"{url_key} [{pid}]: FAILED HTTP {resp.status_code} {resp.text[:200]}")
                failed += 1
                continue

            indexed = resp.json().get("indexed", 0)
            print(f"{url_key} [{pid}] -> {col}: {indexed} chunks indexed")
            ledger[ledger_key] = {"indexed": indexed, "chunks": len(chunks),
                                  "url_key": url_key, "pid": pid, "collection": col}
            _save_ledger(ledger)
            sent += 1

    print(f"\nmanual/PID pairs sent: {sent}, skipped (no PIDs or no change): {skipped}, failed: {failed}")


if __name__ == "__main__":
    main()
