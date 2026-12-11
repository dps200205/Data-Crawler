"""Conservative extraction from public Huaban pages; never synthesize image URLs."""
import json
import re
import html
from html.parser import HTMLParser
from urllib.parse import quote_plus, urljoin, urlsplit

import sources


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts, self.current, self.meta, self.links = [], None, {}, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'script':
            self.current = []
        if tag == 'meta':
            self.meta[a.get('property') or a.get('name')] = a.get('content', '')
        if tag == 'link' and a.get('rel') == 'canonical':
            self.meta['canonical'] = a.get('href', '')
        if tag == 'a' and a.get('href'):
            self.links.append(a['href'])

    def handle_data(self, data):
        if self.current is not None:
            self.current.append(data)

    def handle_endtag(self, tag):
        if tag == 'script' and self.current is not None:
            self.scripts.append(''.join(self.current))
            self.current = None


def target(url):
    if sources.site_of(url) != 'huaban':
        raise ValueError('Huaban URL required')
    path = urlsplit(url).path.strip('/')
    match = re.fullmatch(r'(pins|boards)/(\d+)', path)
    if match:
        return match[1], match[2]
    if path == 'search' and urlsplit(url).query:
        return 'search', ''
    raise ValueError('Use a public Huaban /pins/ID, /boards/ID or /search?q=... URL')


def _image(value):
    if isinstance(value, dict):
        value = value.get('url') or value.get('src') or value.get('image_url')
    if isinstance(value, str):
        value = 'https:' + value if value.startswith('//') else value
        try:
            return value if sources.media_ok('huaban', value) else None
        except ValueError:
            pass
    return None


def parse_page(url, text):
    kind, ident = target(url)
    page = Page()
    page.feed(text)
    canonical = urljoin(url, page.meta.get('canonical') or url)
    if sources.site_of(canonical) != 'huaban' or target(canonical) != (kind, ident):
        raise ValueError('Huaban page redirected outside the requested scope')
    records = {}
    declared = []
    readable = html.unescape(text).replace('\\/', '/')
    for candidate in re.findall(r'https://[^\s<>"\x27\\]+', readable):
        image = _image(candidate)
        if image:
            declared.append(image)

    def file_urls(file):
        key = file.get('key')
        if not isinstance(key,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{16,160}',key):
            return []
        # Correlate the file key only with URLs actually declared by this page.
        # A bare key alone is insufficient; do not manufacture CDN URLs.
        matches=[u for u in declared if urlsplit(u).path.rsplit('/',1)[-1] == key or
                 urlsplit(u).path.rsplit('/',1)[-1].startswith(key+'_')]
        def size(u):
            path=urlsplit(u).path.rsplit('/',1)[-1]
            if path==key and not urlsplit(u).query:
                return float('inf')
            m=re.search(r'_(?:fw|fwclip)(\d+)',path)
            return int(m[1]) if m else 0
        return sorted(set(matches),key=size)

    def walk(node, board_scope=False):
        if isinstance(node, list):
            for child in node:
                walk(child, board_scope)
        elif isinstance(node, dict):
            # Board scope requires either an explicit matching board_id or its pins list.
            bid = str(node.get('board_id') or '')
            scoped = board_scope or kind != 'boards' or bid == ident
            pid = str(node.get('pin_id') or '')
            f = node.get('file') if isinstance(node.get('file'), dict) else {}
            variants = file_urls(f)
            image = next((v for v in (_image(node.get('original')), _image(node.get('image_url')),
                _image(node.get('image')), _image(f), variants[-1] if variants else None) if v), None)
            if pid.isdigit() and image and scoped and (kind != 'pins' or pid == ident):
                caption = str(node.get('raw_text') or node.get('description') or '')
                records[pid] = dict(site='huaban', remote_id=pid, source='https://huaban.com/pins/'+pid,
                    url=image, thumb=_image(node.get('thumbnail')) or _image(node.get('thumb')) or (variants[0] if variants else image),
                    artist='', title=str(node.get('title') or ''), caption=caption,
                    width=f.get('width'), height=f.get('height'))
            for key, child in node.items():
                # Do not treat recommendations embedded in a board as board members.
                child_scope = scoped if key in ('pins', 'pin', 'items', 'data') else False
                walk(child, child_scope)

    decoder = json.JSONDecoder()
    for script in page.scripts:
        candidates = [script.strip()]
        # JSON assignments only. Do not execute script text or challenges.
        candidates += [script[m.end():].lstrip() for m in re.finditer(r'(?:window\.)?(?:app\.page|__INITIAL_STATE__|__NEXT_DATA__)\s*=\s*', script)]
        for candidate in candidates:
            try:
                state, _ = decoder.raw_decode(candidate)
                walk(state)
            except (ValueError, TypeError):
                continue
    if kind == 'pins' and ident not in records:
        image = _image(page.meta.get('og:image'))
        if image:
            records[ident] = dict(site='huaban', remote_id=ident, source=canonical, url=image, thumb=image,
                artist='', title=page.meta.get('og:title', ''), caption=page.meta.get('og:description', ''),
                width=None, height=None)
    related = []
    for href in page.links:
        link = urljoin(url, href)
        try:
            typ, _ = target(link)
            if typ in ('pins', 'boards') and link.rstrip('/') != canonical.rstrip('/'):
                related.append(link)
        except ValueError:
            pass
    return list(records.values()), list(dict.fromkeys(related))[:24]


def collect(url, render=False, steps=3):
    target(url)
    if render:
        from public_browser import huaban_page
        rows, related = huaban_page(url, steps)
    else:
        text = sources.request(url).decode('utf8', 'replace')
        rows, related = parse_page(url, text)
    if not rows:
        raise ValueError('No verifiable public Huaban images. The page may require rendering/login or may be blocked; use a normal browser and verified import. Do not retry in a loop.')
    return rows, related


def search_urls(query):
    # As with Pinterest, the index discovers links; only Huaban supplies the images.
    text = sources.request('https://search.brave.com/search?q=' + quote_plus('site:huaban.com/pins/ ' + query)).decode('utf8', 'replace')
    return list(dict.fromkeys('https://huaban.com/pins/'+pid for pid in re.findall(r'huaban\.com/pins/(\d+)', text)))
