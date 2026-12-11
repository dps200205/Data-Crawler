"""Public search and asset discovery. Keep project discovery separate from asset selection."""
import html
import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote_plus, urlencode, urljoin, urlsplit
from network import request, HTTPFailure

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36'
PINTEREST_HOST = re.compile(r'(?:[a-z0-9-]+\.)*pinterest\.(?:com(?:\.au|\.mx)?|co\.uk|ca|fr|de|es|it|pt|ch|at|dk|se|jp|nz|ie|cl|ph)')
ART_BASE = 'https://www.artstation.com'


def hostname(url):
    part = urlsplit(url)
    if part.scheme != 'https' or part.username or part.password or part.port not in (None, 443):
        raise ValueError(f'Expected a public HTTPS URL: {url}')
    return (part.hostname or '').lower()


def site_of(url):
    host = hostname(url)
    if host == 'artstation.com' or host.endswith('.artstation.com'):
        return 'artstation'
    if PINTEREST_HOST.fullmatch(host) or host == 'pin.it':
        return 'pinterest'
    if host in ('huaban.com', 'www.huaban.com', 'api.huaban.com'):
        return 'huaban'
    raise ValueError(f'Unsupported source: {host}')


def media_ok(site, url):
    host = hostname(url)
    if site == 'pinterest':
        return host == 'i.pinimg.com'
    if site == 'huaban':
        return host == 'huabanimg.com' or host.endswith('.huabanimg.com')
    return host == 'artstation.com' or host.endswith('.artstation.com')


def get_json(url):
    return json.loads(request(url))


def art_search(query, page):
    qs = urlencode(dict(query=query,page=page,per_page=50,sorting='relevance',pro_first=1))
    data = get_json(ART_BASE+'/api/v2/search/projects.json?'+qs)
    return normalize_art_search(data)


def normalize_art_search(data):
    results = []
    for p in data['data']:
        if p.get('hide_as_adult') or p.get('is_adult_content'):
            continue
        code = p['hash_id']
        results.append((code, (p.get('user') or {}).get('username',''), p['title'], ART_BASE+'/artwork/'+code))
    return results, data.get('total_count'), len(data['data'])


def art_assets(project):
    code = str(project['hash_id'])
    author = project.get('user') or {}
    result = []
    for asset in project.get('assets', []):
        url = asset.get('image_url')
        if asset.get('asset_type') != 'image' or not url or not media_ok('artstation',url):
            continue
        result.append(dict(site='artstation', remote_id=code+'/'+str(asset.get('id') or urlsplit(url).path),
                           source=ART_BASE+'/artwork/'+code, url=url, thumb=asset.get('small_image_url') or url,
                           artist=author.get('full_name') or author.get('username',''), title=project.get('title',''),
                           caption=asset.get('title') or '', width=asset.get('width'),height=asset.get('height')))
    return result


def portfolio(author, page):
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', author):
        raise ValueError('Invalid ArtStation artist handle')
    return get_json(f'https://{author}.artstation.com/projects.json?page={page}')


def project_detail(code, artist, pages):
    if not re.fullmatch(r'[a-zA-Z0-9]+',code):
        raise ValueError('Invalid ArtStation project ID')
    errors = []
    try:
        data = get_json(f'{ART_BASE}/projects/{code}.json')
        if str(data.get('hash_id')) == code and isinstance(data.get('assets'),list):
            return data
    except (RuntimeError, ValueError) as exc:
        errors.append(str(exc))
    if not artist:
        try:
            query=quote_plus(f'site:artstation.com/projects/{code} ArtStation artist')
            text=request('https://search.brave.com/search?q='+query).decode('utf8','replace')
            match=re.search(r'https?://([a-zA-Z0-9_-]+)\.artstation\.com/projects/'+re.escape(code)+r'(?=[/"?&#<\s])',html.unescape(text),re.I)
            if match and match[1].lower()!='www':
                artist=match[1]
        except RuntimeError as exc:
            errors.append(str(exc))
    if artist:
        for page in range(1,pages+1):
            data = portfolio(artist,page)
            for project in data['data']:
                if project['hash_id'] == code:
                    return project
            if not data['data']:
                break
    raise ValueError(f'Artwork {code} unavailable. Try its public artist handle with --artist or browser extraction. {errors}')


