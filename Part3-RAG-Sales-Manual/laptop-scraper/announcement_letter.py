"""
Announcement letter -> chunks, sliced per Sales Manual family.

Letters are not like Sales Manuals: no fixed sections, and machine types appear as table columns
("Machine Type | Model" = "9043 | MRU", or only "Model" with the machine type in the line above the table),
not as "9043-MRU". Product IDs (5765-H39) look like MTMs but are not, so an MTM is only accepted if it comes from a
machine-type column or is a known MTM from sources.json.

  letter -> families        letter_families(letter)
  (letter, family) -> chunks  chunk_letter(letter, family)     family=None -> the whole letter (no-MTM letters)

Each chunk starts with "Announcement AD26-1150 (24 November 2026) - <title> > <section>" so the letter is cited and
dated, and carries doc_type=announcement so a Sales Manual refresh (replace) can keep it.

  python announcement_letter.py AD26-1150            # families, unmapped MTMs, product IDs and chunk preview
  python announcement_letter.py --all                # one summary line per letter in the corpus
"""
import hashlib
import json
import pathlib
import re
import sys
from datetime import datetime

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "rag-backend"))
from server_mtm_mapper import MTM_FAMILY_MAP, MTM_SERVER_MAP, SERVER_MTM_MAP  # noqa: E402
from ibm_docs_tree import walk  # noqa: E402

CORPUS = HERE / "corpus" / "announcements"
VERSION = "1.2.0"
MAX_CHARS = 1500

MTM_RE = re.compile(r"\b(\d{4}-[A-Z0-9]{3})\b")
PID_RE = re.compile(r"\b(5[5-9]\d{2}-[A-Z0-9]{3})\b")  # IBM program numbers: 5765-H39, 5770-SS1, 5692-A6P
# Facts that belong in every chunk's header rather than in a chunk of their own
HEADER_FACTS = {"planned availability date": "Planned availability", "regional availability": "Regional availability"}
BOILERPLATE = re.compile(
    r"IBM reserves the right to modify or withdraw this announcement|This announcement is provided for your information only"
    r"|might not be available for purchase in all countries|^Note:\s*Note:", re.I)
_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december"]
_DATE = re.compile(r"\b(\d{1,2})\s+(" + "|".join(_MONTHS) + r")\s+(\d{4})\b", re.I)
_DATE_US = re.compile(r"\b(" + "|".join(_MONTHS) + r")\s+(\d{1,2}),\s+(\d{4})\b", re.I)  # "December 4, 2026"


def _with_iso(text: str) -> str:
    """'27 November 2026' / 'December 4, 2026' -> same text plus '(2026-11-27)' so both forms match a question."""
    text = _DATE.sub(lambda m: f"{m.group(0)} ({m.group(3)}-{_MONTHS.index(m.group(2).lower()) + 1:02d}-{int(m.group(1)):02d})",
                     text)
    return _DATE_US.sub(lambda m: f"{m.group(0)} ({m.group(3)}-{_MONTHS.index(m.group(1).lower()) + 1:02d}-{int(m.group(2)):02d})",
                        text)


# ---------------------------------------------------------------- tables
def _cells(line: str) -> list:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _parse_table(block: str):
    lines = [ln for ln in block.split("\n") if ln.startswith("|")]
    if len(lines) < 2:
        return None
    return _cells(lines[0]), [_cells(ln) for ln in lines[2:]]  # lines[1] is the |---| separator


def _find(header, *patterns):
    for i, h in enumerate(header):
        if any(re.fullmatch(p, h.strip(), re.I) for p in patterns):
            return i
    return None


def _row_mtm(header, row, ctx_mtm):
    """MTM of one table row, or None if the table says nothing about machines."""
    c_mt = _find(header, r"machine\s*type")
    c_model = _find(header, r"model")
    c_both = _find(header, r"machine\s*type\s*model", r"mtm")
    get = lambda i: row[i].strip() if i is not None and i < len(row) else ""
    if c_both is not None and MTM_RE.fullmatch(get(c_both)):
        return get(c_both)
    if c_mt is not None and c_model is not None and get(c_mt) and get(c_model):
        return f"{get(c_mt)}-{get(c_model)}"
    if c_model is not None and ctx_mtm and get(c_model):  # "Model" only: machine type is in the line above
        return f"{ctx_mtm.split('-')[0]}-{get(c_model)}"
    return None


