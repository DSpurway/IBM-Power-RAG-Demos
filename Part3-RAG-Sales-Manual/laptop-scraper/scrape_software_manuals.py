"""
Software Sales Manuals -> local corpus (laptop, Selenium).

A software Sales Manual is small (Product life cycle dates, Program number, Abstract, Description, requirements ...) and has
no feature codes, but its life cycle table gives Announced / Available / Marketing Withdrawn / Service Discontinued per
version (VRM) of a Program Number. The URL slug is no help (".../i-operating-system-75" is the 7.6 manual), so each Program
Number is looked up with the IBM Docs search API (the call behind https://www.ibm.com/docs/en/search/5770-SS1?type=salesmanual).
That API answers 403 to plain HTTP, so the call is made from inside the browser page (same origin, same session).

One manual can cover several Program Numbers (PowerHA: 5765-H37/H39/H43/H44), and some Program Numbers have no manual.
Unlike letters, manuals are revised, and the search result's "Last Updated" date is NOT a reliable signal (the Db2 Mirror
manual says 2024-10-22 but its table already lists 7.6, announced 2025-04-08). So a manual is scraped once, and --refresh
scrapes every manual again and reports which ones changed (html hash).

  python scrape_software_manuals.py --pids 5770-SS1 5765-H39      # probe
  python scrape_software_manuals.py                                # every Program Number named in the letters + the catalogue
  python scrape_software_manuals.py --refresh                      # scrape all manuals again, report the ones that changed
  python scrape_software_manuals.py --link                         # no browser: attach Program Numbers the scraped pages name
  python scrape_software_manuals.py --list                         # show the index and what is missing

Output: corpus/software/software_manuals_index.json   {pid: {urlKey, fullurl, product_key, title, date, pids} | null}
        corpus/software/manuals/<urlKey>.json (+ .html.gz)
"""
import argparse
import gzip
import hashlib
import json
import pathlib
import re
import time
from datetime import datetime
from urllib.parse import quote, urlparse

from build_software_catalogue import seed_pids
from ibm_docs_tree import walk

HERE = pathlib.Path(__file__).resolve().parent
OUT = HERE / "corpus" / "software"
MANUALS = OUT / "manuals"
CACHE = OUT / "cache_manuals"
INDEX = OUT / "software_manuals_index.json"
START_PAGE = "https://www.ibm.com/docs/en/search/5770-SS1?type=salesmanual"
API = "/docs/api/v1/search/announcements?query={q}&type=salesManual&start=0&limit=20"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
FETCH_JS = ("const cb=arguments[arguments.length-1];fetch(arguments[0]).then(r=>r.text().then(t=>cb([r.status,t])))"
            ".catch(e=>cb([0,String(e)]));")
DELAY = 0.6


def create_driver():
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    o = Options()
    o.add_argument("--headless=new")
    o.add_argument("--window-size=1400,1000")
    o.add_argument("--disable-gpu")
    o.add_argument(f"--user-agent={UA}")
    d = webdriver.Chrome(options=o)
    d.set_page_load_timeout(90)
    d.set_script_timeout(60)
    d.get(START_PAGE)  # the search API only answers inside a loaded docs page
    time.sleep(6)
    return d


def search(driver, pid: str) -> list:
    """Sales Manual topics that mention this Program Number (cached; the result never needs a second request)."""
    path = CACHE / (hashlib.md5(pid.encode()).hexdigest() + ".json")
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    for attempt in range(4):
        time.sleep(DELAY * (attempt + 1))
        if not driver.current_url.startswith("https://www.ibm.com/docs/"):
            driver.get(START_PAGE)
            time.sleep(4)
        status, body = driver.execute_async_script(FETCH_JS, API.format(q=quote(pid)))
        if status == 200:
            topics = json.loads(body).get("topics", [])
            CACHE.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(topics), encoding="utf-8")
            return topics
    raise RuntimeError(f"search for {pid} failed (last status {status})")


def _tags(topic: dict) -> dict:
    return {t["name"].split(".")[-1]: t["value"] for t in topic.get("tags", [])}


