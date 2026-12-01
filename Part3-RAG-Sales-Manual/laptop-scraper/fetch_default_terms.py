"""
Fetch the standard IBM terms used as the fallback for licence questions and store them as text next to the PDF.

Z126-6556 = Product Attachment for Programs (linked from the Client Relationship Agreement Z126-6548). The Terms site serves
these as PDFs (`/terms/api/download/<_id>`); text comes from pypdf in layout mode, which keeps word spacing intact
(the plain mode splits words: "Program s", "Clien t").

  python fetch_default_terms.py [Z126-6556 ...]
Output: corpus/software/default_terms/<id>.pdf and <id>.txt
"""
import pathlib
import re
import sys

import pypdf

from build_software_catalogue import BASE, _sess, search

OUT = pathlib.Path(__file__).resolve().parent / "corpus" / "software" / "default_terms"


def fetch(doc_id: str) -> dict:
    doc = next(d for d in search(doc_id) if d["id"] == doc_id and d["language"] == "en" and d["status"] == "active")
    r = _sess().get(BASE + "api/download/" + doc["_id"], timeout=90)
    r.raise_for_status()
    assert r.content[:4] == b"%PDF", f"{doc_id}: not a PDF"
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{doc_id}.pdf").write_bytes(r.content)
    pages = pypdf.PdfReader(OUT / f"{doc_id}.pdf").pages
    text = "\n".join(p.extract_text(extraction_mode="layout") for p in pages)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    # running page header/footer (title repeated on every page, "Z126-6556-09-ALL_08-2026_ en Page 1 of 3")
    lines = [ln for i, ln in enumerate(lines)
             if not re.search(r"Page \d+ of \d+$", ln) and not (i and ln == lines[0])]

    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() + "\n"
    (OUT / f"{doc_id}.txt").write_text(text, encoding="utf-8")
    return {"id": doc_id, "shortname": doc["shortname"], "version": doc["version"], "date_version": doc["date_version"],
            "effective_date": doc["web_effective_date"], "chars": len(text)}


if __name__ == "__main__":
    for d in sys.argv[1:] or ["Z126-6556"]:
        print(fetch(d))
