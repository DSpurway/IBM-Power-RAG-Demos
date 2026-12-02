"""
Ingest the IBM Power learning app's gems into the RAG backend as a second knowledge source.

  node export_learning_gems.mjs                       (writes corpus/learning/gems.json from the live app source)
  python ingest_learning_gems.py --dry-run            (shows the chunks, posts nothing)
  python ingest_learning_gems.py --backend-url http://spyre.aixncc.uk.ibm.com:8400

Two chunks per gem:
  fact   the gem's universal Stage 1 fact (the documentation-like part)
  value  the "why it matters" facets, in the voice of the chosen seller class (default ibm_power_seller)

Every chunk links back to the world page in the learning app (source = <app url>/world/<world id>), so an
answer can send the reader to the gamified lesson. Collection: rag_learning (replaced on each run).
"""
import argparse
import hashlib
import json
import pathlib
from datetime import datetime

import requests

VERSION = "1.0.0"
COLLECTION = "rag_learning"
DEFAULT_APP_URL = "https://ibm-power-learning-app.2bjqq6sfqyg8.eu-gb.codeengine.appdomain.cloud"
CLASSES = ("ibm_power_seller", "ibm_brand_seller", "business_partner")

HERE = pathlib.Path(__file__).resolve().parent
GEMS_FILE = HERE / "corpus" / "learning" / "gems.json"


def chunk_gems(data: dict, app_url: str, seller_class: str = "ibm_power_seller") -> list:
    worlds, gems = data["worlds"], data["gems"]
    app_url = app_url.rstrip("/")
    stamp = datetime.utcnow().isoformat() + "Z"
    out = []
    for gem in gems:
        world = worlds[gem["world"]]
        head = f"IBM Power Learning - {world['name']} - {gem['name']}"
        base = {
            "section_type": "content_section",
            "server_name": "IBM Power Learning",
            "source": f"{app_url}/world/{world['id']}",
            "priority": "medium", "query_type": "full_rag",
            "doc_type": "learning_gem", "gem_id": gem["id"], "gem_name": gem["name"],
            "world": world["id"], "world_name": world["name"], "universe": world.get("universe", "power"),
            "chunker_version": VERSION, "ingestion_timestamp": stamp,
        }
        fact = gem["fact"].strip()
        out.append({
            "text": f"{head}\n\n{fact}",
            "metadata": {**base, "section_title": f"{gem['name']} - fact", "section_path": f"{world['name']} > {gem['name']}",
                         "chunk_kind": "fact", "content_hash": hashlib.sha256(fact.encode()).hexdigest()},
        })
        facets = [(f["name"], (f.get(seller_class) or "").strip()) for f in gem.get("facets", [])]
        facets = [(n, t) for n, t in facets if t]
        if facets:
            body = "\n\n".join(f"{n}: {t}" for n, t in facets)
            out.append({
                "text": f"{head} - why it matters\n\n{body}",
                "metadata": {**base, "section_title": f"{gem['name']} - why it matters",
                             "section_path": f"{world['name']} > {gem['name']} > why it matters",
                             "chunk_kind": "value", "content_hash": hashlib.sha256(body.encode()).hexdigest()},
            })
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend-url", default="http://localhost:8081")
    ap.add_argument("--app-url", default=DEFAULT_APP_URL, help="base URL of the learning app (for the link-back)")
    ap.add_argument("--seller-class", default="ibm_power_seller", choices=CLASSES)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    data = json.loads(GEMS_FILE.read_text(encoding="utf-8"))
    chunks = chunk_gems(data, args.app_url, args.seller_class)
    print(f"{len(data['gems'])} gems -> {len(chunks)} chunks "
          f"({sum(c['metadata']['chunk_kind'] == 'fact' for c in chunks)} fact, "
          f"{sum(c['metadata']['chunk_kind'] == 'value' for c in chunks)} value)")
    if args.dry_run:
        for c in chunks[:2]:
            print("\n" + c["text"][:400] + "\n  source:", c["metadata"]["source"])
        return

    payload = {"collection_name": COLLECTION, "server_name": "IBM Power Learning", "url": args.app_url,
               "replace": True, "chunks": chunks}
    resp = requests.post(f"{args.backend_url.rstrip('/')}/api/ingest-chunks", json=payload, timeout=600)
    print(resp.status_code, resp.text[:300])
    resp.raise_for_status()


if __name__ == "__main__":
    main()