def _has_machine_columns(header) -> bool:
    return any(_find(header, p) is not None for p in (r"machine\s*type", r"machine\s*type\s*model", r"mtm", r"model"))


def _render(header, rows) -> str:
    return "\n".join(["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
                     + ["| " + " | ".join(r) + " |" for r in rows])


# ---------------------------------------------------------------- letter -> sections of units
def _units(node_text: str) -> list:
    """Blocks of a section as units: {'t': 'text', 'text'} or {'t': 'table', 'lead', 'header', 'rows': [(cells, mtm)]}."""
    out, blocks = [], [b.strip() for b in node_text.split("\n\n") if b.strip()]
    i = 0
    while i < len(blocks):
        b = blocks[i]
        if b.startswith("|"):
            parsed = _parse_table(b)
            lead = None
            if out and out[-1]["t"] == "text" and out[-1]["text"].endswith(":") and len(out[-1]["text"]) < 400:
                lead = out.pop()["text"]
            if parsed:
                header, rows = parsed
                ctx = MTM_RE.search(lead or "")
                ctx = ctx.group(1) if ctx and ctx.group(1) in MTM_FAMILY_MAP else None
                out.append({"t": "table", "lead": lead, "header": header,
                            "machine": _has_machine_columns(header),
                            "rows": [(r, _row_mtm(header, r, ctx)) for r in rows]})
        elif not BOILERPLATE.search(b):
            out.append({"t": "text", "text": b})
        i += 1
    return out


def _sections(letter: dict) -> list:
    """[(path, facts_key or None, units)] for every node with text."""
    res = []
    for path, node in walk(letter["tree"]):
        if node["text"].strip():
            key = HEADER_FACTS.get(path[-1].lower())
            res.append((path, key, _units(node["text"])))
    return res


# ---------------------------------------------------------------- which families does a letter touch
def _family_mtms(family: str) -> set:
    return {m for m, f in MTM_FAMILY_MAP.items() if f == family}


_MODEL_RE = None


def _model_regex():
    global _MODEL_RE
    if _MODEL_RE is None:
        models = sorted(SERVER_MTM_MAP, key=len, reverse=True)
        _MODEL_RE = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(re.escape(m) for m in models) + r")(?![A-Za-z0-9]|-[A-Z0-9])")
    return _MODEL_RE


def letter_mtms(letter: dict) -> dict:
    """{'mapped': {mtm: family}, 'unmapped': [mtm], 'via': 'tables'|'text'|'model names'|None}"""
    found, via = [], None
    for _, _, units in _sections(letter):
        for u in units:
            if u["t"] == "table":
                found += [m for _, m in u["rows"] if m]
    if found:
        via = "tables"
    text = "\n".join(n["text"] for _, n in walk(letter["tree"])) + "\n" + letter["page_title"]
    known = [m for m in MTM_RE.findall(text) if m in MTM_FAMILY_MAP]  # PIDs (5765-H39) are not in the map
    if known:
        found += known
        via = via or "text"
    if not found:
        names = _model_regex().findall(text)
        found = [SERVER_MTM_MAP[n] for n in names]
        via = "model names" if found else None
    uniq = list(dict.fromkeys(found))
    return {"mapped": {m: MTM_FAMILY_MAP[m] for m in uniq if m in MTM_FAMILY_MAP},
            "unmapped": [m for m in uniq if m not in MTM_FAMILY_MAP], "via": via}


def letter_families(letter: dict) -> dict:
    """{family: [mtms of this letter in that family]}"""
    fams = {}
    for mtm, fam in letter_mtms(letter)["mapped"].items():
        fams.setdefault(fam, []).append(mtm)
    return fams


def product_ids(letter: dict) -> list:
    text = "\n".join(n["text"] for _, n in walk(letter["tree"]))
    machine_types = set(letter_mtms(letter)["unmapped"])  # 5838-S51 (a drawer in a Machine Type | Model table), not a program
    return [p for p in dict.fromkeys(PID_RE.findall(text))
            if p not in MTM_FAMILY_MAP and p not in machine_types]


