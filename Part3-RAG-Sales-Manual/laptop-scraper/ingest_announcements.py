"""
Push announcement letters into the RAG backend, one POST per (letter, family) to /api/ingest-chunks (replace=false).
A letter that names no Sales Manual family (software) is sliced per Product ID instead: one POST per (letter, Product
ID) into the collection rag_software_<pid> (for example rag_software_5765_h39).

Letters are immutable, so a local ledger (corpus/announcements/_ingested.json) records what was posted and reruns send
only letters not yet in it. Letters with neither a family nor a Product ID (services, Power Virtual Server, price
actions) are skipped and listed (see ANNOUNCEMENTS_AND_LICENCES_PLAN.md).

  python ingest_announcements.py --backend-url http://spyre.aixncc.uk.ibm.com:8400 --dry-run
  python ingest_announcements.py --backend-url http://spyre.aixncc.uk.ibm.com:8400 [--ids AD26-1150 AD26-1209]
"""
import argparse
import json

import requests

from announcement_letter import CORPUS, chunk_letter, letter_families, load, product_ids, software_collection

LEDGER = CORPUS / "_ingested.json"


def _ledger() -> dict:
    return json.loads(LEDGER.read_text(encoding="utf-8")) if LEDGER.exists() else {}


def _save(ledger: dict):
    LEDGER.write_text(json.dumps(ledger, indent=1, sort_keys=True), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend-url", default="http://localhost:8081")
    ap.add_argument("--ids", nargs="*", help="only these AD ids (still skipped if already in the ledger)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    ledger = _ledger()
    ids = args.ids or sorted(p.stem for p in CORPUS.glob("AD*.json"))
    endpoint = f"{args.backend_url.rstrip('/')}/api/ingest-chunks"
    sent = skipped = failed = 0
    for ad in ids:
        if ad in ledger:
            continue
        letter = load(ad)
        fams = letter_families(letter)
        # (label, chunks, payload fields): one POST each
        jobs = []
        if fams:
            for fam, mtms in sorted(fams.items()):
                jobs.append((fam, chunk_letter(letter, fam), {"family": fam, "mtms": mtms}))
        else:
            for pid in product_ids(letter):
                col = software_collection(pid)
                jobs.append((col, chunk_letter(letter, pid=pid), {"collection_name": col, "mtms": []}))
        if not jobs:
            skipped += 1
            print(f"{ad}: no family and no Product ID, skipped: {letter['page_title'][:80]}")
            continue
        done = {}
        ok = True
        for label, chunks, target in jobs:
            if not chunks:
                continue
            if args.dry_run:
                print(f"{ad} -> {label}: {len(chunks)} chunks (dry run)")
                continue
            payload = {**target, "server_name": letter["page_title"], "url": letter["url"],
                       "published": letter.get("published", ""), "replace": False, "chunks": chunks}
            resp = requests.post(endpoint, json=payload, timeout=300)
            if resp.status_code != 200:
                ok = False
                print(f"{ad} -> {label}: FAILED HTTP {resp.status_code} {resp.text[:200]}")
                break
            done[label] = resp.json().get("indexed", 0)
            print(f"{ad} -> {label}: {done[label]} chunks")
        if args.dry_run:
            continue
        if ok:
            ledger[ad] = done  # only complete letters are recorded, so a failed one is retried whole (ids are stable)
            _save(ledger)
            sent += 1
        else:
            failed += 1
    print(f"\nletters sent: {sent}, skipped (no family, no Product ID): {skipped}, failed: {failed}")


if __name__ == "__main__":
    main()
