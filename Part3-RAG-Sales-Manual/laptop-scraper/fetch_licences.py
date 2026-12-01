"""
Fetch the licence text of every catalogued Program and extract its transfer ("move to another machine") clause.

Input : corpus/software/software_programs.json (built by build_software_catalogue.py)
        corpus/software/default_terms/Z126-6556.txt and i125-3301.txt (fetch_default_terms.py)
Output: corpus/software/licences/<L-id>.txt          full licence text (cached, reruns are free)
        ../rag-backend/software_licences.json         {licences: {L-id: {...clause...}}, default_terms: {...}}

The backend answers "can I move it to another server?" from this file with no LLM (the clause is quoted verbatim).
Clause classes (deterministic, never guessed):
  movable_within_enterprise  "may move the Program ... to another machine within Licensee's Enterprise"
  not_movable                "may not move / transfer" without a permission to move
  other_party_only           only restricts transfer to another party (possibly "with the machine"); moving a Program
                             between your own machines is not addressed
  needs_review               a transfer section exists but matches neither rule
  no_clause                  the licence has no transfer section (the standard terms apply)

  py -3.10 fetch_licences.py
"""
import json
import pathlib
import re

from build_software_catalogue import BASE, DELAY, OUT, _sess

import time

HERE = pathlib.Path(__file__).resolve().parent
LIC_DIR = OUT / "licences"
BACKEND_JSON = HERE.parent / "rag-backend" / "software_licences.json"
TERMS_URL = "https://www.ibm.com/support/customer/csol/terms/?id={id}&lc=en"

_TRANSFER_HEADING = re.compile(r"\b(transfer|move|moving)\b", re.IGNORECASE)


def fetch_text(rec: dict) -> str:
    path = LIC_DIR / f"{rec['licence_id']}.txt"
    if path.exists():
        return path.read_text(encoding="utf-8")
    last = None
    for attempt in range(5):
        time.sleep(DELAY * (attempt + 1) ** 2)
        try:
            r = _sess().get(BASE + "details/getLicenseDocument/", timeout=90,
                            params={"path": rec["htmlfile"], "docid": rec["licence_doc_id"]})
            r.raise_for_status()
            break
        except Exception as e:  # the Terms site answers 502 now and then
            last = e
    else:
        raise last
    text = r.text.replace("\r\n", "\n")
    LIC_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return text


def _is_heading(par: str) -> bool:
    """A heading is a one-line paragraph without a closing full stop (the licences wrap long paragraphs)."""
    return "\n" not in par and len(par) <= 100 and not par.rstrip().endswith((".", ";", ":", ","))


def transfer_section(text: str):
    """(heading, body) of the licence's transfer section, or (None, None)."""
    pars = []
    for block in (b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()):
        first, _, rest = block.partition("\n")
        # some licences put the heading and its first paragraph on consecutive lines
        if rest and _is_heading(first.strip()) and _TRANSFER_HEADING.search(first):
            pars += [first.strip(), rest.strip()]
        else:
            pars.append(block)
    for i, par in enumerate(pars):
        if not (_is_heading(par) and _TRANSFER_HEADING.search(par)):
            continue
        body = []
        for nxt in pars[i + 1:]:
            if _is_heading(nxt) or nxt.startswith("In addition to the above"):
                break
            body.append(re.sub(r"\s*\n\s*", " ", nxt))
        if body:
            return par, "\n\n".join(body)
    return None, None

def classify(clause: str) -> str:
    c = re.sub(r"\s+", " ", clause or "").lower()
    if not c:
        return "no_clause"
    if re.search(r"may move the program(?: entitlement)?[^.]*to another (machine|server)", c):
        return "movable_within_enterprise"
    if re.search(r"may not (move|transfer|relocate)", c) and not re.search(r"may (move|relocate)", c):
        # "may not transfer the Program to another/a third party" says nothing about moving it between machines
        if re.search(r"to (another|a third|any other) part(y|ies)", c):
            return "other_party_only"
        return "not_movable"
    return "needs_review"


def default_clause(path: pathlib.Path, start: str, stop: str) -> str:
    """Lines from the one starting with `start` up to the one starting with `stop` (exclusive)."""
    lines = path.read_text(encoding="utf-8").split("\n")
    i = next(k for k, ln in enumerate(lines) if ln.strip().startswith(start))
    j = next(k for k in range(i + 1, len(lines)) if lines[k].strip().startswith(stop))
    return re.sub(r"\s+", " ", " ".join(lines[i:j])).strip()


def main():
    cat = json.loads((OUT / "software_programs.json").read_text(encoding="utf-8"))
    by_licence = {}
    for pid, rec in cat.items():
        by_licence.setdefault(rec["licence_id"], rec)
    licences = {}
    for n, (lid, rec) in enumerate(sorted(by_licence.items()), 1):
        text = fetch_text(rec)
        heading, clause = transfer_section(text)
        cls = classify(clause)
        licences[lid] = {
            "licence_id": lid, "shortname": rec.get("shortname"), "effective_date": rec.get("effective_date"),
            "url": TERMS_URL.format(id=lid), "section": heading, "transfer_clause": clause,
            "transfer_class": cls,
        }
        print(f"[{n}/{len(by_licence)}] {lid} {cls:26} {heading or '-'}")

    dt = OUT / "default_terms"
    default_terms = {
        "Z126-6556": {
            "title": "IBM Product Attachment for Programs (Z126-6556)", "section": "1.b",
            "clause": default_clause(dt / "Z126-6556.txt", "b. Programs are for use within", "2. Warranties"),
        },
        "i125-3301": {
            "title": "IBM International Program License Agreement (i125-3301)", "section": "Part 1, 7.h",
            "clause": default_clause(dt / "i125-3301.txt", "h. Licensee may not sublicense", "i. All notices"),
        },
    }
    BACKEND_JSON.write_text(json.dumps({"licences": licences, "default_terms": default_terms}, indent=1,
                                       sort_keys=True), encoding="utf-8")
    from collections import Counter
    print(Counter(v["transfer_class"] for v in licences.values()))
    print("wrote", BACKEND_JSON)


if __name__ == "__main__":
    main()

