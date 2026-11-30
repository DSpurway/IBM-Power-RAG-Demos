"""
Scrape IBM Power announcement letters to the local corpus (laptop, Selenium).

Letters never change after release, so this only ever ADDS: a letter whose corpus JSON already exists is skipped
(there is deliberately no --force). The list of letters comes from the "IBM Power announcements" page; its twisties
are only show/hide wrappers, all links are in the served HTML, so a plain GET is enough for the index.

  python scrape_announcements.py --list                 # show what is on the index and what is new
  python scrape_announcements.py --ids AD26-1150 AD26-1209
  python scrape_announcements.py --new [--limit 20]     # everything on the index that is not in the corpus yet

Saves corpus/announcements/<AD id>.json (+ .html.gz).
"""
import argparse
import gzip
import json
import pathlib
import re
import time
from datetime import datetime
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

HERE = pathlib.Path(__file__).resolve().parent
CORPUS = HERE / "corpus" / "announcements"
INDEX_URL = "https://www.ibm.com/support/pages/ibm-power-announcements"
LETTER_URL = "https://www.ibm.com/docs/en/announcements/{}"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
_AD = re.compile(r"/docs/en/announcements/([^/?#]+)")


def parse_index(html: str) -> list:
    """[{'id', 'url', 'title', 'year', 'quarter', 'month'}] from the announcements index page."""
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for a in soup.find_all("a", href=_AD):
        key = _AD.search(a["href"]).group(1)
        if key in seen:
            continue
        seen.add(key)
        ul = a.find_parent("ul")
        month = ul.find_previous_sibling("h2") if ul else None
        heads = []  # enclosing show/hide headings, innermost first: quarter, year
        for box in a.find_parents("div", class_="ibm-container-body"):
            h = box.find_previous_sibling("h2")
            if h:
                heads.append(h.get_text(strip=True))
        out.append({
            "id": key, "url": a["href"], "title": a.get_text(" ", strip=True),
            "month": month.get_text(strip=True) if month else None,
            "quarter": heads[0] if heads else None, "year": heads[1] if len(heads) > 1 else None,
        })
    return out


def fetch_index() -> list:
    r = requests.get(INDEX_URL, headers={"User-Agent": UA}, timeout=60)
    r.raise_for_status()
    return parse_index(r.text)


def have(letter_id: str) -> bool:
    return (CORPUS / f"{letter_id}.json").exists()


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
    return d


def scrape_letter(driver, entry: dict) -> str:
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait
    from ibm_docs_tree import parse_page

    letter_id = entry["id"]
    driver.get(LETTER_URL.format(letter_id))
    try:
        WebDriverWait(driver, 10).until(EC.element_to_be_clickable((By.ID, "truste-consent-button"))).click()
    except Exception:
        pass
    WebDriverWait(driver, 90).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, "div.ibmdocs-content-container article.topic")))
    time.sleep(3)
    html = driver.page_source
    page = parse_page(html)
    final = urlparse(driver.current_url)
    page.update(
        id=letter_id, url=f"{final.scheme}://{final.netloc}{final.path}", scraped_at=datetime.now().isoformat(),
        index={k: entry.get(k) for k in ("title", "year", "quarter", "month")},
    )
    # the Sales Manual fields do not apply to letters; announcement_letter.py works out MTMs from the tables
    for k in ("family", "mtms", "mtm"):
        page.pop(k, None)
    CORPUS.mkdir(parents=True, exist_ok=True)
    with gzip.open(CORPUS / f"{letter_id}.html.gz", "wt", encoding="utf-8") as f:
        f.write(html)
    (CORPUS / f"{letter_id}.json").write_text(json.dumps(page, ensure_ascii=False, indent=1), encoding="utf-8")
    return page["page_title"]


def main():
    ap = argparse.ArgumentParser(description="Add new IBM Power announcement letters to the local corpus")
    ap.add_argument("--list", action="store_true", help="show the index and which letters are new, then stop")
    ap.add_argument("--new", action="store_true", help="scrape every letter on the index that is not in the corpus")
    ap.add_argument("--ids", nargs="*", default=[], help="scrape these letter ids (skipped if already in the corpus)")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()

    index = fetch_index()
    by_id = {e["id"]: e for e in index}
    new = [e for e in index if not have(e["id"])]
    print(f"Index lists {len(index)} letters; {len(index) - len(new)} already in corpus, {len(new)} new")
    if args.list:
        for e in new[:args.limit]:
            print(f"  {e['id']:12} {e['year']} {e['month']:10} {e['title'][:90]}")
        return

    targets = [by_id.get(i, {"id": i}) for i in args.ids if not have(i)] if args.ids else (new if args.new else [])
    targets = targets[:args.limit]
    if not targets:
        print("Nothing to scrape (use --new or --ids).")
        return
    driver = create_driver()
    ok = bad = 0
    try:
        for n, e in enumerate(targets, 1):
            try:
                title = scrape_letter(driver, e)
                print(f"[{n}/{len(targets)}] {e['id']}: {title}")
                ok += 1
            except Exception as ex:
                print(f"[{n}/{len(targets)}] {e['id']}: FAILED {ex}")
                bad += 1
    finally:
        driver.quit()
    print(f"=== {ok} scraped, {bad} failed ===")


if __name__ == "__main__":
    main()
