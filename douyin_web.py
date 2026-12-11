# -*- coding: utf-8 -*-
"""抖音批量下载器 - 本地网页控制台（只监听 127.0.0.1）"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
from douyin_downloader import DEFAULT_OUTPUT, DouyinDownloader, PROFILE_DIR  # noqa: E402

PORT = 8765
STATE = {
    "running": False,
    "logs": [],
    "progress": [0, 0, ""],
    "result": None,
    "dir": str(DEFAULT_OUTPUT),
}
LOCK = threading.Lock()
STOP = threading.Event()

HTML = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>抖音视频批量下载器</title>
<style>
:root{--bg:#f7f7f8;--card:#fff;--line:#e5e6e9;--text:#22232a;--sub:#8a8d96;--accent:#2b6cf5}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{max-width:880px;margin:36px auto;padding:0 20px 48px}
h1{font-size:20px;font-weight:600;margin:0 0 4px}.sub{color:var(--sub);font-size:12px;margin-bottom:22px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:20px 22px;margin-bottom:14px}
.row{display:flex;align-items:center;gap:10px;margin-bottom:12px}.row:last-child{margin-bottom:0}
label{width:110px;flex:none;color:var(--sub);font-size:12px;text-align:right}
input[type=text],input[type=number]{flex:1;min-width:0;padding:8px 11px;border:1px solid var(--line);border-radius:6px;background:#fff;color:var(--text);font-size:13px;outline:none}
input:focus{border-color:var(--accent)}
button{padding:8px 16px;border:1px solid var(--line);background:#fff;color:var(--text);border-radius:6px;cursor:pointer;font-size:13px}
button:hover{border-color:#c9cbd2}button.primary{background:var(--accent);border-color:var(--accent);color:#fff}button.primary:hover{filter:brightness(.94)}
button:disabled{opacity:.45;cursor:not-allowed}
.opts{display:flex;flex-wrap:wrap;gap:18px;align-items:center;color:var(--sub);font-size:12px}
.opts input[type=number]{width:70px;flex:none;padding:6px 8px}
.opts label{width:auto;text-align:left}
.bar{height:5px;background:#eceef2;border-radius:3px;overflow:hidden;margin:0 0 8px}.bar>i{display:block;height:100%;width:0;background:var(--accent);transition:width .3s}
.status{font-size:12px;color:var(--sub);min-height:18px}
pre{background:#1c1e24;color:#d7dae0;border-radius:8px;padding:14px 16px;height:320px;overflow:auto;font:12px/1.65 Consolas,Monaco,monospace;white-space:pre-wrap;word-break:break-all;margin:0}
.tip{font-size:12px;color:var(--sub);margin-top:10px}
</style></head><body><div class="wrap">
<h1>抖音视频批量下载器</h1>
<div class="sub">粘贴博主主页链接，自动翻页抓取全部作品并保存到本地 · 登录状态保存在 .browser_profile</div>
<div class="card">
  <div class="row"><label>博主主页链接</label><input type="text" id="url" placeholder="https://www.douyin.com/user/... 也支持单个视频链接或分享文本"></div>
  <div class="row"><label>保存目录</label><input type="text" id="out"></div>
  <div class="row"><label></label><div class="opts">
    <span>最多 <input type="number" id="max" value="0"> 个（0=全部）</span>
    <span>并发 <input type="number" id="conc" value="5" min="1" max="16"></span>
    <label><input type="checkbox" id="headed" checked> 显示浏览器窗口</label>
    <label><input type="checkbox" id="only"> 只生成清单</label>
  </div></div>
  <div class="row"><label></label>
    <button class="primary" id="start">开始下载</button>
    <button id="stop" disabled>停止</button>
    <button id="open">打开保存目录</button>
    <button id="clear">清空日志</button>
    <button id="quit">退出</button>
  </div>
</div>
<div class="card"><div class="bar"><i id="fill"></i></div><div class="status" id="status">就绪</div><pre id="log"></pre>
<div class="tip">首次使用若浏览器出现登录或滑块验证，请在弹出的窗口里完成，程序会自动继续。仅保存本人有权访问的内容作个人离线使用。</div></div>
</div>
<script>
const $=id=>document.getElementById(id);let since=0;
function put(s){const p=$('log');p.textContent+=s+'\n';p.scrollTop=p.scrollHeight}
async function api(path,body){const o={method:body?'POST':'GET',headers:{'Content-Type':'application/json'}};if(body)o.body=JSON.stringify(body);const r=await fetch(path,o);return r.json()}
async function poll(){try{const s=await api('/api/status?since='+since);
  (s.logs||[]).forEach(put);since=s.since;
  $('fill').style.width=(s.progress[1]?s.progress[0]/s.progress[1]*100:0)+'%';
  $('status').textContent=s.running?(s.progress[1]?`${s.progress[0]}/${s.progress[1]}  ${s.progress[2]}`:'运行中…'):(s.result||'就绪');
  $('start').disabled=s.running;$('stop').disabled=!s.running;
}catch(e){}setTimeout(poll,600)}
$('start').onclick=()=>api('/api/start',{url:$('url').value,out:$('out').value,max:+$('max').value||0,conc:+$('conc').value||5,headed:$('headed').checked,only:$('only').checked});
$('stop').onclick=()=>api('/api/stop',{});
$('open').onclick=()=>api('/api/open',{});
$('clear').onclick=()=>{$('log').textContent=''};
$('quit').onclick=()=>{if(confirm('退出控制台？正在进行的任务会中止。'))api('/api/quit',{})};
api('/api/status').then(s=>{$('out').value=s.dir;put('控制台已就绪。把博主主页链接粘贴到上方即可开始。');poll()});
</script></body></html>"""


