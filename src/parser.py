import re
import os
import time
import logging
import requests
from dotenv import load_dotenv
from bs4 import BeautifulSoup, Comment, Tag
from bs4.element import NavigableString
from functools import lru_cache
from urllib.parse import urljoin
from dataclasses import dataclass, field

load_dotenv()
MY_NAME = os.getenv("MY_NAME")
MY_EMAIL = os.getenv("MY_EMAIL")
assert MY_EMAIL is not None and MY_NAME is not None

import warnings
from bs4 import XMLParsedAsHTMLWarning
warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
log = logging.getLogger(__name__)

HIDDEN_RE = re.compile(r"display\s*:\s*none", re.I)
PART_RE = re.compile(r"^part\s+([ivx]+)\b", re.I)
PART_ONLY_RE = re.compile(r"^part\s+([ivx]+)\.?$", re.I)
ITEM_RE = re.compile(r"^item\s+(\d{1,2}(?:\.\d{2}|[a-c])?)\b", re.I)
BULLET_RE = re.compile(r"^[•▪◦]\s*")
YEAR_RE = re.compile(r"^(19|20)\d{2}$")
W_RE = re.compile(r"font-weight\s*:\s*(\w+)")
S_RE = re.compile(r"font-style\s*:\s*(\w+)")
FOOTER_RE = re.compile(r"^(?:.{0,80}\|\s*\d{4}\s+Form\s+(?:10|8)-[KQ]\s*\|\s*\d+\s*|table\s+of\s+contents)$", re.I)
DOC_WRAPPER_RE = re.compile(r"<document>.*?<text>\s*", re.I | re.S)
TAIL_RE = re.compile(r"</text>\s*</document>.*$", re.I | re.S)
PAGENUM_RE = re.compile(r"^(?:page\s+)?-?\s*\d{1,4}\.?\s*-?$", re.I)
ARTICLE_RE = re.compile(r"^article\s+[IVXLC\d]+\b", re.I)
PROSE_REF_RE = re.compile(r"\b(?:of\s+our|in\s+this|of\s+this|see\s+item)\b", re.I)
INVISIBLE_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\xad]")
SECTION_RE = re.compile(r"^(section\s+\d|\d{1,2}(\.\d{1,2})*\.?\s+[A-Z])", re.I)
NUM_RE = re.compile(
    r"^\(?\$?\s*\d{1,3}(,\d{3})+(\.\d+)?\)?%?$"   
    r"|^\(?\$?\s*\d+\.\d+\)?%?$"                 
    r"|^\(?\$?\s*\d+\)?%$"                        
    r"|^\$\s*\d+$"                                
    r"|^\(\d+\)$"                                
)
BLOCK = ["div", "p", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6",
        "section", "center", "blockquote"]

CURRENCY, SUFFIX, DASH = {"$", "€", "£"}, {"%", ")", "%)"}, {"—", "–", "-"}
EXH_NO = re.compile(r"^\d{1,3}(\.\d+)?\**$")

@dataclass
class Block:

    kind: str # heading , para, pagebreak, table, anchor
    text: str = ""
    level: int = 0 # for headings
    rows: list = field(default_factory=list)  # for table


def norm(s: str) -> str:
    s = INVISIBLE_RE.sub("", s)
    return re.sub(r"\s+", " ", s).strip()

# ---------------------------------------------------------------- 
def prepare(html: str) -> BeautifulSoup:
    soup = BeautifulSoup(html, 'lxml')
    for t in soup.find_all(['script', 'style', 'title', 'img', 'noscript']):
        t.decompose()

    for t in soup.find_all(style=HIDDEN_RE):
        if not getattr(t, 'decomposed', False):
            t.decompose()

    for t in soup.find_all(lambda x: ":" in x.name):
        t.unwrap()

    for t in soup.find_all('br'):
        t.replace_with(' ')
    for t in soup.find_all(['div', 'tr', 'li', 'p', 'td', 'th']):
        t.append(" ")

    return soup


