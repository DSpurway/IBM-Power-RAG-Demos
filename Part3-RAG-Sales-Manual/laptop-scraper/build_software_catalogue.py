"""
Software programs catalogue: Program Number -> newest licence + authoritative Program Name, from the IBM Terms site.

Seed = Program Numbers named in the announcement letters (+ software_pids_extra.txt, one per line). Support and
subscription-only numbers (for example "S&S 1 year Registration") have no licence file on the Terms site, so they come out
as `no_licence` and are left out of the catalogue the backend uses.

Low rate (one request every DELAY seconds) and cached under corpus/software/cache/, so reruns cost nothing.

  python build_software_catalogue.py --pids 5765-H39 5648-F55   # probe a few
  python build_software_catalogue.py                             # every seed PID
Output: corpus/software/software_programs.json  {pid: {...}}  and corpus/software/no_licence.txt
"""
import argparse
import hashlib
import json
import pathlib
import re
import time

import requests

from announcement_letter import CORPUS as LETTERS, load, product_ids

HERE = pathlib.Path(__file__).resolve().parent
OUT = HERE / "corpus" / "software"
CACHE = OUT / "cache"
BASE = "https://www.ibm.com/support/customer/csol/terms/"
COUNTRIES = ["uk", "zzeu", "zzemea"]
DELAY = 0.7
PID_RE = re.compile(r"5[5-9]\d{2}-[A-Z0-9]{3}")

_session = None


def _sess():
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers["User-Agent"] = "Mozilla/5.0"
        _session.get(BASE, timeout=30)  # sets the session cookie the JSON endpoints require
    return _session


def _cached(key: str, fetch):
    path = CACHE / (hashlib.md5(key.encode()).hexdigest() + ".json")
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    for attempt in range(5):  # the Terms site answers 502 now and then
        time.sleep(DELAY * (attempt + 1) ** 2)
        try:
            data = fetch()
            break
        except requests.RequestException:
            if attempt == 4:
                raise
    CACHE.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


def search(text: str) -> list:
    def fetch():
        r = _sess().post(BASE + "getDocumentBySearchText", timeout=60, json={
            "countryList": COUNTRIES, "languageList": ["en"], "doctypeList": [], "entrytext": text})
        r.raise_for_status()
        return r.json().get("docs", [])
    return _cached("search:" + text, fetch)


def programs(doc_id: str) -> list:
    """[(program number, program name)] one licence covers."""
    def fetch():
        r = _sess().get(BASE + "details/getLicensePrograms/" + doc_id, timeout=60)
        r.raise_for_status()
        return r.json()
    data = _cached("programs:" + doc_id, fetch)
    return [(p["ibmterms_programid"], p["ibmterms_programname"])
            for d in data.get("docs", []) for p in d.get("licr_data", {}).get("licr_programs", [])]


def seed_pids() -> list:
    pids = set()
    for f in sorted(LETTERS.glob("AD*.json")):
        pids.update(product_ids(load(f.stem)))
    extra = OUT / "software_pids_extra.txt"
    if extra.exists():
        pids.update(p for p in extra.read_text().split() if PID_RE.fullmatch(p))
    return sorted(pids)


def resolve(pid: str):
    """Catalogue record for one Program Number, or None when it has no (English, active) licence file."""
    cands = {}
    for doc in search(pid):
        if doc.get("status") == "active" and doc.get("language") == "en" and str(doc.get("doctype", "")).startswith("LIC"):
            cands.setdefault(doc["id"], doc)
    # newest licence first; the first one that really lists this Program Number gives the name to show
    for doc in sorted(cands.values(), key=lambda d: d.get("web_effective_date", ""), reverse=True):
        progs = programs(doc["_id"])
        names = {name for num, name in progs if num == pid}
        if names:
            return {
                "pid": pid,
                "name": sorted(names, key=len)[0],
                "licence_id": doc["id"], "licence_doc_id": doc["_id"], "doctype": doc["doctype"],
                "effective_date": doc.get("web_effective_date"), "shortname": doc.get("shortname"),
                "htmlfile": doc.get("htmlfile"),
                "also_covers": sorted({num for num, _ in progs if num != pid}),
                "licences_found": len(cands),
            }
    return None


# Subscription/term SKUs carry the duration in the first digits (5771-S2S = 1 year, 5775-S2S = 5 years) and have no
# licence file of their own; the licence is the base program's (5765-S2S). Only these prefixes, and only a base in the
# 5765/5639 ranges, so look-alikes (5771-AC1 cloud savings plan vs 5733-AC1 ARCAD) are not joined.
DURATION_PREFIXES = {f"57{n}" for n in range(71, 78)}
BASE_PREFIXES = ("5765", "5639")


def attach_duration_variants(cat: dict, none: list) -> list:
    """Adds `variants` (duration SKUs) to base records; returns the Program Numbers still without a licence."""
    by_suffix = {}
    for pid in cat:
        if pid[:4] in BASE_PREFIXES:
            by_suffix.setdefault(pid[5:], []).append(pid)
    rest = []
    for pid in none:
        bases = by_suffix.get(pid[5:], [])
        if pid[:4] in DURATION_PREFIXES and len(bases) == 1:
            cat[bases[0]].setdefault("variants", []).append(pid)
        else:
            rest.append(pid)
    return rest


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pids", nargs="*")
    args = ap.parse_args()
    pids = args.pids or seed_pids()
    OUT.mkdir(parents=True, exist_ok=True)
    cat, none = {}, []
    for i, pid in enumerate(pids, 1):
        rec = resolve(pid)
        if rec:
            cat[pid] = rec
            print(f"[{i}/{len(pids)}] {pid}  {rec['name']}  ({rec['licence_id']}, {rec['effective_date']}, "
                  f"{rec['licences_found']} licences)")
        else:
            none.append(pid)
            print(f"[{i}/{len(pids)}] {pid}  no licence file")
    if not args.pids:
        none = attach_duration_variants(cat, none)

        (OUT / "software_programs.json").write_text(json.dumps(cat, indent=1, sort_keys=True), encoding="utf-8")
        (OUT / "no_licence.txt").write_text("\n".join(none) + "\n", encoding="utf-8")
        print(f"\n{len(cat)} programs with a licence, {len(none)} without (support/subscription or not on the Terms site)")


if __name__ == "__main__":
    main()