# ---------------------------------------------------------------- software: one collection per Product ID
def software_collection(pid: str) -> str:
    return "rag_software_" + pid.lower().replace("-", "_")


_CATALOGUE = None


def _catalogue() -> dict:
    global _CATALOGUE
    if _CATALOGUE is None:
        f = HERE / "corpus" / "software" / "software_programs.json"
        _CATALOGUE = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    return _CATALOGUE


def pid_names(letter: dict) -> dict:
    """{pid: program name}: the IBM Terms catalogue name if known, else the 'Program name' cell of the letter's tables."""
    names = {}
    for _, _, units in _sections(letter):
        for u in units:
            if u["t"] != "table":
                continue
            c_name = _find(u["header"], r"program name.*")
            if c_name is None:
                continue
            for cells, _ in u["rows"]:
                m = PID_RE.search(" ".join(cells))
                if m and c_name < len(cells) and cells[c_name].strip():
                    names.setdefault(m.group(1), cells[c_name].strip())
    for pid, rec in _catalogue().items():
        if rec.get("name"):
            names[pid] = rec["name"].strip()
    return names


def _text_for_pid(text: str, pid: str) -> bool:
    """Prose goes to a Product ID if it names it, or names no Product ID at all (shared prose)."""
    return pid in text or not PID_RE.search(text)


def _pid_rows(u: dict, pid: str, section_mentions: bool) -> list:
    hits = [c for c, _ in u["rows"] if pid in " ".join(c)]
    if hits:
        return hits
    if any(PID_RE.search(" ".join(c)) for c, _ in u["rows"]):
        return []  # a program table with no row for this program
    # a table with no Product IDs at all (feature numbers): only if the section or its lead-in names this program
    return [c for c, _ in u["rows"]] if (section_mentions or pid in (u["lead"] or "")) else []


# ---------------------------------------------------------------- chunking
def _table_pieces(lead, header, rows, cap):
    """Row-wise pieces of a table, each repeating the lead-in (the effective date!) and the header."""
    head = (lead + "\n\n" if lead else "")
    pieces, cur = [], []
    for r in rows:
        trial = head + _render(header, cur + [r])
        if cur and len(trial) > cap:
            pieces.append(head + _render(header, cur))
            cur = []
        cur.append(r)
    if cur:
        pieces.append(head + _render(header, cur))
    return pieces


def _text_pieces(text, cap):
    out, cur = [], ""
    for sent in re.split(r"(?<=[.!?])\s+|\n", text):
        if cur and len(cur) + 1 + len(sent) > cap:
            out.append(cur)
            cur = sent
        else:
            cur = f"{cur}\n{sent}" if cur else sent
    if cur:
        out.append(cur)
    return out


def _pack(pieces, cap):
    chunks, cur = [], ""
    for p in pieces:
        if cur and len(cur) + 2 + len(p) > cap:
            chunks.append(cur)
            cur = ""
        cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        chunks.append(cur)
    return chunks