def read_toc(soup: BeautifulSoup) -> list:
    toc, part, seen = [], None, set()
    for a in soup.find_all('a', href=True):
        href = a.get('href')
        if href is None or (isinstance(href, str) and not href.startswith("#")):
            continue  
        target = href[1:]
        txt = norm(a.get_text(""))
        if txt.isdigit() and (tr := a.find_parent("tr")):
            txt = norm(tr.get_text(" "))

        if len(txt) > 150:
            continue

        if (m := PART_ONLY_RE.match(txt)) and target not in seen:
            part = m.group(1).upper()
            toc.append((part, None, target))
        elif (m:= ITEM_RE.match(txt)) and target not in seen:
            item = m.group(1).upper()
            toc.append((part, item, target))
        seen.add(target)

    return toc 
        
# ---------------------------------------------------------------- 
@lru_cache(maxsize=None)
def parse_styling(style:str):
    bold = ital = None
    if m:= W_RE.search(style):
        v = m.group(1)
        bold = v in ('bold', 'bolder') or (v.isdigit() and int(v) >= 600)
    if m:= S_RE.search(style):
        ital = (m.group(1) == "italic")

    return bold, ital


def tag_flags(tag, parent_flags):
    bold, ital = parent_flags

    if tag.name in ('b', 'strong'):
        bold = True
    if tag.name in ('i', 'em'):
        ital = True

    b, i = parse_styling(tag.get('style', ""))

    if b is not None:
        bold = b
    if i is not None:
        ital = i

    return bold, ital


def collect_runs(node, inherited=(False, False)):
    runs = []

    for n in node.children:
        if isinstance(n, Comment):
            continue
        if isinstance(n, NavigableString):
            runs.append((str(n), *inherited))
        else:
            runs += collect_runs(n, tag_flags(n, inherited))
    return runs

def classify(text, flags):
    if not flags:
        return 0

    bold, ital, n = all(b for b, _ in flags) , all(i for _, i in flags), len(text)

    if bold and n < 200 and PART_RE.match(text):
        return 1
    if bold and n < 200 and ITEM_RE.match(text):
        return 2
    if bold and ital and n <= 500:
        return 4
    if bold and n <= 150:
        return 3
    if ital and n <= 80:
        return 4 
    return 0

def contract_level(text):
    if len(text) > 120:
        return 0

    if ARTICLE_RE.match(text):
        return 2
    if SECTION_RE.match(text):
        return 3
    if text.isupper() and len(text) < 100:
        return 2
    return 0
    
# ---------------------------------------------------------------- 
def is_num(c):
    return c in DASH or (bool(NUM_RE.match(c)) and not YEAR_RE.match(c))
def cell_text(td: Tag):
    return norm(td.get_text(""))


def split_header(rows):
    h = 0
    while h < len(rows) - 1 and any(rows[h][1:]) and not any(is_num(c) for c in rows[h]):
        h += 1
    hdr = []
    for r in rows[:h]:
        if r not in hdr:
            hdr.append(r)
    header = hdr[-1] if hdr else [""] * len(rows[0])
    caption = [" ".join(c for c in r if c) for r in hdr[:-1]]
    return hdr, header, caption, rows[h:]

def table_grid(table: BeautifulSoup):
    grid = []
    for tr in table.find_all('tr'):
        row = []
        for td in tr.find_all(['th', 'td']):
            colspan = td.get("colspan") or "1"
            if isinstance(colspan, list):
                colspan = colspan[0]

            try:
                span = int(colspan)
            except (ValueError, TypeError):
                span = 1
            row.append(cell_text(td=td))
            row.extend([""] * (span - 1))
        grid.append(row)

    width = max((len(r) for r in grid), default=0)
    return [r + [""] * (width - len(r)) for r in grid]

def is_data_table(rows: list[list]):
    return len(rows) >= 2 and any(len(r) >= 2 and any(is_num(c) for c in r[1:]) for r in rows)

def attach_symbols(grid):
    for row in grid:
        for j, c in enumerate(row):
            if c in CURRENCY:
                k = next((k for k in range(j + 1, len(row)) if row[k]), None)
                if k is not None:
                    row[j] = c + row[k]
                    row[k] = ""
            elif c in SUFFIX:
                k = next((k for k in range(j - 1, -1, -1) if row[k]), None)
                if k is not None:
                    row[k] += c
                    row[j] = ""
    return grid

def table_rows(table) -> list[list]:
    grid = attach_symbols(table_grid(table=table))
    grid = [row for row in grid if any(row)]
    if not grid:
        return []

    keep = [j for j in range(len(grid[0])) if any(r[j] for r in grid)]
    result = [[r[j] for j in keep]for r in grid]
    assert len({len(r) for r in result}) == 1, "table grid is not rectangular"
    return result

