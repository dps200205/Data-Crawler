"""Portable, deterministic delivery from already reviewed assets."""
import csv
import html
import io
import json
import os
import tempfile
import zipfile
from pathlib import Path
from string import Template
from urllib.parse import quote

from catalog import atomic, sha


def relative_url(path, folder):
    return quote(Path(os.path.relpath(path,folder)).as_posix(),safe='/')


def frame_label(item):
    if item['frames']<=1:
        return '静态图'
    if item['frame'] is None:
        return f"动画 · {item['frames']} 帧 · 未指定关键帧"
    timing=f" · {item['seconds']:.2f} 秒" if item['seconds'] is not None else ' · 时间信息缺失'
    return f"动画 · 第 {item['frame']} 帧（从 0 计数）"+timing


def package(root, row, entries, boards, warnings, title=None):
    folder=root/'交付'/f"第{row['id']:03d}轮"
    title=title or row['brief']
    esc=lambda value:html.escape(str(value or ''),quote=True)
    cards=[];markdown=[f'# {title}','',row['criteria'],'',f'本轮 {len(entries)} 张。帧号从 0 计数；只有文件时间信息有效时才标注秒数。','']
    buf=io.StringIO(newline='');writer=csv.writer(buf)
    writer.writerow(['编号','分类','标题','入选理由','平台','作者','来源页','图片直链','本地文件','格式','宽','高','关键帧','秒','SHA256'])
    members=set()
    for item in entries:
        path=root/item['path'];preview=root/item['preview']
        members.update((path,preview))
        original_url=relative_url(path,folder);preview_url=relative_url(preview,folder)
        label=frame_label(item)
        heading=f"#{item['id']:05d} · {item['title'] or item['category'] or '参考图'}"
        facts=f"{item['format']} · {item['width']} × {item['height']} · {label}"
        cards.append(f'<article><a class="image" href="{esc(original_url)}" target="_blank"><img loading="lazy" src="{esc(preview_url)}" alt="{esc(heading)}"></a><div class="body"><div class="badge">{esc(item["category"])}</div><h2>{esc(heading)}</h2><p class="muted">{esc(facts)}</p><p class="reason">{esc(item["reason"])}</p><nav><a href="{esc(original_url)}" target="_blank">'+('播放原动画' if item['frames']>1 else '查看原图')+f'</a><a href="{esc(item["source"])}" target="_blank" rel="noreferrer">来源页面</a></nav></div></article>')
        markdown.extend([f'## {heading}','',facts,'',item['reason'],'',
                         f'[原文件]({original_url}) · [来源页]({quote(item["source"],safe="/:?=&%")})',''])
        writer.writerow([item[k] for k in ('id','category','title','reason','site','artist','source','url','path','format','width','height','frame','seconds','digest')])
    if warnings:
        markdown.extend(['注意：',*('- '+w for w in warnings),''])
    template=Template((Path(__file__).resolve().parent.parent/'assets/gallery.html').read_text('utf8'))
    doc=template.substitute(title=esc(title),round=row['id'],count=len(entries),criteria=esc(row['criteria']),
                            cards=''.join(cards),warnings=''.join('<p class="notice">'+esc(w)+'</p>' for w in warnings))
    outputs={folder/'打开图集.html':doc.encode('utf8'),folder/'参考说明.md':'\n'.join(markdown).encode('utf8'),
             folder/'本轮来源.csv':buf.getvalue().encode('utf-8-sig')}
    for path,data in outputs.items():
        atomic(path,data);members.add(path)
    members.update(Path(p) for p in boards)
    manifest=folder/'交付清单.json'
    atomic(manifest,json.dumps({'round':row['id'],'title':title,'criteria':row['criteria'],'items':entries,'warnings':warnings,
         'files':[{'path':p.relative_to(root).as_posix(),'sha256':sha(p.read_bytes())} for p in sorted(members)]},ensure_ascii=False,indent=2).encode('utf8'))
    members.add(manifest)
    archive=root/'交付'/f"第{row['id']:03d}轮_参考图集.zip"
    with tempfile.NamedTemporaryFile(dir=archive.parent,suffix='.zip',delete=False) as tmp:
        temp=Path(tmp.name)
    try:
        with zipfile.ZipFile(temp,'w',zipfile.ZIP_DEFLATED) as z:
            for path in sorted(members):
                z.write(path,path.relative_to(root).as_posix())
        with zipfile.ZipFile(temp) as z:
            if z.testzip() is not None:
                raise ValueError('Delivery ZIP checksum verification failed')
        os.replace(temp,archive)
    finally:
        temp.unlink(missing_ok=True)
    return {'gallery':str(folder/'打开图集.html'),'readme':str(folder/'参考说明.md'),
            'round_manifest':str(folder/'本轮来源.csv'),'selection':str(manifest),'zip':str(archive)}
