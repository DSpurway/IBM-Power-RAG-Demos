"""
Section-aware chunker for IBM Power software Sales Manual pages.

Software manuals have no feature codes.  Their sections are:
  Product life cycle dates  one chunk, Markdown table, direct lookup (no LLM)
  Program number            SKIPPED (just a bullet restating the PID)
  Abstract                  paragraph-split under the size cap
  Description               split at bold sub-headings, then by size
  Operating environment     one chunk per sub-heading (Hardware/Software requirements, ...)
  Planning information      one chunk per sub-heading (Customer responsibilities, Limitations, ...)
  Publications              low priority, split by size
  Trademarks / Terms of use SKIPPED

Each manual can cover several Program Numbers (pids from the index / the json).  Every PID gets its own
collection (rag_software_<pid>), and the full set of chunks is duplicated into every PID's collection so
that a question about any one of them reaches the right content.

chunk_software_manual(page, pid, catalogue=None) -> list of chunk dicts ready for /api/ingest-chunks.
The caller iterates over page["pids"] and calls once per PID.
catalogue is the dict loaded from software_programs.json (optional; used for per-PID display names).
"""
import hashlib
import json
import pathlib
import re
from datetime import datetime

_HERE = pathlib.Path(__file__).resolve().parent
_CATALOGUE_PATH = _HERE / "corpus" / "software" / "software_programs.json"
_catalogue_cache = None


def _load_catalogue() -> dict:
    global _catalogue_cache
    if _catalogue_cache is None:
        try:
            _catalogue_cache = json.loads(_CATALOGUE_PATH.read_text(encoding="utf-8"))
        except Exception:
            _catalogue_cache = {}
    return _catalogue_cache

VERSION = "1.0.0"
MAX_CHARS = 1500

# Top-level sections to skip entirely
SKIP_TOP = {"trademarks", "program number"}
SKIP_TITLES = {"section 508 of the us rehabilitation act", "terms of use"}

PRIORITY = {
    "product life cycle dates": "critical",
    "abstract": "high",
    "description": "medium",
    "operating environment": "high",
    "planning information": "medium",
    "publications": "low",
}

_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], 1)}
_DATE = re.compile(r"\b(\d{1,2})\s+(" + "|".join(_MONTHS) + r")\s+(\d{4})\b", re.IGNORECASE)
_BOLD = re.compile(r"^\*\*(.+)\*\*$")


def _iso_dates(text: str) -> str:
    return _DATE.sub(lambda m: f"{m.group(3)}-{_MONTHS[m.group(2).lower()]:02d}-{int(m.group(1)):02d}", text)


def _fit(block: str, cap: int) -> list:
    if len(block) <= cap:
        return [block]
    lines = block.split("\n")
    if lines[0].startswith("|") and len(lines) > 2:
        head, pieces, cur = lines[:2], [], lines[:2]
        for r in lines[2:]:
            if len(cur) > 2 and len("\n".join(cur + [r])) > cap:
                pieces.append("\n".join(cur)); cur = list(head)
            cur.append(r)
        pieces.append("\n".join(cur))
        return pieces
    pieces, cur = [], ""
    for ln in lines:
        for seg in _segments(ln, cap):
            if cur and len(cur) + 1 + len(seg) > cap:
                pieces.append(cur); cur = seg
            else:
                cur = f"{cur}\n{seg}" if cur else seg
    if cur:
        pieces.append(cur)
    return pieces


def _segments(line: str, cap: int) -> list:
    if len(line) <= cap:
        return [line]
    out, cur = [], ""
    for sent in re.split(r"(?<=[.!?])\s+", line):
        for piece in ([sent] if len(sent) <= cap else _wordwrap(sent, cap)):
            if cur and len(cur) + 1 + len(piece) > cap:
                out.append(cur); cur = piece
            else:
                cur = f"{cur} {piece}" if cur else piece
    if cur:
        out.append(cur)
    return out


def _wordwrap(s: str, cap: int) -> list:
    out, cur = [], ""
    for w in s.split(" "):
        if cur and len(cur) + 1 + len(w) > cap:
            out.append(cur); cur = w
        else:
            cur = f"{cur} {w}" if cur else w
    if cur:
        out.append(cur)
    return out


def _blocks(text: str) -> list:
    blocks = []
    for b in (b.strip() for b in text.split("\n\n")):
        if not b:
            continue
        if blocks and blocks[-1].endswith(":") and "\n" not in blocks[-1] and not b.startswith("|"):
            blocks[-1] = f"{blocks[-1]}\n{b}"
        else:
            blocks.append(b)
    return blocks


def split_text(text: str, cap: int = MAX_CHARS) -> list:
    out, cur = [], ""
    for block in _blocks(text):
        for p in _fit(block, cap):
            if cur and len(cur) + 2 + len(p) > cap:
                out.append(cur); cur = ""
            cur = f"{cur}\n\n{p}" if cur else p
    if cur.strip():
        out.append(cur)
    return out


