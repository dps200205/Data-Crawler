import csv
import io
import json
from PIL import Image

from catalog import atomic, clean, record_event, sha
from sources import media_ok
from transfer import original
from visuals import boards
from media import frame_info, frame_image
from gallery import package


def save_original(root, db, rid, iid):
    item=db.execute('SELECT i.*,h.category FROM items i JOIN hits h ON i.id=h.item_id WHERE i.id=? AND h.round_id=?',(iid,rid)).fetchone()
    if item['path']:
        previous=root/item['path']
        if previous.is_file():
            if sha(previous.read_bytes())!=item['digest']:
                raise ValueError(f'Local file changed: {previous}')
            return previous
    if not media_ok(item['site'],item['url']):
        raise ValueError('Unexpected image URL')
    data=original(root,item['url']).read_bytes()
    digest=sha(data)
    with Image.open(io.BytesIO(data)) as im:
        im.verify()
    with Image.open(io.BytesIO(data)) as im:
        im.load()
        ext={'JPEG':'jpg','PNG':'png','WEBP':'webp','GIF':'gif','AVIF':'avif','TIFF':'tif','BMP':'bmp'}.get(im.format)
        if not ext:
            raise ValueError(f'Unrecognized format {im.format}')
        width,height=im.size
    # Serialize original placement so simultaneous exports share identical files.
    with db:
        db.execute('BEGIN IMMEDIATE')
        match=db.execute('SELECT path FROM items WHERE digest=? AND path IS NOT NULL ORDER BY id LIMIT 1',(digest,)).fetchone()
        if match:
            path=root/match['path']
        else:
            folder=root/'原图'
            if item['category']:
                folder=folder/clean(item['category'])
            name=clean(item['title'] or item['caption'] or item['site'],48)
            path=folder/f'{iid:05d}_{name}.{ext}'
        if not path.exists():
            atomic(path,data)
        if sha(path.read_bytes())!=digest:
            raise ValueError(f'Filename conflict: {path}')
        db.execute('UPDATE items SET path=?,digest=?,width=?,height=? WHERE id=?',
                   (path.relative_to(root).as_posix(),digest,width,height,iid))
    return path


def export(root,db,row,mode,title=None):
    rid=row['id'];errors=[];tiles=[];entries=[];warnings=[]
    folder=root/'交付'/f'第{rid:03d}轮'
    chosen=list(db.execute("""SELECT i.*,h.reason,h.category,p.frame_index,p.position
        FROM hits h JOIN items i ON i.id=h.item_id
        LEFT JOIN presentation p ON p.round_id=h.round_id AND p.item_id=i.id
        WHERE h.round_id=? AND decision='keep' ORDER BY p.position IS NULL,p.position,i.id""",(rid,)))
    if not chosen and not db.execute("SELECT 1 FROM hits WHERE round_id=? AND decision='reject' LIMIT 1",(rid,)).fetchone():
        raise ValueError('No review decisions in this round')
    seen=set()
    for item in chosen:
        try:
            path=save_original(root,db,rid,item['id'])
            facts=frame_info(path,item['frame_index'])
            saved=dict(db.execute('SELECT * FROM items WHERE id=?',(item['id'],)).fetchone())
            entry={**saved,**facts,'reason':item['reason'],'category':item['category'],'order':item['position']}
            if facts['frames']>1 and facts['frame'] is None:
                # Show the original animation in the gallery, never pretend its
                # first frame is the reviewed action on a static contact sheet.
                preview=path
                warnings.append(f"#{item['id']:05d} 未指定关键帧，对照板未展示该动画；图集中可播放原文件。")
            else:
                name=f"{item['id']:05d}{'-frame-'+str(facts['frame']) if facts['frames']>1 else ''}."+('png' if facts['frames']>1 else 'jpg')
                preview=folder/'预览'/name
                im=frame_image(path,facts['frame'] or 0)
                buf=io.BytesIO()
                if facts['frames']>1:
                    im.save(buf,'PNG')
                else:
                    im.thumbnail((1280,1280));im.save(buf,'JPEG',quality=93)
                atomic(preview,buf.getvalue())
                if path not in seen:
                    tiles.append((preview,f"#{item['id']:05d}  {item['category'] or item['title'] or item['site']}"))
            entry['preview']=preview.relative_to(root).as_posix()
            entries.append(entry)
            if path not in seen:
                seen.add(path)
        except (OSError,RuntimeError,ValueError) as exc:
            errors.append({'id':item['id'],'error':str(exc)})
    with db:
        db.execute('BEGIN IMMEDIATE')
        # A revised selection can remove a previous export. Originals remain
        # recoverable from the transfer cache. Leave edited user files alone.
        old_paths=list(db.execute("""SELECT path,digest FROM items WHERE path IS NOT NULL
            AND path NOT IN (SELECT i.path FROM items i JOIN hits h ON h.item_id=i.id
                WHERE h.decision='keep' AND i.path IS NOT NULL) GROUP BY path,digest"""))
        for old in old_paths:
            old_file=root/old['path']
            if old_file.resolve().is_relative_to((root/'原图').resolve()) and old_file.exists() and sha(old_file.read_bytes())==old['digest']:
                old_file.unlink()
            db.execute('UPDATE items SET path=NULL WHERE path=?',(old['path'],))
        output=root/'交付'
        output.mkdir(exist_ok=True)
        # One row per successful selection; duplicate bytes can reference one file.
        buf=io.StringIO(newline='')
        writer=csv.writer(buf)
        writer.writerow(['轮次','编号','分类','本地文件','平台','作者','标题','原图注','入选理由','来源页','图片直链','站内标识','宽','高','SHA256'])
        writer.writerows(db.execute("""SELECT h.round_id,i.id,h.category,i.path,i.site,i.artist,i.title,i.caption,h.reason,i.source,i.url,i.remote_id,i.width,i.height,i.digest
            FROM hits h JOIN items i ON i.id=h.item_id WHERE i.path IS NOT NULL AND h.decision='keep' ORDER BY h.round_id,i.id"""))
        atomic(output/'图片来源.csv',buf.getvalue().encode('utf-8-sig'))
        refs=[(root/r['file'],f"参考图 {i+1}  {r['role']}") for i,r in enumerate(json.loads(row['refs']))]
        paths=boards(folder,'入选对照-'+mode,refs+tiles,mode) if tiles else []
        # Refresh generated pages after undoing earlier picks.
        for old in folder.glob(f'入选对照-{mode}-*.jpg'):
            if str(old) not in paths:
                old.unlink()
        record_event(db,rid,'export',{'images':len(seen),'errors':errors})
    warnings.extend(f"#{e['id']:05d} 导出失败：{e['error']}" for e in errors)
    delivered=package(root,row,entries,paths,warnings,title)
    return {'round':rid,'images':len(seen),'selected':len(chosen),'manifest':str(output/'图片来源.csv'),
            'boards':paths,**delivered,'warnings':warnings,'errors':errors}