def chunk_letter(letter: dict, family=None, cap: int = MAX_CHARS, pid=None) -> list:
    """Chunks for one (letter, family), or for one (letter, Product ID) when pid is given.
    family=None and pid=None keeps every row."""
    mtms = _family_mtms(family) if family else None
    ad, title, published = letter["id"], letter["page_title"], letter.get("published") or ""
    sections = _sections(letter)
    facts = [f"{label}: {_with_iso(' '.join(u['text'] for u in units if u['t'] == 'text').rstrip('.'))}"
             for path, key, units in sections if (label := HEADER_FACTS.get(path[-1].lower()))]
    head = f"Announcement {ad} ({published}) - {title}"
    fam_mtms = sorted(mtms & set(letter_mtms(letter)["mapped"])) if mtms else []
    # Letters say "9824 | 42A", not "S1124": name the server so a question about it matches (and the LLM links them)
    if fam_mtms:
        facts.append("Applies to: " + ", ".join(f"{MTM_SERVER_MAP[m]} ({m})" if m in MTM_SERVER_MAP else m
                                                 for m in fam_mtms))
    pname = pid_names(letter).get(pid, "") if pid else ""
    if pid:
        facts.append(f"Applies to: {pname} ({pid})" if pname else f"Applies to: {pid}")
    content_hash = hashlib.sha256(json.dumps(letter["tree"], sort_keys=True).encode()).hexdigest()
    out = []
    for path, key, units in sections:
        if key:
            continue
        section_mentions = bool(pid) and any(pid in u["text"] for u in units if u["t"] == "text")
        if pid:
            # A section built around program tables (withdrawal dates ...) says nothing about this program unless
            # one of its rows or sentences names it; its shared prose alone would suggest the program is affected.
            prog_rows = [c for u in units if u["t"] == "table" for c, _ in u["rows"] if PID_RE.search(" ".join(c))]
            if prog_rows and not (section_mentions or any(pid in " ".join(c) for c in prog_rows)):
                continue
        pieces = []
        for u in units:
            if u["t"] == "text":
                if pid and not _text_for_pid(u["text"], pid):
                    continue
                pieces += _text_pieces(_with_iso(u["text"]), cap - 300)
            else:
                if pid:
                    rows = _pid_rows(u, pid, section_mentions)
                else:
                    rows = [c for c, m in u["rows"] if mtms is None or not u["machine"] or m in mtms]
                if rows:
                    pieces += _table_pieces(_with_iso(u["lead"]) if u["lead"] else None, u["header"], rows, cap - 300)
        if not pieces:  # e.g. a table-only section with no row for this family
            continue
        parts = _pack(pieces, cap - 300)
        for i, part in enumerate(parts):
            line1 = f"{head} > {' > '.join(path)}"
            text = line1 + (("\n" + "; ".join(facts)) if facts else "") + "\n\n" + part
            out.append({"text": text, "metadata": {
                "section_type": "content_section", "section_title": f"{ad} {path[-1]}",
                "section_path": " > ".join(path), "server_name": title,
                "mtm": fam_mtms[0] if fam_mtms else None, "mtms": fam_mtms, "family": family,
                **({"product_id": pid, "product_name": pname, "collection": software_collection(pid)} if pid else {}),
                "source": letter["url"], "priority": "medium", "query_type": "full_rag",
                "chunk_strategy": "announcement_slice", "doc_type": "announcement", "announcement_id": ad,
                "published": published, "announcement_month": " ".join(
                    filter(None, [(letter.get("index") or {}).get("month"), (letter.get("index") or {}).get("year")])),
                "part_index": i, "total_parts": len(parts), "content_hash": content_hash,
                "ingestion_timestamp": datetime.utcnow().isoformat() + "Z", "chunker_version": VERSION}})
    return out


def load(letter_id: str) -> dict:
    return json.loads((CORPUS / f"{letter_id}.json").read_text(encoding="utf-8"))


def _summary(letter: dict) -> str:
    info = letter_mtms(letter)
    fams = letter_families(letter)
    return (f"{letter['id']:11} {letter.get('published', ''):17} families={str(sorted(fams) or '-'):<40} via={info['via']} "
            f"unmapped={info['unmapped'][:6]} pids={len(product_ids(letter))}")


def main():
    args = sys.argv[1:]
    if not args or args == ["--all"]:
        for f in sorted(CORPUS.glob("AD*.json")):
            print(_summary(load(f.stem)))
        return
    letter = load(args[0])
    print(_summary(letter))
    print("product IDs:", product_ids(letter))
    fams = letter_families(letter)
    if not fams and "--software" in args:
        # no Sales Manual family: one slice per Product ID  (python announcement_letter.py AD26-0420 --software [PID])
        only = [a for a in args[2:] if PID_RE.fullmatch(a)]
        for pid in only or product_ids(letter):
            chunks = chunk_letter(letter, pid=pid)
            print(f"\n##### {software_collection(pid)}: {len(chunks)} chunks, {sum(len(c['text']) for c in chunks)} chars")
            if only:
                for c in chunks[:6]:
                    print("-" * 80)
                    print(c["text"])
        return
    for fam in (fams or {None: []}):
        chunks = chunk_letter(letter, fam)
        print(f"\n##### family={fam} mtms={fams.get(fam)}: {len(chunks)} chunks, "
              f"{sum(len(c['text']) for c in chunks)} chars")
        for c in chunks[: int(args[1]) if len(args) > 1 and args[1].isdigit() else 3]:
            print("-" * 80)
            print(c["text"])


if __name__ == "__main__":
    main()