def markdown_table(header: list[str], body:list[list[str]]):
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(r) + " |" for r in body]
    return "\n".join(lines)


# ---------------------------------------------------------------- 
class Walker:
    def __init__(self, targets: dict, contract: bool) -> None:
        self.t = targets
        self.buf = []
        self.out = []
        self.contract = contract

    def anchor(self, n, deep=True):
        if not self.t:
            return
        for n in ([n] + n.find_all(True) if deep else [n]):
            v = n.get("id") or n.get("name")
            if v in self.t:
                self.out.append(Block("anchor", v))

    def flush(self):
        if self.buf:
            self.leaf(self.buf)
        self.buf = []

    def walk(self, parent):
        for ch in parent.children:
            if isinstance(ch, Comment): 
                continue
            if isinstance(ch, NavigableString):
                self.buf.append(ch)
                continue

            if ch.name == "hr":
                self.flush()
                self.out.append(Block("pagebreak"))
                continue

            if ch.name == 'table':
                self.flush()
                self.anchor(ch)
                self.table(ch)
                continue

            has_blocks = ch.find(BLOCK + ['table']) is not None
            if ch.name in BLOCK or has_blocks:
                self.flush()
                if has_blocks:
                    self.anchor(ch, deep=False)
                    self.walk(ch)
                    self.flush()
                else:
                    self.leaf([ch])
            else :
                self.buf.append(ch)

    def leaf(self, nodes):
        runs = []
        for node in nodes:
            if isinstance(node, Tag): 
                self.anchor(node)
                runs += collect_runs(node, tag_flags(node, (False, False)))
            else:
                runs.append((str(node), False, False))

        text = norm("".join(t for t, _, _ in runs))
        if not text or FOOTER_RE.match(text):
            return

        if PAGENUM_RE.match(text):
            return
        
        flags = [(b, i) for t, b, i in runs if t.strip() and t.strip() not in("®", "™", "℠", "©")]
        if (lvl := (contract_level(text=text) if self.contract else 0) or classify(text, flags)):
            self.out.append(Block("heading", text, level=lvl))
            return
        if BULLET_RE.match(text):
            text = "- " + BULLET_RE.sub("", text)
        self.out.append(Block("para", text=text))

    def table(self, table):
        rows = table_rows(table=table)
        if not rows:
            return
        if not is_data_table(rows=rows):
            for r in rows:
                text = " ".join(c for c in r if c)
                if not text or FOOTER_RE.match(text) or text.lower().startswith("table of contents"):
                    continue
                self.out.append(Block("para", text=text))
            return

        _, header, caption, body = split_header(rows)
        text = "\n".join(caption + [markdown_table(header=header, body=body)])
        self.out.append(Block("table", text=text, rows=rows))

# ---------------------------------------------------------------- 
def _split_by_headings(blocks: list[Block]):
    sections = {}
    curr_part = None
    curr = None

    for b in blocks: 
        if b.kind in ("heading", "para") and len(b.text) < 120:
            txt = b.text
            if txt.upper() == "SIGNATURES":
                curr = None
                continue

            if (m := PART_RE.match(txt)) and not PROSE_REF_RE.search(txt):
                curr_part = m.group(1).upper()
                curr = None
                txt = norm(txt[m.end():].lstrip(".:-—– "))
                if not txt:
                    continue

            if (m := ITEM_RE.match(txt)) and not PROSE_REF_RE.search(txt):
                item = m.group(1).upper()
                curr = (curr_part, item)
                sections[curr] = [Block("heading", txt, level=2)]
                continue
        if curr is not None:
            sections[curr].append(b)

    return {k: v for k, v in sections.items() if any(b.kind != "heading" for b in v)}

def merge_pages(blocks: list[Block]):
    out, pb = [], False
    for b in blocks:
        if b.kind == "pagebreak":
            pb = True
            continue
        if (pb and b.kind == 'para' and out and out[-1].kind == "para" and b.text[:1].islower() and not out[-1].text.rstrip().endswith((".", ":", ";", "?", "!", '"'))):
            out[-1].text += " " + b.text
        else:
            out.append(b)

        pb = False
    return out