def sub_blocks(text: str) -> list:
    res, head, buf = [], None, []
    for b in text.split("\n\n"):
        m = _BOLD.match(b.strip())
        if m:
            if "".join(buf).strip():
                res.append((head, "\n\n".join(buf)))
            head, buf = m.group(1).strip(), []
        else:
            buf.append(b)
    if "".join(buf).strip():
        res.append((head, "\n\n".join(buf)))
    return res


def software_collection(pid: str) -> str:
    """rag_software_5765_sc2  (lowercase, hyphens -> underscores)"""
    return "rag_software_" + pid.lower().replace("-", "_")


def chunk_software_manual(page: dict, pid: str, catalogue: dict = None) -> list:
    """
    Produce chunks for one PID from a software Sales Manual page dict.
    pid must be in page["pids"].  Returns a list of chunk dicts.
    catalogue: dict from software_programs.json; loaded automatically if None.
    """
    alltext = " ".join(n["text"] for top in page["tree"] for n in _walk(top))
    if catalogue is None:
        catalogue = _load_catalogue()
    pid_name = _pid_name(page, pid, catalogue)
    collection = software_collection(pid)
    common = {
        "content_hash": hashlib.sha256(alltext.encode("utf-8")).hexdigest(),
        "content_length": len(alltext),
        "ingestion_timestamp": datetime.utcnow().isoformat() + "Z",
        "chunker_version": VERSION,
        "published": page.get("published"),
        "doc_type": "software_sales_manual",
        "product_id": pid,
        "product_name": pid_name,
        "collection": collection,
        "source": page.get("url", ""),
        "applies_to": f"Applies to: {pid_name} ({pid})",
    }

    def base(section_type, path, priority, qtype, strategy, **extra):
        return {"section_type": section_type, "section_path": " > ".join(path),
                "section_title": path[-1], "server_name": page.get("page_title", pid),
                "priority": priority, "query_type": qtype, "chunk_strategy": strategy,
                **extra, **common}

    chunks = []

    def emit(node, path):
        top = path[0].lower()
        t = node["title"].lower()
        if top in SKIP_TOP or t in SKIP_TOP or t in SKIP_TITLES:
            return
        if top == "product life cycle dates":
            table_text = "Product life cycle dates\n" + _iso_dates(node["text"])
            # Prepend a human-readable applies-to line above the table
            header = common["applies_to"]
            chunks.append({"text": f"{header}\n\n{table_text}", "metadata": base(
                "lifecycle_table", path, "critical", "direct_lookup",
                "preserve_table_structure")})
            return
        # For all other content sections, split by bold sub-headings then by size
        for head, body in sub_blocks(node["text"]):
            p = path + ((head,) if head else ())
            parts = split_text(body)
            for i, part in enumerate(parts):
                prefix = f"{common['applies_to']}\n\n{' > '.join(p)}"
                chunks.append({"text": f"{prefix}\n\n{part}", "metadata": base(
                    "content_section", p, PRIORITY.get(top, "low"), "full_rag",
                    "keep_intact" if len(parts) == 1 else "section_split",
                    part_index=i, total_parts=len(parts))})
        for c in node["children"]:
            emit(c, path + (c["title"],))

    for top in page["tree"]:
        emit(top, (top["title"],))

    return chunks


def _walk(node):
    yield node
    for c in node.get("children", []):
        yield from _walk(c)


def _pid_name(page: dict, pid: str, catalogue: dict) -> str:
    """Best display name for this PID.
    Priority: 1) catalogue shortname  2) 'Program number' section bullet  3) page title (single-PID)  4) bare PID.
    """
    # 1. Catalogue has authoritative names per PID (name is cleaner than shortname)
    entry = catalogue.get(pid)
    if entry:
        name = (entry.get("name") or entry.get("shortname") or "").strip()
        if name:
            return name

    # 2. Parse the "Program number" section: "- IBM PowerHA SystemMirror Standard edition 7.2.8 (5765-H39)"
    for top in page.get("tree", []):
        if top.get("title", "").lower() == "program number":
            for line in top.get("text", "").splitlines():
                line = line.strip().lstrip("- ").strip()
                m = re.search(r"\(" + re.escape(pid) + r"\)", line)
                if m:
                    name = line[:m.start()].strip().rstrip("(").strip()
                    if name:
                        return name
            break

    # 3. Page title if it names exactly one PID
    pids = page.get("pids", [])
    if len(pids) == 1:
        title = page.get("page_title", "")
        if title.startswith(pid):
            rest = title[len(pid):].strip()
            return rest if rest else pid

    # 4. Fallback
    return pid
