# -*- coding: utf-8 -*-
"""
抖音批量下载器 - 核心引擎

思路：
  1. 用 Playwright 启动本机真实 Chrome/Edge 打开博主主页（可人工登录 / 过验证）
  2. 监听页面自己发出的作品列表接口响应，直接取其中的视频直链和元数据
     —— 不自己算 a_bogus / X-Bogus 签名，也不解析被混淆的 HTML
  3. 自动滚动加载全部作品，再用浏览器同款 Cookie + Referer 并发下载 mp4

仅用于把公开视频保存到自己本地、个人离线观看；请勿用于转载、分发或商业用途。
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlparse, parse_qs

try:
    import requests
except ImportError:
    raise SystemExit("缺少依赖 requests，请运行: python -m pip install playwright requests")

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT = BASE_DIR / "downloads"
PROFILE_DIR = BASE_DIR / ".browser_profile"

UA_FALLBACK = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
REFERER = "https://www.douyin.com/"

# 作品列表 / 单视频详情接口，页面滚动时会自动请求
API_MARKERS = (
    "/aweme/v1/web/aweme/post/",
    "/aweme/v1/web/aweme/detail/",
    "/aweme/v1/web/mix/aweme/",
    "/aweme/v1/web/aweme/favorite/",
)

INVALID_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t\x00-\x1f]')
CN_TZ = timezone(timedelta(hours=8))


def log_default(msg: str):
    print(msg, flush=True)


def clean_filename(name: str, limit: int = 48) -> str:
    name = INVALID_CHARS.sub("_", name or "")
    name = re.sub(r"\s+", " ", name).strip(" ._")
    if len(name) > limit:
        name = name[:limit].rstrip(" ._")
    return name or "untitled"


def normalize_url(url: str) -> tuple[str, str]:
    """返回 (规范化后的 url, 类型: user | video | unknown)"""
    url = (url or "").strip()
    if not url:
        return "", "unknown"
    if not url.startswith("http"):
        url = "https://" + url
    # 处理短链 / 分享文本里夹带的链接
    m = re.search(r"https?://[^\s，,、\"']+", url)
    if m:
        url = m.group(0)
    p = urlparse(url)
    host = p.netloc.lower()
    path = p.path
    if "douyin.com" in host or "iesdouyin.com" in host:
        if "/user/" in path:
            return url, "user"
        if "/video/" in path:
            return url, "video"
    return url, "unknown"


def _urls_from_addr(addr) -> list[str]:
    if not isinstance(addr, dict):
        return []
    out = []
    for u in addr.get("url_list") or []:
        if isinstance(u, str) and u.startswith("http"):
            out.append(u)
    return out


def parse_aweme(a: dict) -> dict | None:
    """从一条 aweme 数据里取出下载所需的全部信息"""
    if not isinstance(a, dict):
        return None
    aid = str(a.get("aweme_id") or "").strip()
    video = a.get("video") or {}
    if not aid or not video:
        return None

    urls: list[str] = []

    # bit_rate_info 里通常有更高码率的地址，按码率降序优先
    brs = [b for b in (video.get("bit_rate_info") or []) if isinstance(b, dict)]
    brs.sort(key=lambda b: int(b.get("bit_rate") or 0), reverse=True)
    for b in brs:
        urls += _urls_from_addr(b.get("play_addr"))
    # play_addr 一般为无水印播放地址
    urls += _urls_from_addr(video.get("play_addr"))
    # download_addr 常带水印，仅作兜底
    urls += _urls_from_addr(video.get("download_addr"))

    seen = set()
    uniq = []
    for u in urls:
        if u not in seen:
            seen.add(u)
            uniq.append(u)

    ct = a.get("create_time")
    try:
        dt = datetime.fromtimestamp(int(ct), CN_TZ)
        date_str = dt.strftime("%Y%m%d")
        created = dt.isoformat()
    except Exception:
        date_str, created = "", ""

    author = a.get("author") or {}
    stats = a.get("statistics") or {}
    duration = video.get("duration") or a.get("duration") or 0
    try:
        duration = round(int(duration) / 1000, 1)
    except Exception:
        duration = 0

    return {
        "aweme_id": aid,
        "desc": a.get("desc") or "",
        "author": author.get("nickname") or "",
        "sec_uid": author.get("sec_uid") or "",
        "create_time": created,
        "date": date_str,
        "duration": duration,
        "digg_count": stats.get("digg_count") or 0,
        "cover": (video.get("cover") or {}).get("url_list") or [],
        "is_image_post": bool(a.get("image_post_info") or a.get("images")),
        "urls": uniq,
        "share_url": f"https://www.douyin.com/video/{aid}",
        "filename": f"{date_str}_{clean_filename(a.get('desc') or 'video')}_{aid}.mp4",
    }


class DouyinDownloader:
    def __init__(
        self,
        url: str,
        out_dir: str | Path = DEFAULT_OUTPUT,
        max_count: int = 0,
        concurrency: int = 4,
        headed: bool = True,
        profile_dir: str | Path = PROFILE_DIR,
        log=log_default,
        progress=None,
        should_stop=None,
        login_wait: int = 240,
        scroll_idle_limit: int = 18,
    ):
        self.url, self.kind = normalize_url(url)
        self.out_dir = Path(out_dir)
        self.max_count = max(0, int(max_count))
        self.concurrency = max(1, min(16, int(concurrency)))
        self.headed = headed
        self.profile_dir = Path(profile_dir)
        self.log = log
        self.progress = progress or (lambda done, total, msg: None)
        self.should_stop = should_stop or (lambda: False)
        self.login_wait = login_wait
        self.scroll_idle_limit = scroll_idle_limit

        self.items: dict[str, dict] = {}
        self.cookies: dict[str, str] = {}
        self.ua = UA_FALLBACK
        self.has_more = True
        self._login_prompted = False
        self.target_dir: Path | None = None
        self.result = {"total": 0, "downloaded": 0, "skipped": 0, "failed": 0, "dir": ""}

    # ---------------- 抓取 ----------------

    def _on_response(self, response):
        try:
            rurl = response.url
            if not any(k in rurl for k in API_MARKERS):
                return
            if response.status != 200:
                return
            data = response.json()
            if not isinstance(data, dict):
                return
            raw = []
            if isinstance(data.get("aweme_list"), list):
                raw = data["aweme_list"]
                if "has_more" in data:
                    self.has_more = bool(data.get("has_more"))
            elif isinstance(data.get("aweme_detail"), dict):
                raw = [data["aweme_detail"]]
            elif isinstance(data.get("data"), list):
                raw = data["data"]
            if not raw:
                return
            before = len(self.items)
            for a in raw:
                info = parse_aweme(a)
                if info and info["aweme_id"] not in self.items:
                    self.items[info["aweme_id"]] = info
                elif info:
                    # 后一次响应里的地址更新（直链会过期）
                    self.items[info["aweme_id"]]["urls"] = info["urls"] or self.items[info["aweme_id"]]["urls"]
            added = len(self.items) - before
            if added:
                self.log(f"  捕获作品 {added} 条，累计 {len(self.items)} 条")
        except Exception:
            # 非 JSON 或 body 尚未就绪的响应，忽略即可
            pass

    def _find_browser(self, p) -> tuple[dict, str]:
        """优先系统 Chrome，其次 Edge，最后 Playwright 自带 Chromium"""
        candidates = [
            ({"channel": "chrome"}, "系统 Chrome"),
            ({"executable_path": r"C:\Program Files\Google\Chrome\Application\chrome.exe"}, "系统 Chrome"),
            ({"channel": "msedge"}, "系统 Edge"),
            ({"executable_path": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"}, "系统 Edge"),
            ({}, "Playwright Chromium"),
        ]
        for kw, label in candidates:
            try:
                browser = p.chromium.launch(headless=not self.headed, **kw)
                return {"browser": browser}, label
            except Exception:
                continue
        raise RuntimeError(
            "未能启动浏览器。请安装 Chrome/Edge，或执行 "
            "`python -m playwright install chromium` 后重试。"
        )

    def _logged_in(self, page, ctx) -> bool:
        """抖音未登录时只放行首屏作品，翻页必须先登录"""
        try:
            names = {c["name"] for c in ctx.cookies()}
            if names & {"sessionid", "sessionid_ss", "sid_tt"}:
                return True
            txt = page.evaluate("document.body.innerText") or ""
            return not any(k in txt for k in ("登录后查看更多作品", "立即登录", "扫码登录", "未登录"))
        except Exception:
            return False

    def _wait_login(self, page, ctx) -> bool:
        self._login_prompted = True
        if not self.headed:
            self.log("当前未登录，无头模式无法扫码；请去掉 --headless 或用图形界面登录后重试（否则只能拿到首屏作品）。")
            return False
        self.log("★ 抖音未登录时只放出首屏作品。请在弹出的浏览器窗口里扫码/验证码登录，登录成功后程序自动继续翻页。")
        waited = 0.0
        while waited < self.login_wait and not self.should_stop():
            page.wait_for_timeout(1500)
            waited += 1.5
            if self._logged_in(page, ctx):
                self.log("登录成功，重新加载页面以获取完整作品列表…")
                try:
                    page.reload(wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_timeout(3000)
                except Exception:
                    pass
                return True
        self.log("等待登录超时，按当前已抓到的作品继续。")
        return False

    def collect(self) -> dict[str, dict]:
        if self.kind == "unknown":
            # 仍尝试按主页打开，方便兼容以后抖音改域名
            self.log("提示：链接不是标准 douyin.com/user/ 或 /video/ 形式，将按原样打开。")

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        with sync_playwright() as p:
            # 用独立持久化 profile 保留登录态，避免每次都要扫码
            launch_kw = dict(
                user_data_dir=str(self.profile_dir),
                headless=not self.headed,
                viewport={"width": 1360, "height": 900},
                user_agent=UA_FALLBACK,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--no-first-run",
                    "--no-default-browser-check",
                ],
            )
            ctx = None
            used = ""
            for kw, label in [
                ({"channel": "chrome"}, "系统 Chrome"),
                ({"executable_path": r"C:\Program Files\Google\Chrome\Application\chrome.exe"}, "系统 Chrome"),
                ({"channel": "msedge"}, "系统 Edge"),
                ({"executable_path": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"}, "系统 Edge"),
                ({}, "Playwright Chromium"),
            ]:
                try:
                    ctx = p.chromium.launch_persistent_context(**launch_kw, **kw)
                    used = label
                    break
                except Exception:
                    continue
            if ctx is None:
                raise RuntimeError("未能启动浏览器，请安装 Chrome/Edge 或运行 python -m playwright install chromium")

            self.log(f"浏览器：{used}（登录状态保存在 {self.profile_dir.name}）")
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.on("response", self._on_response)
                try:
                    page.goto(self.url, wait_until="domcontentloaded", timeout=45000)
                except PWTimeout:
                    self.log("页面加载较慢，继续等待…")

                # 等待第一条作品数据；若需要登录/验证码，留出人工操作时间
                waited = 0
                while not self.items and waited < self.login_wait and not self.should_stop():
                    page.wait_for_timeout(1000)
                    waited += 1
                    if waited == 5:
                        self.log("尚未读到作品数据。若浏览器里出现登录或滑块验证，请在该窗口完成，程序会自动继续。")
                    if waited % 3 == 0:
                        self._scroll(page)
                if not self.items:
                    self.log("等待结束仍未取到作品列表，尝试继续滚动…")

                # 未登录时接口 has_more=1 但页面不给翻页，先请用户登录
                if self.has_more and not self._logged_in(page, ctx):
                    self._wait_login(page, ctx)

                idle = 0
                rounds = 0
                while not self.should_stop():
                    if self.max_count and len(self.items) >= self.max_count:
                        self.log(f"已达到设定数量上限 {self.max_count}，停止滚动。")
                        break
                    before = len(self.items)
                    self._scroll(page)
                    page.wait_for_timeout(900)
                    rounds += 1
                    if len(self.items) > before:
                        idle = 0
                    else:
                        idle += 1
                    if not self.has_more and idle >= 4:
                        self.log("接口返回 has_more=0，作品已全部加载。")
                        break
                    if idle == 8 and self.has_more and not self._login_prompted and not self._logged_in(page, ctx):
                        if self._wait_login(page, ctx):
                            idle = 0
                            continue
                    if idle >= self.scroll_idle_limit:
                        self.log(f"连续 {idle} 次滚动无新增作品（has_more={self.has_more}），视为已到末尾。")
                        break
                    if rounds % 20 == 0:
                        self.log(f"  已滚动 {rounds} 次，累计 {len(self.items)} 条作品…")

                try:
                    self.ua = page.evaluate("navigator.userAgent") or UA_FALLBACK
                except Exception:
                    pass
                self.cookies = {c["name"]: c["value"] for c in ctx.cookies()}
                author = next((i["author"] for i in self.items.values() if i["author"]), "")
                self._author = author
                self.log(f"抓取完成：共 {len(self.items)} 条作品" + (f"，博主：{author}" if author else ""))
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass
        return self.items

    def _scroll(self, page):
        try:
            page.mouse.move(680, 500)
            page.mouse.wheel(0, 1400)
            page.evaluate(
                """() => {
                    window.scrollBy(0, Math.max(700, window.innerHeight * 0.8));
                    const els = document.querySelectorAll('*');
                    for (const el of els) {
                        if (el.scrollHeight > el.clientHeight + 200 && el.clientHeight > 300) {
                            const st = getComputedStyle(el);
                            if (st.overflowY === 'auto' || st.overflowY === 'scroll') {
                                el.scrollTop = el.scrollHeight;
                            }
                        }
                    }
                }"""
            )
        except Exception:
            pass

    # ---------------- 下载 ----------------

    def _headers(self, extra: dict | None = None) -> dict:
        h = {
            "User-Agent": self.ua,
            "Referer": REFERER,
            "Accept": "*/*",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        if extra:
            h.update(extra)
        return h

    def _session(self) -> requests.Session:
        s = requests.Session()
        s.headers.update(self._headers())
        for k, v in self.cookies.items():
            try:
                s.cookies.set(k, v, domain=".douyin.com")
            except Exception:
                pass
        return s

    def _download_one(self, item: dict) -> str:
        dest = self.target_dir / item["filename"]
        if dest.exists() and dest.stat().st_size > 10240:
            return "skipped"
        part = self.target_dir / (item["filename"] + ".part")

        last_err = ""
        for url in item["urls"][:4]:
            if self.should_stop():
                return "stopped"
            try:
                s = self._session()
                headers = {}
                mode = "wb"
                offset = 0
                if part.exists() and part.stat().st_size > 0:
                    offset = part.stat().st_size
                    headers["Range"] = f"bytes={offset}-"
                with s.get(url, stream=True, headers=headers, timeout=(10, 90)) as r:
                    if r.status_code not in (200, 206):
                        last_err = f"HTTP {r.status_code}"
                        continue
                    ctype = r.headers.get("Content-Type", "")
                    if "text/html" in ctype or "application/json" in ctype:
                        last_err = f"返回 {ctype}，直链可能已失效"
                        continue
                    if r.status_code == 206:
                        mode = "ab"
                    elif offset:
                        mode = "wb"
                        offset = 0
                    total = int(r.headers.get("Content-Length") or 0)
                    with open(part, mode) as f:
                        for chunk in r.iter_content(chunk_size=256 * 1024):
                            if chunk:
                                f.write(chunk)
                            if self.should_stop():
                                return "stopped"
                size = part.stat().st_size if part.exists() else 0
                if size < 10240:
                    last_err = f"文件过小({size}B)，疑似错误响应"
                    try:
                        part.unlink()
                    except Exception:
                        pass
                    continue
                os.replace(part, dest)
                return "ok"
            except Exception as e:
                last_err = str(e)[:160]
                continue
        if last_err:
            self.log(f"  失败 {item['filename']}: {last_err}")
        return "failed"

    def download(self) -> dict:
        if not self.items:
            self.log("没有可下载的作品。")
            return self.result

        author = getattr(self, "_author", "") or "抖音视频"
        self.target_dir = self.out_dir / clean_filename(author, 40)
        self.target_dir.mkdir(parents=True, exist_ok=True)
        self.result["dir"] = str(self.target_dir)

        items = list(self.items.values())
        items.sort(key=lambda i: i.get("create_time") or "", reverse=True)
        if self.max_count:
            items = items[: self.max_count]
        items = [i for i in items if i["urls"] and not i["is_image_post"]]
        skipped_image = len(self.items) - len(items) if not self.max_count else 0
        self.result["total"] = len(items)
        if skipped_image > 0:
            self.log(f"跳过 {skipped_image} 条图文/无直链作品。")

        # 保存清单，方便断点续跑与二次核对
        manifest = self.target_dir / "manifest.json"
        try:
            manifest.write_text(
                json.dumps(
                    {
                        "source_url": self.url,
                        "author": author,
                        "updated_at": datetime.now(CN_TZ).isoformat(),
                        "items": items,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception as e:
            self.log(f"清单写入失败（不影响下载）：{e}")

        self.log(f"保存目录：{self.target_dir}")
        self.log(f"开始下载 {len(items)} 个视频，并发 {self.concurrency} …")
        done = 0
        with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
            futures = {pool.submit(self._download_one, it): it for it in items}
            for fu in as_completed(futures):
                if self.should_stop():
                    break
                it = futures[fu]
                done += 1
                try:
                    st = fu.result()
                except Exception as e:
                    st = "failed"
                    self.log(f"  失败 {it['filename']}: {str(e)[:160]}")
                if st == "ok":
                    self.result["downloaded"] += 1
                elif st == "skipped":
                    self.result["skipped"] += 1
                elif st == "failed":
                    self.result["failed"] += 1
                elif st == "stopped":
                    self.log("收到停止信号，中止下载。")
                    break
                self.progress(done, len(items), it["desc"][:40])
                if done % 10 == 0 or done == len(items):
                    self.log(f"  进度 {done}/{len(items)}，成功 {self.result['downloaded']}，跳过 {self.result['skipped']}，失败 {self.result['failed']}")
        return self.result

    def run(self) -> dict:
        if not self.url:
            raise ValueError("请提供抖音博主主页链接或单个视频链接")
        self.collect()
        if self.should_stop():
            self.log("已停止。")
            return self.result
        self.download()
        r = self.result
        self.log(
            f"全部完成：新下载 {r['downloaded']} 个，已存在跳过 {r['skipped']} 个，失败 {r['failed']} 个，目录 {r['dir']}"
        )
        return r


def main():
    import argparse

    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="抖音博主视频批量下载到本地")
    ap.add_argument("url", nargs="?", help="博主主页链接或单个视频链接")
    ap.add_argument("-o", "--out", default=str(DEFAULT_OUTPUT), help="保存根目录")
    ap.add_argument("-n", "--max", type=int, default=0, help="最多下载多少个（0=全部）")
    ap.add_argument("-c", "--concurrency", type=int, default=4, help="并发下载数")
    ap.add_argument("--headless", action="store_true", help="不显示浏览器窗口（可能更容易触发验证）")
    ap.add_argument("--no-download", action="store_true", help="只抓取清单不下载视频")
    args = ap.parse_args()
    url = args.url or input("请输入抖音博主主页链接：").strip()

    d = DouyinDownloader(
        url,
        out_dir=args.out,
        max_count=args.max,
        concurrency=args.concurrency,
        headed=not args.headless,
    )
    if args.no_download:
        d.collect()
        print(f"共抓到 {len(d.items)} 条作品")
    else:
        d.run()


if __name__ == "__main__":
    main()
