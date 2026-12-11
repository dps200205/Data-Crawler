"""Persistent project catalog. All paths stored for local assets are project-relative."""
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from pathlib import Path
from urllib.parse import urlsplit


SCHEMA = """
CREATE TABLE IF NOT EXISTS rounds(
 id INTEGER PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP, brief TEXT NOT NULL,
 sites TEXT NOT NULL, criteria TEXT NOT NULL, refs TEXT NOT NULL, parents TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS items(
 id INTEGER PRIMARY KEY, site TEXT NOT NULL, remote_id TEXT NOT NULL, url TEXT NOT NULL,
 thumb TEXT, source TEXT NOT NULL, artist TEXT, title TEXT, caption TEXT, width INTEGER,
 height INTEGER, path TEXT, digest TEXT, UNIQUE(site,url));
CREATE TABLE IF NOT EXISTS hits(
 round_id INTEGER REFERENCES rounds, item_id INTEGER REFERENCES items,
 decision TEXT DEFAULT 'candidate', reason TEXT DEFAULT '', category TEXT DEFAULT '',
 score REAL, PRIMARY KEY(round_id,item_id));
CREATE TABLE IF NOT EXISTS events(
 id INTEGER PRIMARY KEY, round_id INTEGER REFERENCES rounds, action TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS projects(
 round_id INTEGER REFERENCES rounds, code TEXT, artist TEXT, title TEXT, url TEXT,
 PRIMARY KEY(round_id,code));
CREATE TABLE IF NOT EXISTS presentation(
 round_id INTEGER, item_id INTEGER, frame_index INTEGER, position INTEGER,
 PRIMARY KEY(round_id,item_id),
 FOREIGN KEY(round_id,item_id) REFERENCES hits(round_id,item_id));
"""


def atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmpname = tmp.name
        try:
            tmp.write(data)
            tmp.flush()
        except BaseException:
            tmp.close()
            os.unlink(tmpname)
            raise
    try:
        os.replace(tmpname, path)
    finally:
        Path(tmpname).unlink(missing_ok=True)


def open_project(root, create=False):
    state = root / '.design-refs' / 'catalog.sqlite3'
    if not create and not state.is_file():
        raise ValueError('Project not found. Start a round in this project folder.')
    state.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(state, timeout=60)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    version = db.execute('PRAGMA user_version').fetchone()[0]
    if version not in (0, 1):
        raise ValueError(f'Unsupported catalog version: {version}')
    db.executescript(SCHEMA)
    db.execute('PRAGMA user_version=1')
    return db


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def clean(text, length=55):
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', ' ', str(text))
    text = ' '.join(text.split())[:length].strip(' .') or '未分类'
    if text.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}:
        text = '_' + text
    return text


def record_event(db, rid, action, detail):
    db.execute('INSERT INTO events(round_id,action,detail) VALUES(?,?,?)',
               (rid, action, json.dumps(detail, ensure_ascii=False)))


def lookup_round(db, rid):
    row = db.execute('SELECT * FROM rounds WHERE id=?', (rid,)).fetchone() if rid else db.execute('SELECT * FROM rounds ORDER BY id DESC LIMIT 1').fetchone()
    if not row:
        raise ValueError('Unknown round')
    return row


def check_site(row, site):
    if site not in json.loads(row['sites']):
        raise ValueError(f"{site} is outside round {row['id']} scope")


def add_rows(db, row, records):
    ids = []
    for it in records:
        check_site(row, it['site'])
        # CDN timestamps may change for the same ArtStation asset. Pinterest IDs
        # on public Ideas pages can be opaque, so also compare CDN URLs.
        existing = db.execute('SELECT id,url,source FROM items WHERE site=? AND (remote_id=? OR url=?) ORDER BY id LIMIT 1',
                              (it['site'], it['remote_id'], it['url'])).fetchone()
        if existing:
            iid = existing['id']
            # A verified single Pin can improve an Ideas-page attribution for
            # exactly the same image. Preserve IDs, reviews and original bytes.
            if it['site']=='pinterest' and it['url']==existing['url'] and urlsplit(it['source']).path.startswith('/pin/'):
                db.execute("""UPDATE items SET source=?,remote_id=?,
                    title=COALESCE(NULLIF(?,''),title),caption=COALESCE(NULLIF(?,''),caption) WHERE id=?""",
                    (it['source'],it['remote_id'],it.get('title'),it.get('caption'),iid))
        else:
            cols = ('site','remote_id','url','thumb','source','artist','title','caption','width','height')
            iid = db.execute('INSERT INTO items('+','.join(cols)+') VALUES('+','.join('?' for _ in cols)+')',
                             [it.get(c) for c in cols]).lastrowid
        db.execute('INSERT OR IGNORE INTO hits(round_id,item_id) VALUES(?,?)', (row['id'], iid))
        ids.append(iid)
    return list(dict.fromkeys(ids))


def hit(db, rid, iid):
    result = db.execute('SELECT i.*,h.* FROM hits h JOIN items i ON i.id=h.item_id WHERE h.round_id=? AND i.id=?',
                        (rid, iid)).fetchone()
    if not result:
        raise ValueError(f'Image #{iid} is not a candidate in round {rid}')
    return result


def sha(data):
    return hashlib.sha256(data).hexdigest()