def pick(pid: str, topics: list):
    """The manual that lists this Program Number among the ones it covers (its own manual first, then the newest)."""
    nodash = pid.replace("-", "")
    hits = [t for t in topics if t.get("docType") == "salesManual" and nodash in (_tags(t).get("pids") or [])]
    hits.sort(key=lambda t: t.get("date", ""), reverse=True)
    hits.sort(key=lambda t: t["product"]["key"] != "S" + nodash)
    if not hits:
        return None
    t = hits[0]
    return {"urlKey": t["urlKey"], "fullurl": t["fullurl"], "product_key": t["product"]["key"],
            "title": t["product"]["label"], "date": t.get("date"),
            "pids": [f"{p[:4]}-{p[4:]}" for p in _tags(t).get("pids", [])]}


def scrape_manual(driver, rec: dict) -> tuple:
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait
    from ibm_docs_tree import parse_page

    driver.get(rec["fullurl"])
    try:
        WebDriverWait(driver, 10).until(EC.element_to_be_clickable((By.ID, "truste-consent-button"))).click()
    except Exception:
        pass
    WebDriverWait(driver, 90).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, "div.ibmdocs-content-container article.topic")))
    time.sleep(3)
    html = driver.page_source
    page = parse_page(html)
    old = MANUALS / f"{rec['urlKey']}.json"
    changed = old.exists() and json.loads(old.read_text(encoding="utf-8")).get("html_sha256") != page["html_sha256"]
    final = urlparse(driver.current_url)
    page.update(id=rec["urlKey"], url=f"{final.scheme}://{final.netloc}{final.path}", scraped_at=datetime.now().isoformat(),
                doc_type="software_sales_manual", pids=rec["pids"], product_key=rec["product_key"],
                last_updated=rec["date"], index_title=rec["title"])
    for k in ("family", "mtms", "mtm"):  # the server fields do not apply
        page.pop(k, None)
    MANUALS.mkdir(parents=True, exist_ok=True)
    with gzip.open(MANUALS / f"{rec['urlKey']}.html.gz", "wt", encoding="utf-8") as f:
        f.write(html)
    (MANUALS / f"{rec['urlKey']}.json").write_text(json.dumps(page, ensure_ascii=False, indent=1), encoding="utf-8")
    return page["page_title"], changed


PID_RE = re.compile(r"\b5[5-9]\d{2}-[A-Z0-9]{2,4}\b")

# PIDs that appear in ordering sections of product manuals but are not themselves
# the subject of those manuals.  They must never be used as collection targets or
# linked via link_page_pids.  Add new entries here if the same issue recurs.
ADMIN_PIDS = frozenset({
    "5733-ITL",   # IBM i Temporary Licensing – umbrella programme, covers ~100 LPPs
    "5733-NKY",   # Remove Keys/ePoEs for Transferred Software – administrative key utility
})


def page_pids(page: dict) -> set:
    """Program Numbers a manual itself names in its title, life cycle table and Program number section.

    Administrative PIDs (ADMIN_PIDS) are excluded because they appear in the ordering
    section of many manuals without being a subject of those manuals.

    Only PIDs that also appear in the life cycle table are considered reliable subjects.
    PIDs from the 'Program number' section that do NOT appear in the life cycle table
    are accepted only when they share the same 4-digit prefix as a life cycle PID (i.e.
    they are S&S / maintenance SKUs for the same product family).
    """
    # Collect PIDs from the life cycle table (ground truth for what this manual covers)
    lifecycle_pids: set = set()
    for path, node in walk(page["tree"]):
        if re.match(r"product life ?cycle", path[-1], re.I):
            lifecycle_pids |= set(PID_RE.findall(node["text"]))
    lifecycle_pids -= ADMIN_PIDS

    # Prefixes (e.g. "5770") of lifecycle PIDs — used to accept S&S / maintenance siblings
    lifecycle_prefixes = {p[:4] for p in lifecycle_pids}

    # Collect PIDs from the Program number section and the page title
    ordering_pids: set = set(PID_RE.findall(page["page_title"]))
    for path, node in walk(page["tree"]):
        if re.match(r"program number", path[-1], re.I):
            ordering_pids |= set(PID_RE.findall(node["text"]))
    ordering_pids -= ADMIN_PIDS

    # Accept ordering PIDs only when they share a prefix with a lifecycle PID
    accepted = lifecycle_pids | {p for p in ordering_pids if p[:4] in lifecycle_prefixes}
    return accepted