def parse_filing(html: str):
    soup = prepare(html)
    toc = read_toc(soup)
    if any(i and p is None for p, i, _ in toc):   # unknown Part: ToC path is unsafe
            log.info("toc has items without a Part; using heading split")
            toc = []
    targets = {}
    for p, i, t in toc:
        targets.setdefault(t, (p, i))

    w = Walker(targets=targets, contract=False)
    w.walk(soup.body or soup)
    w.flush()
    blocks = merge_pages(w.out)

    if not targets:
        return _split_by_headings(blocks)
    
    sections = {}
    curr = None
    for b in blocks:
        if b.kind == 'anchor':
            p, i = targets[b.text]
            curr = (p, i) if i else None
            if curr:
                sections.setdefault(curr, [])
        elif b.kind in ("heading", "para") and b.text.upper() == "SIGNATURES":
            curr = None

        elif curr:
            sections[curr].append(b)
    return sections or _split_by_headings(blocks)

# ---------------------------------------------------------------- 
def build_base_url(filing):
    acc = filing.accession_no.replace("-", "")
    return f"https://www.sec.gov/Archives/edgar/data/{int(filing.cik)}/{acc}/"

def exhibit_tables(soup: BeautifulSoup)->list:
    found = []

    for table in soup.find_all("table"):
        head = " ".join(r.get_text(" ", strip=True).lower() for r in table.find_all("tr", limit=3))
        if "exhibit" in head and "description" in head:
            found.append(table)

    return found

def strip_sec_wrapper(html: str)->str:
    html = DOC_WRAPPER_RE.sub("", html, count=1)
    return TAIL_RE.sub("", html, count=1)


def extract_exhibits(soup: BeautifulSoup, base_url):
    out = []
    seen_refs = set()
    for table in exhibit_tables(soup=soup):
        for tr in table.find_all("tr"):
            tds = tr.find_all("td")
            if not tds:
                continue

            a = tr.find("a", href=True)
            if not a or a["href"].startswith("#"):
                continue

            no = norm(tds[0].get_text(""))
            if not EXH_NO.match(no):
                continue

            ref = no.rstrip("*")


            if ref in seen_refs:
                continue

            absolute_url = urljoin(base_url, a['href'])
            if not absolute_url.lower().split('?')[0].endswith((".htm", ".html")):
                continue

            seen_refs.add(ref)

            out.append({
                "exhibit_reference": ref,
                "agreement_name": norm(a.get_text()),
                "url": absolute_url,
            })

    return out

def get_exhibits_block(html_content):
    soup = prepare(strip_sec_wrapper(html=html_content))
    w = Walker(targets={}, contract=True)
    target_node = soup.body if soup.body else soup
    w.walk(target_node)
    w.flush()
    out = merge_pages(w.out)
    return out

def fetch_and_parse(url, session):
    try:
        time.sleep(0.15)
        response = session.get(url=url, timeout=30.0)
        response.raise_for_status()
        exhibit_html = response.text
    except requests.RequestException as e :
        log.warning("fetch failed %s: %s", url, e)
        return
    return get_exhibits_block(exhibit_html)


def process_exhibits(html_content: str, base_url: str)-> list:
    soup = BeautifulSoup(html_content, "lxml")
    exhibits_metadata = extract_exhibits(soup, base_url=base_url)
    INCLUDE = {"2", "3", "4", "10"}
    exhibits_metadata = [ex for ex in exhibits_metadata if ex["exhibit_reference"].split(".")[0] in INCLUDE]
    agreement_blocks = []
    with requests.Session() as session:
        session.headers.update({
            "User-Agent": f"{MY_NAME} {MY_EMAIL}"
        })
        cache = {}
        for ex in exhibits_metadata:
            url = ex['url']
            if url not in cache:
                cache[url] = fetch_and_parse(url, session=session)
            blocks = cache[url]
            if not blocks:
                continue
            agreement_blocks.append({**ex, "blocks": blocks})

    return agreement_blocks

def section_markdown(blocks: list[Block]):
    return "\n\n".join(("#" * b.level + " " + b.text) if b.kind == "heading" else b.text for b in blocks)


if __name__ == "__main__":
    secs = parse_filing(open('filing.html', encoding="utf-8").read())