class PageData(HTMLParser):
    def __init__(self):
        super().__init__()
        self.state_text = []
        self.in_props = False
        self.links = []
        self.canonical = ''
        self.og = ''
        self.meta = {}
        self.scripts = []
        self.script_parts = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'script':
            self.script_parts = []
        if tag == 'script' and a.get('id') == '__PWS_INITIAL_PROPS__':
            self.in_props = True
        if tag == 'a' and a.get('href'):
            self.links.append(a['href'])
        if tag == 'link' and a.get('rel') == 'canonical':
            self.canonical = a.get('href','')
        if tag == 'meta' and a.get('property') == 'og:image':
            self.og = a.get('content','')
        if tag == 'meta':
            self.meta[a.get('property') or a.get('name','')] = a.get('content','')

    def handle_endtag(self, tag):
        if tag == 'script':
            self.in_props = False
            if self.script_parts is not None:
                self.scripts.append(''.join(self.script_parts))
            self.script_parts = None

    def handle_data(self, data):
        if self.in_props:
            self.state_text.append(data)
        if self.script_parts is not None:
            self.script_parts.append(data)


def _pin_signature(url):
    """Compare only actual pinimg content hashes, across JPG/GIF/size variants."""
    try:
        if not media_ok('pinterest',url):
            return None
    except ValueError:
        return None
    match = re.fullmatch(r'([0-9a-f]{32})\.[a-zA-Z0-9]+',urlsplit(url).path.rsplit('/',1)[-1])
    return match[1] if match else None


def _pin_objects(parser):
    # Relay embeds JSON as the second argument of this specific call. Decode
    # the data only; never evaluate page JavaScript or crawl arbitrary URLs.
    decoder = json.JSONDecoder()
    for script in parser.scripts:
        text = script.strip()
        try:
            if text.startswith(('{','[')):
                data = json.loads(text)
            elif text.startswith('window.__PWS_RELAY_REGISTER_COMPLETED_REQUEST__('):
                args = text.split('(',1)[1].lstrip()
                _, end = decoder.raw_decode(args)
                rest = args[end:].lstrip()
                if not rest.startswith(','):
                    continue
                data, _ = decoder.raw_decode(rest[1:].lstrip())
            else:
                continue
        except (ValueError,TypeError):
            continue
        pending = [data]
        while pending:
            node = pending.pop()
            if isinstance(node,dict):
                if isinstance(node.get('images_orig'),dict):
                    yield node
                pending.extend(v for v in node.values() if isinstance(v,(dict,list)))
            elif isinstance(node,list):
                pending.extend(v for v in node if isinstance(v,(dict,list)))


def _modern_single_pin(parser, source, pin_id, page_text):
    """Accept only this single Pin; recommendation images must not leak in."""
    signature = _pin_signature(parser.og)
    for p in _pin_objects(parser):
        orig = p['images_orig']
        image = orig.get('url','')
        if not image or not media_ok('pinterest',image):
            continue
        seo = urlsplit(p.get('seoUrl') or '').path.strip('/')
        seo_id = re.fullmatch(r'pin/(?:.*--)?([^/]+)',seo)
        identity = str(p.get('entityId') or '') == pin_id or (seo_id and seo_id[1] == pin_id)
        if not identity and not (signature and _pin_signature(image) == signature):
            continue
        thumb = next((p[k]['url'] for k in ('imageSpec_236x','images_236x','images_474x','images_736x')
                      if isinstance(p.get(k),dict) and p[k].get('url') and media_ok('pinterest',p[k]['url'])),image)
        return [dict(site='pinterest',remote_id=pin_id,source=source,url=image,thumb=thumb,
                     artist='',title=p.get('gridTitle') or p.get('title') or parser.meta.get('og:title',''),
                     caption=p.get('description') or p.get('seoAltText') or '',
                     width=orig.get('width'),height=orig.get('height'))]
    # Compatibility fallback: an explicitly declared originals URL sharing the
    # main OG image's hash. Do not manufacture URLs by replacing size paths.
    if not signature:
        return []
    declared = html.unescape(page_text).replace('\\/','/').replace('\\u002F','/').replace('\\u002f','/')
    urls = list(dict.fromkeys(re.findall(r'https://i\.pinimg\.com/[^\s"\'<>\\]+',declared)))
    matching = [u for u in urls if _pin_signature(u) == signature]
    originals = [u for u in matching if urlsplit(u).path.startswith('/originals/')]
    if not originals:
        return []
    image = next((u for u in originals if urlsplit(u).path.endswith('.gif')),originals[0])
    thumb = next((u for u in matching if urlsplit(u).path.startswith('/236x/')),parser.og)
    return [dict(site='pinterest',remote_id=pin_id,source=source,url=image,thumb=thumb,artist='',
                 title=parser.meta.get('og:title',''),caption=parser.meta.get('og:description',''),width=None,height=None)]


