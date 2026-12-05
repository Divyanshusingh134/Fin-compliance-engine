import re
from parser import Block, is_num, markdown_table

SENTENCE_SPLIT_RE = re.compile(r"(?<=[!.?])\s+")
class Chunker:
    def __init__(self, blocks:list[Block], max_words = 350):
        self.chunks = []
        self.cur = []
        self.n = 0
        self.path = {}
        self.blocks = blocks
        self.max_words = max_words

    def heading_path(self) ->str:
        return " > ".join(self.path[k] for k in sorted(self.path))

    def flush(self):
        if self.cur:
            self.chunks.append({
                "type": "text",
                "heading_path": self.heading_path(),
                "text": self._with_prefix("\n\n".join(self.cur)),
            })
        self.cur = []
        self.n = 0

    def _with_prefix(self, body: str):
        prefix = self.heading_path()
        return f"{prefix}\n{body}" if prefix else body

    def _add_paragraph(self, text: str):
        w = len(text.split())
        if w <= self.max_words:
            if self.n + w > self.max_words:
                self.flush()
            self.cur.append(text)
            self.n += w
            return

        self.flush()
        sentences = []
        for sent in SENTENCE_SPLIT_RE.split(text):
            s_words =sent.split()

            if len(s_words) <= self.max_words:
                sentences.append(sent)
            else:
                for i in range(0, len(s_words), self.max_words):
                    sentences.append(" ".join(s_words[i : i + self.max_words]))

        for sent in sentences:
            w = len(sent.split())
            if self.n + w > self.max_words:
                self.flush()

            self.cur.append(sent)
            self.n += w
        self.flush()

    def _add_table(self, b: Block):
        self.flush()
        if not b.rows or len(b.text.split()) <= self.max_words:
            self.chunks.append({
                "type": "table",
                "heading_path": self.heading_path(),
                "text": self._with_prefix(b.text),
                "rows": b.rows
            })
            return 

        h = 0
        while h < len(b.rows) - 1 and any(b.rows[h][1:]) and not any(is_num(c) for c in b.rows[h]):
            h += 1

        hdr = []
        for r in b.rows[:h]:
            if r not in hdr:
                hdr.append(r)

        header = hdr[-1] if hdr else [""] * len(b.rows[0])
        caption = [" ".join(c for c in r if c) for r in hdr[:-1]]
        body = b.rows[h:]

        header_words = sum(len(c.split()) for c in header) + sum(len(c.split()) for c in caption)
        cur_rows = []
        cur_words = header_words

        for r in body:
            row_words = sum(len(c.split()) for c in r)

            if cur_rows and cur_words + row_words > self.max_words:
                tbl_text = "\n".join(caption + [markdown_table(header=header, body=cur_rows)])
                self.chunks.append({
                    "type": "table",
                    "heading_path": self.heading_path(),
                    "text": self._with_prefix(tbl_text),
                    "rows": hdr + cur_rows
                })
                cur_rows = []
                cur_words = header_words
            cur_rows.append(r)
            cur_words += row_words

        if cur_rows:
            tbl_text = "\n".join(caption + [markdown_table(header=header, body=cur_rows)])
            self.chunks.append({
                "type": "table",
                "heading_path": self.heading_path(),
                "text": self._with_prefix(tbl_text),
                "rows": hdr + cur_rows
            })
 
    def walk(self):
        for b in self.blocks:
            if b.kind == "heading":
                if b.level <= 3:
                    self.flush()

                self.path[b.level] = b.text
                for k in [k for k in self.path if k > b.level]: del self.path[k]
            elif b.kind == "table":
                self._add_table(b=b)
            else:
                self._add_paragraph(b.text)
        
        self.flush()
        return self.chunks

        
