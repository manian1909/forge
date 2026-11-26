"""Everything a research job has come across, one SQLite file per job, so nothing found is ever dropped.

"Have I seen this?" is an index lookup, never a scan: the address is the primary key, a paper's title is a unique key
(the same paper from arXiv, Semantic Scholar and OpenAlex is one row) and the page print has an index. That stays
instant at 100,000 rows. Ranking against the topic is SQLite's own full-text search (FTS5, bm25): no model.
"""

import re
import sqlite3
from pathlib import Path

STOP = set("a an the of for and or to in on with by from is are be that this it its as at into via using use used based "
           "their which what how they them does doing do can will would should about between other than more most such".split())


def title_key(title):
    t = re.sub(r"[^a-z0-9]", "", (title or "").lower())
    return t[:120] if len(t) >= 12 else None        # "Home", "GitHub": too short to say two rows are one paper


def match_query(text):
    """An FTS5 query that matches any of the topic's words (quoted, so no word is read as an operator)."""
    words = dict.fromkeys(w for w in re.findall(r"[a-z0-9]{3,}", text.lower()) if w not in STOP)
    return " OR ".join(f'"{w}"' for w in list(words)[:60])


class Catalog:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS items(key TEXT PRIMARY KEY, tkey TEXT UNIQUE, fp TEXT, topic TEXT, kind TEXT,
                url TEXT, title TEXT, body TEXT, who TEXT, year TEXT, oa TEXT, source TEXT, status TEXT DEFAULT 'new');
            CREATE INDEX IF NOT EXISTS items_fp ON items(fp);
            CREATE INDEX IF NOT EXISTS items_topic ON items(topic, status);
            CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(key UNINDEXED, title, body);""")

    def add(self, key, topic, kind, url, title="", body="", who="", year="", oa="", source=""):
        """True when it is new; a known address, or a known paper title under another address, is ignored."""
        cur = self.db.execute("INSERT OR IGNORE INTO items(key, tkey, topic, kind, url, title, body, who, year, oa, source) "
                              "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                              (key, title_key(title) if kind == "paper" else None, topic, kind, url, title or "", body or "",
                               who or "", str(year or ""), oa or "", source))
        if cur.rowcount:
            self.db.execute("INSERT INTO fts(key, title, body) VALUES (?,?,?)", (key, title or "", body or ""))
        self.db.commit()
        return bool(cur.rowcount)

    def has(self, key):
        return self.db.execute("SELECT 1 FROM items WHERE key = ?", (key,)).fetchone() is not None

    def copy_of(self, key, fp):
        """Records this row's page print; True when another row already has the same one (the same page elsewhere)."""
        dup = self.db.execute("SELECT 1 FROM items WHERE fp = ? AND key != ?", (fp, key)).fetchone() is not None
        self.db.execute("UPDATE items SET fp = ? WHERE key = ?", (fp, key))
        self.db.commit()
        return dup

    def mark(self, key, status, **fields):
        sets = ", ".join(f"{k} = ?" for k in ["status", *fields])
        self.db.execute(f"UPDATE items SET {sets} WHERE key = ?", (status, *fields.values(), key))
        self.db.commit()

    def get(self, key):
        cur = self.db.execute("SELECT * FROM items WHERE key = ?", (key,))
        row = cur.fetchone()
        return dict(zip([d[0] for d in cur.description], row)) if row else None

    def ranked(self, topic, about, statuses=("new",), limit=10):
        """Rows of this topic in these states, best match to ``about`` first; rows that match none of its words come after."""
        marks = ",".join("?" * len(statuses))
        cols = "i.key, i.kind, i.url, i.title, i.body, i.who, i.year, i.oa, i.status, i.source"
        q = match_query(about)
        hits = self.db.execute(f"SELECT {cols} FROM fts JOIN items i ON i.key = fts.key WHERE fts MATCH ? AND i.topic = ? "
                               f"AND i.status IN ({marks}) ORDER BY bm25(fts) LIMIT ?", (q, topic, *statuses, limit)).fetchall() if q else []
        if len(hits) < limit:
            have = {h[0] for h in hits}
            rest = self.db.execute(f"SELECT {cols} FROM items i WHERE i.topic = ? AND i.status IN ({marks}) LIMIT ?",
                                   (topic, *statuses, limit + len(have))).fetchall()
            hits += [h for h in rest if h[0] not in have][:limit - len(hits)]
        names = ["key", "kind", "url", "title", "body", "who", "year", "oa", "status", "source"]
        return [dict(zip(names, h)) for h in hits]

    def counts(self, topic=None):
        rows = self.db.execute("SELECT status, COUNT(*) FROM items" + (" WHERE topic = ?" if topic else "") + " GROUP BY status",
                               (topic,) if topic else ()).fetchall()
        return dict(rows)


def _selftest():
    c = Catalog(":memory:")
    assert c.add("arxiv:1", "T", "paper", "https://arxiv.org/abs/1", "Attention Is All You Need", "transformer attention")
    assert not c.add("doi:x", "T", "paper", "https://doi.org/x", "Attention is all you need!", "same paper, other source")
    assert not c.add("arxiv:1", "T", "web", "u", "other title")
    assert c.add("w1", "T", "web", "https://w.org/1", "Cooking pasta", "boil water")
    assert [r["key"] for r in c.ranked("T", "attention transformer models", limit=5)] == ["arxiv:1", "w1"]
    assert not c.copy_of("w1", "p") and c.copy_of("arxiv:1", "p")


if __name__ == "__main__":
    _selftest()
    print("ok")