def pinterest_page(url):
    if site_of(url) != 'pinterest':
        raise ValueError('Pinterest URL required')
    parser = PageData()
    page_text = request(url).decode('utf8','replace')
    parser.feed(page_text)
    source = urljoin(url,parser.canonical or url)
    if site_of(source) != 'pinterest':
        raise ValueError('Unexpected canonical URL')
    path = urlsplit(source).path.strip('/')
    try:
        props = json.loads(''.join(parser.state_text) or '{}')
    except ValueError:
        props = {}
    state = props.get('initialReduxState',{})
    single = re.search(r'^pin/(?:.*--)?([^/]+)$',path)
    is_idea = path.startswith('ideas/')
    if is_idea and not re.search(r'/\d+$',path):
        raise ValueError('Use the complete Ideas URL including its numeric topic ID')
    board_ids = {str(b.get('id') or k) for k,b in (state.get('boards') or {}).items()
                 if isinstance(b,dict) and urlsplit(b.get('url') or '').path.strip('/') == path}
    members = {str(entry['id']) for bid in board_ids
               for entry in (state.get('feeds') or {}).get('boardfeed:'+bid,[])
               if isinstance(entry,dict) and entry.get('type')=='pin' and entry.get('id')}
    out = []
    for key,p in (state.get('pins') or {}).items():
        if not isinstance(p,dict):
            continue
        imgs = p.get('images') or {}
        orig = imgs.get('orig') or {}
        image = orig.get('url')
        if not image or not media_ok('pinterest',image):
            continue
        if single and key != single[1] and urlsplit(image).path.split('/')[-1] != urlsplit(parser.og).path.split('/')[-1]:
            continue
        if not single and not is_idea:
            board = p.get('board') or {}
            board_id = board.get('id') if isinstance(board,dict) else board
            if key not in members and str(board_id or p.get('board_id') or '') not in board_ids:
                continue
        thumb = next((imgs[k]['url'] for k in ('236x','474x','736x') if imgs.get(k,{}).get('url')),image)
        out.append(dict(site='pinterest',remote_id=str(p.get('id') or key),source=source,url=image,thumb=thumb,
                        artist='',title=p.get('grid_title') or p.get('title') or '',
                        caption=p.get('description') or p.get('auto_alt_text') or '',
                        width=orig.get('width'),height=orig.get('height')))
    if single and not out:
        out = _modern_single_pin(parser,source,single[1],page_text)
    # Related topics also live inside Redux resources, not just anchor hrefs.
    related = list(dict.fromkeys(re.findall(r'/ideas/([\w-]+/\d{8,})', html.unescape(page_text).replace('\\/', '/'))))
    related = [p for p in related if '/ideas/' + p != '/' + path]
    return out,related


def pinterest_search(query):
    page = request('https://search.brave.com/search?q='+quote_plus('site:pinterest.com/ideas/ '+query)).decode('utf8','replace')
    paths = re.findall(r'/ideas/([\w-]+/\d{8,})',html.unescape(page))
    return list(dict.fromkeys('https://www.pinterest.com/ideas/'+p+'/' for p in paths))


def art_target(url):
    if site_of(url) != 'artstation':
        raise ValueError('ArtStation URL required')
    part = urlsplit(url)
    path = part.path.strip('/')
    host_user = part.hostname.split('.')[0] if part.hostname not in ('www.artstation.com','artstation.com') else ''
    project = re.fullmatch(r'(?:artwork|projects)/([a-zA-Z0-9]+)',path)
    if project:
        return 'project', project[1], host_user
    if path == 'search':
        params=parse_qs(part.query)
        if set(params)<= {'query','sort_by'} and params.get('sort_by',['relevance'])==['relevance'] and params.get('query'):
            return 'search',params['query'][0],''
        return 'collection',url,''
    if host_user and not path and not part.query:
        return 'artist',host_user,''
    if not host_user and re.fullmatch(r'[\w-]+',path) and not part.query:
        return 'artist',path,''
    return 'collection',url,''