def add_log(msg: str):
    with LOCK:
        STATE["logs"].append(str(msg))
        if len(STATE["logs"]) > 3000:
            STATE["logs"] = STATE["logs"][-2000:]


def run_job(cfg):
    STOP.clear()
    try:
        d = DouyinDownloader(
            cfg.get("url", ""),
            out_dir=cfg.get("out") or str(DEFAULT_OUTPUT),
            max_count=int(cfg.get("max") or 0),
            concurrency=int(cfg.get("conc") or 5),
            headed=bool(cfg.get("headed", True)),
            log=add_log,
            progress=lambda done, total, desc: STATE.update(progress=[done, total, desc]),
            should_stop=STOP.is_set,
        )
        if cfg.get("only"):
            d.collect()
            add_log(f"清单已生成，共 {len(d.items)} 条作品（未下载视频）")
            r = {"downloaded": 0, "skipped": 0, "failed": 0, "dir": ""}
        else:
            r = d.run()
        if r.get("dir"):
            STATE["dir"] = r["dir"]
        STATE["result"] = f"完成：新下载 {r['downloaded']}，跳过 {r['skipped']}，失败 {r['failed']}"
        add_log("─" * 40)
        add_log(STATE["result"])
    except Exception as ex:
        STATE["result"] = "任务异常结束"
        add_log(f"出错：{type(ex).__name__}: {ex}")
    finally:
        STATE["running"] = False


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/api/status"):
            q = self.path.split("since=")[-1] if "since=" in self.path else "0"
            try:
                n = max(0, int(q))
            except ValueError:
                n = 0
            with LOCK:
                logs = STATE["logs"][n:]
                since = len(STATE["logs"])
            self._send({"running": STATE["running"], "logs": logs, "since": since,
                        "progress": STATE["progress"], "result": STATE["result"], "dir": STATE["dir"]})
        else:
            body = HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            cfg = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            cfg = {}
        path = self.path.split("?")[0]
        if path == "/api/start":
            if STATE["running"]:
                return self._send({"ok": False, "msg": "任务正在运行"})
            if not str(cfg.get("url") or "").strip():
                return self._send({"ok": False, "msg": "请先填写链接"})
            STATE["running"] = True
            STATE["result"] = None
            STATE["progress"] = [0, 0, ""]
            add_log("─" * 40)
            add_log("任务开始：" + str(cfg.get("url"))[:120])
            threading.Thread(target=run_job, args=(cfg,), daemon=True).start()
            self._send({"ok": True})
        elif path == "/api/stop":
            STOP.set()
            add_log("收到停止信号…")
            self._send({"ok": True})
        elif path == "/api/open":
            p = STATE["dir"]
            if p and Path(p).exists():
                os.startfile(str(p))
            self._send({"ok": True})
        elif path == "/api/quit":
            self._send({"ok": True})
            STOP.set()
            threading.Thread(target=lambda: (sys.stdout.flush(), os._exit(0)), daemon=True).start()
        else:
            self._send({"ok": False}, 404)


def main():
    global PORT
    for p in range(8765, 8775):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", p))
            s.close()
            PORT = p
            break
        except OSError:
            s.close()
    url = f"http://127.0.0.1:{PORT}"
    add_log("依赖检查：")
    try:
        import playwright  # noqa: F401
        import requests  # noqa: F401
        add_log("  Playwright / requests 已就绪；浏览器登录状态目录：" + str(PROFILE_DIR))
    except ImportError:
        add_log("  缺少依赖，请执行：python -m pip install playwright requests")
    print(f"抖音批量下载器控制台：{url}", flush=True)
    print("关闭此窗口或点界面里的「退出」即可停止服务。", flush=True)
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