def link_page_pids(index: dict) -> int:
    """The search API's PID tags are incomplete (the BRMS manual is tagged 5770-BR1 only but its page covers 5770-BR2):
    a Program Number without a manual is attached to a scraped manual whose page names it.

    Admin PIDs are never linked, even if a page mentions them.
    """
    recs = {r["urlKey"]: r for r in index.values() if r}
    named = {}
    for key, rec in recs.items():
        f = MANUALS / f"{key}.json"
        if f.exists():
            for pid in page_pids(json.loads(f.read_text(encoding="utf-8"))):
                if pid not in ADMIN_PIDS:
                    named.setdefault(pid, rec)
    n = 0
    for pid in index:
        if pid in ADMIN_PIDS:
            continue
        if not index[pid] and pid in named:
            index[pid] = {**named[pid], "linked_by": "page"}
            n += 1
    return n


def main():
    ap = argparse.ArgumentParser(description="Software Sales Manuals -> local corpus")
    ap.add_argument("--pids", nargs="*", help="only these Program Numbers (default: every seed Program Number)")
    ap.add_argument("--list", action="store_true", help="show the index and what is missing, then stop")
    ap.add_argument("--refresh", action="store_true", help="scrape manuals already in the corpus again")
    ap.add_argument("--link", action="store_true", help="no browser: attach Program Numbers named by scraped pages")
    ap.add_argument("--limit", type=int, default=None, help="scrape at most this many manuals")
    args = ap.parse_args()

    index = json.loads(INDEX.read_text(encoding="utf-8")) if INDEX.exists() else {}
    pids = args.pids or seed_pids()
    if args.link:
        print(f"{link_page_pids(index)} Program Numbers attached to a manual their page names")
        INDEX.write_text(json.dumps(index, indent=1, sort_keys=True), encoding="utf-8")
        return
    if args.list:
        have = [p for p in pids if index.get(p)]
        print(f"{len(have)} of {len(pids)} Program Numbers have a manual; no manual: {[p for p in pids if not index.get(p)][:40]}")
        recs = {r["urlKey"] for r in index.values() if r}
        print("not scraped yet:", [k for k in recs if not (MANUALS / f"{k}.json").exists()][:40])
        return
    driver = create_driver()
    try:
        for n, pid in enumerate(pids, 1):
            index[pid] = pick(pid, search(driver, pid))
            if n % 25 == 0 or n == len(pids):
                INDEX.parent.mkdir(parents=True, exist_ok=True)
                INDEX.write_text(json.dumps(index, indent=1, sort_keys=True), encoding="utf-8")
                print(f"searched {n}/{len(pids)}", flush=True)
        recs = {r["urlKey"]: r for p, r in index.items() if r and p in pids}
        todo = [r for r in recs.values() if args.refresh or not (MANUALS / f"{r['urlKey']}.json").exists()][:args.limit]
        print(f"{sum(1 for p in pids if index.get(p))} of {len(pids)} Program Numbers have a Sales Manual, "
              f"{len(recs)} distinct manuals, {len(todo)} to scrape", flush=True)
        ok = bad = 0
        for n, rec in enumerate(todo, 1):
            try:
                title, changed = scrape_manual(driver, rec)
                print(f"[{n}/{len(todo)}] {rec['urlKey']}: {title}{'  CHANGED' if changed else ''}", flush=True)
                ok += 1
            except Exception as ex:
                print(f"[{n}/{len(todo)}] {rec['urlKey']}: FAILED {ex}", flush=True)
                bad += 1
        print(f"=== {ok} scraped, {bad} failed ===")
        print(f"{link_page_pids(index)} Program Numbers attached to a manual their page names")
        INDEX.write_text(json.dumps(index, indent=1, sort_keys=True), encoding="utf-8")
    finally:
        driver.quit()


if __name__ == "__main__":
    main()
