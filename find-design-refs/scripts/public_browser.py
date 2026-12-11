"""Optional rendering for public collections and client-rendered artwork pages."""
import re
from contextlib import contextmanager
from urllib.parse import urlsplit, urlencode

from sources import ART_BASE, site_of, media_ok
from network import check_cooldown, http_error


@contextmanager
def page_at(url, listener=None):
    from playwright.sync_api import sync_playwright
    site_of(url)
    check_cooldown(url)
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except Exception:
            browser = p.chromium.launch(channel='msedge',headless=True)
        try:
            page = browser.new_page()
            if listener:
                page.on('response',listener)
            response = page.goto(url,wait_until='domcontentloaded',timeout=45000)
            if response and response.status >= 400:
                raise http_error(response.url,response.status,response.headers)
            page.wait_for_timeout(1400)
            yield page
        finally:
            browser.close()


def search_pages(query, start, count, steps):
    url=ART_BASE+'/search?'+urlencode({'sort_by':'relevance','query':query})
    seen={}
    def capture(response):
        if 'search/projects.json' not in response.url or response.request.method!='POST' or not response.ok:
            return
        try:
            payload=response.request.post_data_json or {}
            if payload.get('query')==query and payload.get('page'):
                seen[int(payload['page'])]=response.json()
        except (TypeError,ValueError,RuntimeError):
            return
    with page_at(url,capture) as page:
        for _ in range(steps):
            if all(n in seen for n in range(start,start+count)):
                break
            page.mouse.wheel(0,12000)
            page.wait_for_timeout(1200)
    return seen


def collection(url, steps):
    site = site_of(url)
    sel = ('main a[href*="/artwork/"], main a[href*="/projects/"], a.gallery-grid-link' if site=='artstation'
           else '[data-test-id="board-feed"] a[href*="/pin/"], [data-test-id="board-pins-grid"] a[href*="/pin/"]')
    links = {}
    with page_at(url) as page:
        idle = 0
        for _ in range(steps):
            found = page.locator(sel).evaluate_all("els=>els.map(e=>[e.href,(e.innerText||e.title||'').trim().slice(0,160)])")
            before = len(links)
            for href,title in found:
                if href.startswith('https://') and site_of(href)==site:
                    links[href] = title
            idle = idle+1 if before == len(links) else 0
            if idle >= 3:
                break
            page.mouse.wheel(0,4500)
            page.wait_for_timeout(1000)
    if not links:
        raise RuntimeError('No verifiable collection items. Inspect the public page and its actual list scope.')
    return links


def rendered_art(code, url, steps):
    result = {}
    with page_at(url) as page:
        title = page.title().removeprefix('ArtStation - ')
        for _ in range(steps):
            rows = page.locator('img').evaluate_all("els=>els.map(i=>[i.currentSrc||i.src,i.alt||''])")
            for image,caption in rows:
                if not image.startswith('https://') or not media_ok('artstation',image):
                    continue
                match = re.search(r'/p/assets/images/images/((?:\d+/){3})(?:large|original|4k)/',urlsplit(image).path)
                if match:
                    rid = str(int(match[1].replace('/','')))
                    result[rid] = dict(site='artstation',remote_id=code+'/'+rid,source=ART_BASE+'/artwork/'+code,
                                       artist='',title=title,caption=caption,url=image,thumb=image)
            page.mouse.wheel(0,4000)
            page.wait_for_timeout(750)
    if not result:
        raise RuntimeError('No public artwork images were visible')
    return list(result.values())


def huaban_page(url, steps=3):
    from huaban import parse_page, target
    kind, ident = target(url)
    found = {}; related = []
    with page_at(url) as page:
        for _ in range(min(steps, 12)):
            rows, links = parse_page(url, page.content())
            found.update((r['remote_id'], r) for r in rows)
            related.extend(links)
            if kind == 'pins':
                break
            # Board recommendations must not leak into its actual membership.
            container = f'[data-board-id="{ident}"], #board_pins, .board-pins' if kind == 'boards' else 'main'
            cards = page.locator(container).locator('a[href*="/pins/"]').evaluate_all('''els => els.filter(e=>e.getClientRects().length).map(e=>{
                const im=e.querySelector('img'); return [e.href,im&&(im.currentSrc||im.src),im&&im.alt];
            })''')
            before = len(found)
            for href, image, caption in cards:
                try:
                    typ, pid = target(href)
                    if typ != 'pins' or not image or not media_ok('huaban', image):
                        continue
                    found.setdefault(pid, dict(site='huaban', remote_id=pid, source=href, url=image,
                        thumb=image, artist='', title='', caption=caption or '', width=None, height=None))
                except ValueError:
                    continue
            if len(found) == before and _ > 0:
                break
            page.mouse.wheel(0, 2200)
            page.wait_for_timeout(1200)
    return list(found.values()), list(dict.fromkeys(related))[:24]

