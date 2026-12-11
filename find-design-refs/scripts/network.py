"""Cached public GETs with explicit HTTP errors and a persistent host cooldown."""
import hashlib
import json
import shutil
import subprocess
import tempfile
import threading
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

from catalog import atomic

_folder = None
_refresh = False
_locks = {}
_guard = threading.Lock()
_blocked = {}
_last = {}
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36'


class HTTPFailure(RuntimeError):
    def __init__(self, host, status, retry_after=0, cached=False):
        self.host, self.status, self.retry_after = host, status, retry_after
        hint = f'; wait at least {retry_after}s before retry' if retry_after else ''
        if status in (401, 403, 405):
            hint += '; public access blocked: inspect with a normal browser; do not repeat automatically'
        super().__init__(f'{host}: HTTP {status}{hint}' + (' (local cooldown; no request sent)' if cached else ''))


def configure(folder, refresh=False):
    global _folder, _refresh
    _folder, _refresh = Path(folder), refresh
    _folder.mkdir(parents=True, exist_ok=True)


def _read(path):
    try:
        return json.loads(path.read_text('utf8'))
    except (OSError, ValueError):
        return {}


def _delay(value):
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        try:
            return max(1, int(parsedate_to_datetime(value).timestamp() - time.time()) + 1)
        except (TypeError, ValueError, OverflowError):
            return 60


def check_cooldown(url):
    host = (urlsplit(url).hostname or '').lower()
    blockfile = _folder / ('host-' + hashlib.sha256(host.encode()).hexdigest() + '.json') if _folder else None
    block = _read(blockfile) if blockfile else _blocked.get(host, {})
    remaining = int(block.get('until', 0) - time.time()) + 1
    if remaining > 0:
        raise HTTPFailure(host, block['status'], remaining, True)


def http_error(url, status, fields=None):
    host = (urlsplit(url).hostname or '').lower()
    fields = {k.lower(): v for k, v in (fields or {}).items()}
    wait = _delay(fields.get('retry-after')) if status == 429 or 'retry-after' in fields else 0
    if status in (401, 403, 405, 429, 503):
        block = {'until': time.time() + (wait or 300), 'status': status}
        _blocked[host] = block
        if _folder:
            atomic(_folder / ('host-' + hashlib.sha256(host.encode()).hexdigest() + '.json'), json.dumps(block).encode())
    return HTTPFailure(host, status, wait)


def request(url, limit=55):
    host = (urlsplit(url).hostname or '').lower()
    if urlsplit(url).scheme != 'https':
        raise ValueError('Only public HTTPS requests are supported')
    key = hashlib.sha256(url.encode()).hexdigest()
    # Only cache source/discovery pages. Image files have their own thumbnail/original cache.
    cacheable = host == 'search.brave.com' or host.endswith('artstation.com') or 'pinterest.' in host or host in ('huaban.com', 'www.huaban.com', 'api.huaban.com')
    meta = _folder / (key + '.json') if _folder and cacheable else None
    body = _folder / (key + '.body') if meta else None
    ttl = 900 if host == 'search.brave.com' else 21600
    with _guard:
        lock = _locks.setdefault(host, threading.Lock())
    with lock:
        info = _read(meta) if meta else {}
        if body and body.exists() and not _refresh and time.time() - info.get('saved', 0) < ttl:
            return body.read_bytes()
        check_cooldown(url)
        curl = shutil.which('curl.exe') or shutil.which('curl')
        if not curl:
            raise RuntimeError('curl is required')
        pause = (1 if cacheable else .15) - (time.monotonic() - _last.get(host, 0))
        if pause > 0:
            time.sleep(pause)
        with tempfile.TemporaryDirectory(prefix='design-refs-http-') as tmp:
            headers, data = Path(tmp) / 'headers', Path(tmp) / 'body'
            r = subprocess.run([curl, '-sSL', '--proto', '=https', '--proto-redir', '=https',
                '--max-redirs', '5', '--connect-timeout', '9', '--max-time', str(limit),
                '--user-agent', UA, '--dump-header', str(headers), '--output', str(data),
                '--write-out', '%{http_code}\n%{url_effective}', url], capture_output=True)
            _last[host] = time.monotonic()
            if r.returncode:
                raise RuntimeError(f'{host}: ' + r.stderr.decode('utf8', 'replace').strip())
            parts = r.stdout.decode('utf8', 'replace').splitlines()
            status = int(parts[0]) if parts and parts[0].isdigit() else 0
            actual_host = urlsplit(parts[1]).hostname if len(parts) > 1 else host
            if not 200 <= status < 300:
                header_text = headers.read_text('latin1')
                final_headers = header_text.strip().split('\n\n')[-1]
                fields = {k.lower(): v.strip() for line in final_headers.splitlines() if ':' in line for k, v in [line.split(':', 1)]}
                failure=http_error(url,status,fields)
                if actual_host and actual_host!=host:
                    failure=http_error(parts[1],status,fields)
                raise failure
            payload = data.read_bytes()
        if meta and len(payload) <= 8 * 1024 * 1024:
            atomic(body, payload)
            atomic(meta, json.dumps({'url': url, 'saved': time.time()}).encode())
        return payload
