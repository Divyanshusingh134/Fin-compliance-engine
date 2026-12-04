import re
from parser import Block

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
            self.chunks.append({"type": "text", "heading_path": self.heading_path(), "text": self.heading_path() + "\n" + "\n\n".join(self.cur)})
        self.cur = []
        self.n = 0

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


    def walk(self):

        for b in self.blocks:
            if b.kind == "heading":
                if b.level <= 3:
                    self.flush()

                self.path[b.level] = b.text
                for k in [k for k in self.path if k > b.level]: del self.path[k]
            elif b.kind == "table":
                self.flush()
                self.chunks.append({"type": "table", "heading_path": self.heading_path(), "text": self.heading_path() + "\n" + b.text, "rows": b.rows})
                
            else:
                self._add_paragraph(b.text)
        
        self.flush()
        return self.chunks

        
