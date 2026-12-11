"""Command-line entry point for the find-design-refs skill."""
import argparse
import json
import math
import sqlite3
import sys
import io
from pathlib import Path

from PIL import ImageDraw

from catalog import atomic, check_site, clean, hit, lookup_round, open_project, read_json, record_event, sha
from delivery import export
from gather import collect, remember, search
from visuals import boards, font, image_rgb, near_pairs, rank_images, thumbnail
import network

SITES=('artstation','pinterest','huaban')
MODES=('color','gray','grid','palette')


def positive(value):
    n=int(value)
    if n<1:
        raise argparse.ArgumentTypeError('Expected positive integer')
    return n


def numbers(value):
    result=[]
    for token in value.split(','):
        bounds=token.strip().split('-')
        if len(bounds)>2:
            raise ValueError(f'Invalid ID range: {token}')
        low,high=int(bounds[0]),int(bounds[-1])
        if low<=0 or low>high:
            raise ValueError(f'Invalid ID range: {token}')
        result.extend(range(low,high+1))
    return list(dict.fromkeys(result))


def arguments(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project',type=Path,required=True)
    parser.add_argument('--round',type=positive,help='Default: latest project round')
    parser.add_argument('--refresh',action='store_true',help='Refresh successful HTTP cache; never bypass a cooldown')
    parser.add_argument('--verbose',action='store_true',help='Print complete metadata and lists')
    cmds=parser.add_subparsers(dest='cmd',required=True)
    p=cmds.add_parser('round')
    p.add_argument('--brief',required=True)
    p.add_argument('--criteria',required=True)
    p.add_argument('--sites',help='Comma-separated artstation,pinterest,huaban; both = A+P; all = all three')
    p.add_argument('--image',nargs=2,action='append',metavar=('ROLE','PATH'),default=[])
    p.add_argument('--parents',help='Stable IDs for a feedback round')
    p.add_argument('--inherit',type=positive,help='Copy reference inputs and platform scope from this round')
    p=cmds.add_parser('search')
    p.add_argument('site',choices=SITES)
    p.add_argument('query')
    p.add_argument('--start',type=positive,default=1)
    p.add_argument('--pages',type=positive,default=1)
    p.add_argument('--topics',type=positive,default=2)
    p.add_argument('--render',action='store_true',help='Use public ArtStation search UI')
    p.add_argument('--steps',type=positive,default=3)
    p=cmds.add_parser('collect')
    p.add_argument('url')
    p.add_argument('--artist',default='')
    p.add_argument('--pages',type=positive,default=3)
    p.add_argument('--start',type=positive,default=1)
    p.add_argument('--render',action='store_true')
    p.add_argument('--steps',type=positive,default=3)
    p=cmds.add_parser('import')
    p.add_argument('file',type=Path,help='Array of verified source records')
    p=cmds.add_parser('reuse')
    p.add_argument('ids',help='Add existing project IDs as candidates in this round')
    p=cmds.add_parser('board')
    p.add_argument('--ids',help='Restrict to explicit IDs or ranges')
    p.add_argument('--match',action='append',nargs=2,default=[],metavar=('color|light|layout','ref:1|id:5'))
    p.add_argument('--mode',choices=MODES,default='color')
    p.add_argument('--fresh',action='store_true',help='Omit prior-round hits and saved originals')
    p.add_argument('--aspect',choices=['any','landscape','portrait','square'],default='any')
    p.add_argument('--limit',type=positive,default=24,help='Max tiles to present (default 24)')
    p.add_argument('--offset',type=int,default=0,help='Skip this many eligible candidates before fetching')
    p.add_argument('--scan-limit',type=positive,default=96,help='Max candidates to fetch when ranking (default 96)')
    p.add_argument('--unseen',action='store_true',help='Omit IDs on previously generated boards; use after viewing those boards')
    p.add_argument('--workers',type=positive,default=4)
    p=cmds.add_parser('inspect')
    p.add_argument('--ids',required=True,help='At most 12 shortlisted IDs per call')
    p.add_argument('--frames',type=positive,default=4,help='GIF sample count, 2–8; still images use one preview')
    p=cmds.add_parser('review')
    p.add_argument('file',type=Path)
    p=cmds.add_parser('export')
    p.add_argument('--mode',choices=MODES,default='color')
    p.add_argument('--review',type=Path,help='Apply final reviewed decisions before exporting in one call')
    p.add_argument('--title',help='Gallery title; defaults to the round brief')
    p=cmds.add_parser('batch',help='Run predetermined command arrays; stop at errors or a final visual review boundary')
    p.add_argument('file',type=Path)
    p=cmds.add_parser('annotate')
    p.add_argument('id',type=positive)
    p.add_argument('file',type=Path,help='Visual annotation specification')
    p=cmds.add_parser('status')
    p.add_argument('--list',choices=['rounds','items','projects','history'])
    p.add_argument('--offset',type=int,default=0)
    p.add_argument('--limit',type=positive,default=24)
    return parser.parse_args(argv)


def new_round(root,db,args):
    prior=lookup_round(db,args.inherit) if args.inherit else None
    prev=lookup_round(db,None) if db.execute('SELECT 1 FROM rounds LIMIT 1').fetchone() else None
    parents=numbers(args.parents) if args.parents else []
    if parents and not prev:
        raise ValueError('Parent IDs require an existing project')
    if parents and not prior:
        prior=prev
    sites=(json.loads(prior['sites']) if prior and not args.sites else
           ['artstation','pinterest'] if args.sites=='both' else list(SITES) if args.sites=='all' else
           list(dict.fromkeys(args.sites.split(','))) if args.sites else [])
    if not sites or any(s not in SITES for s in sites):
        raise ValueError('Choose --sites after resolving the user’s platform preference')
    refs=json.loads(prior['refs']) if prior else []
    for iid in parents:
        if not db.execute('SELECT 1 FROM items WHERE id=?',(iid,)).fetchone():
            raise ValueError(f'Unknown parent #{iid}')
    for role,raw in args.image:
        f=Path(raw)
        data=f.read_bytes()
        image_rgb(f)
        local=root/'.design-refs'/'references'/(sha(data)+f.suffix.lower())
        if not local.exists():
            atomic(local,data)
        refs.append({'role':role,'file':local.relative_to(root).as_posix()})
    with db:
        cur=db.execute('INSERT INTO rounds(brief,sites,criteria,refs,parents) VALUES(?,?,?,?,?)',
                       (args.brief,json.dumps(sites),args.criteria,json.dumps(refs,ensure_ascii=False),json.dumps(parents)))
        rid=cur.lastrowid
        record_event(db,rid,'round',{'inherit':prior['id'] if prior else None,'parents':parents})
    return {'round':rid,'sites':sites,'refs':refs,'parents':parents}


def cached_input(root,db,rid,token):
    kind,idx=token.split(':',1)
    idx=positive(idx)
    if kind=='ref':
        refs=json.loads(lookup_round(db,rid)['refs'])
        if idx>len(refs):
            raise ValueError('Reference index out of range')
        return root/refs[idx-1]['file']
    if kind=='id':
        item=db.execute('SELECT * FROM items WHERE id=?',(idx,)).fetchone()
        if not item:
            raise ValueError(f'Unknown image #{idx}')
        if item['path'] and (root/item['path']).is_file():
            return root/item['path']
        return thumbnail(root,item)[0]
    raise ValueError('Use ref:1 or id:5')


def preview(root,db,row,args):
    rid=row['id']
    rows=list(db.execute("SELECT i.* FROM items i JOIN hits h ON h.item_id=i.id WHERE h.round_id=? AND h.decision<>'reject' ORDER BY i.id",(rid,)))
    if args.ids:
        specific=numbers(args.ids)
        rows=[hit(db,rid,i) for i in specific]
    if args.fresh:
        seen={r[0] for r in db.execute('SELECT DISTINCT item_id FROM hits WHERE round_id<?',(rid,))}
        rows=[r for r in rows if r['id'] not in seen and not r['path']]
    if args.unseen and not args.ids:
        presented={i for r in db.execute("SELECT detail FROM events WHERE round_id=? AND action='board'",(rid,))
                   for i in json.loads(r[0]).get('ids',[])}
        rows=[r for r in rows if r['id'] not in presented]
    total=len(rows)
    offset=max(0,args.offset)
    budget=args.scan_limit if args.match else args.limit
    rows=rows[offset:offset+budget]
    refs=[]
    for dim,token in args.match:
        if dim not in ('color','light','layout'):
            raise ValueError(f'Unsupported numeric comparison: {dim}')
        refs.append((dim,cached_input(root,db,rid,token)))
    scores=rank_images(root,rows,refs,min(args.workers,12))
    results=[];errors=[]
    for iid,score,error in scores:
        if error:
            errors.append({'id':iid,'error':error})
            continue
        if args.aspect!='any':
            thumb=root/'.design-refs'/'thumbs'/f'{iid}.jpg'
            w,h=image_rgb(thumb).size
            aspect='square' if .95<=w/h<=1.05 else 'landscape' if w>h else 'portrait'
            if args.aspect!=aspect:
                continue
        results.append((iid,score))
    if refs:
        results.sort(key=lambda v:v[1])
    with db:
        db.executemany('UPDATE hits SET score=? WHERE round_id=? AND item_id=?',[(s,rid,i) for i,s in results])
        record_event(db,rid,'board',{'match':args.match,'available':len(results),'ids':[i for i,_ in results[:args.limit]],'errors':errors,'aspect':args.aspect})
    displayed=results[:args.limit]
    items={r['id']:r for r in rows}
    tiles=[(root/'.design-refs'/'thumbs'/f'{i}.jpg',f"#{i:05d}  {items[i]['title'] or items[i]['site']}") for i,s in displayed]
    signature=sha(json.dumps([args.mode,displayed]).encode())[:10]
    files=boards(root/'.design-refs'/'boards'/str(rid),'候选-'+args.mode+'-'+signature,tiles,args.mode)
    ids=[i for i,s in displayed]
    return {'round':rid,'candidate_pool':total,'scanned':len(rows),'next_offset':offset+len(rows),
            'available':len(results),'ids':ids,'boards':files,'check_similar':near_pairs(root,ids),'errors':errors}


def inspect_images(root,db,row,args):
    from PIL import Image, ImageOps
    from transfer import original
    ids=numbers(args.ids)
    if len(ids)>12 or not 2<=args.frames<=8:
        raise ValueError('Inspect at most 12 shortlisted images; GIF sample count must be 2–8')
    output=[];errors=[]
    for iid in ids:
        try:
            item=hit(db,row['id'],iid)
            from sources import media_ok
            if not media_ok(item['site'],item['url']):
                raise ValueError('Unexpected media URL')
            path=original(root,item['url'])
            folder=root/'.design-refs'/'inspect'/str(iid)
            with Image.open(path) as im:
                count=getattr(im,'n_frames',1)
                if count==1:
                    preview=ImageOps.exif_transpose(im).convert('RGB')
                    preview.thumbnail((1280,1280))
                    buf=io.BytesIO();preview.save(buf,'JPEG',quality=90)
                    dest=folder/'preview.jpg';atomic(dest,buf.getvalue())
                    files=[str(dest)]
                else:
                    from media import sampled_frames
                    indexes,cumulative=sampled_frames(im,args.frames)
                    tiles=[]
                    for frame in indexes:
                        im.seek(frame);preview=im.convert('RGB');preview.thumbnail((640,640))
                        buf=io.BytesIO();preview.save(buf,'JPEG',quality=90)
                        dest=folder/f'frame-{frame:05d}.jpg';atomic(dest,buf.getvalue())
                        timing=f' / {cumulative[frame]/1000:.2f}s' if cumulative is not None else ' / time unknown'
                        tiles.append((dest,f'#{iid:05d} frame {frame}'+timing))
                    files=boards(folder,'samples',tiles)
                output.append({'id':iid,'frames_total':count,'previews':files,
                               'sampled_frames':indexes if count>1 else [0],
                               'timing_known':cumulative is not None if count>1 else False})
        except (OSError,ValueError,RuntimeError) as exc:
            errors.append({'id':iid,'error':str(exc)})
    with db:
        record_event(db,row['id'],'inspect',{'ids':ids,'errors':errors})
    return {'inspected':output,'errors':errors}


def review(db,row,filename):
    batch=read_json(filename)
    with db:
        for rec in batch:
            iid=int(rec['id'])
            hit(db,row['id'],iid)
            d=rec['decision']
            if d not in ('keep','reject','candidate','shortlist') or (d=='keep' and not rec.get('reason','').strip()):
                raise ValueError(f'Invalid review for #{iid}')
            db.execute('UPDATE hits SET decision=?,reason=?,category=? WHERE round_id=? AND item_id=?',
                       (d,rec.get('reason',''),rec.get('category',''),row['id'],iid))
            for key,column in (('frame','frame_index'),('order','position')):
                if key not in rec:
                    continue
                value=rec[key]
                if value is not None and (type(value) is not int or value < (1 if key=='order' else 0)):
                    raise ValueError(f'Invalid {key} for #{iid}')
                db.execute('INSERT OR IGNORE INTO presentation(round_id,item_id) VALUES(?,?)',(row['id'],iid))
                db.execute(f'UPDATE presentation SET {column}=? WHERE round_id=? AND item_id=?',(value,row['id'],iid))
        record_event(db,row['id'],'review',batch)
    return {'reviewed':len(batch)}


def has_errors(result):
    return isinstance(result,dict) and bool(result.get('errors') or result.get('halted') or
        any('error' in p for p in result.get('pages',[]) if isinstance(p,dict)))


def compact(value, key=''):
    if isinstance(value,dict):
        out={}
        for name,entry in value.items():
            out[name]=compact(entry,name)
            if isinstance(entry,list) and len(out[name])<len(entry):
                out[name+'_total']=len(entry)
        return out
    if isinstance(value,list):
        cap=8 if key.startswith('related_') else 3 if key=='errors' else 24
        return [compact(v) for v in value[:cap]]
    return value


def batch(root,row,args):
    steps=read_json(args.file)
    if not isinstance(steps,list) or not steps:
        raise ValueError('Batch must be a nonempty array of command argument arrays')
    allowed={'search','collect','import','reuse','board','inspect','review','export','status'}
    parsed=[]
    # Validate the whole plan before doing any work; never interpret shell text.
    for index,step in enumerate(steps):
        if not isinstance(step,list) or not step or not all(isinstance(s,str) for s in step) or step[0] not in allowed:
            raise ValueError(f'Invalid batch step {index+1}')
        if any(s.split('=',1)[0] in ('--project','--round','--refresh','--verbose','--help','-h') for s in step):
            raise ValueError('Batch steps cannot override project, round, globals or request help')
        if step[0] in ('board','inspect') and index!=len(steps)-1:
            raise ValueError('board/inspect must end the batch so the host can view and judge before continuing')
        globals_=['--project',str(root),'--round',str(row['id'])]
        if args.refresh:
            globals_.append('--refresh')
        try:
            parsed.append(arguments(globals_+step))
        except SystemExit as exc:
            raise ValueError(f'Invalid batch step {index+1}') from exc
    from datetime import datetime
    folder=root/'.design-refs'/'batches'/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    outputs=[];halted=False
    for index,step in enumerate(parsed):
        try:
            result=main(step)
        except (ValueError,RuntimeError,OSError,KeyError,IndexError,sqlite3.Error) as exc:
            result={'errors':[{'step':index+1,'command':step.cmd,'error':str(exc)}]}
        dest=folder/f'{index+1:02d}-{step.cmd}.json'
        atomic(dest,json.dumps(result,ensure_ascii=False,indent=2).encode('utf8'))
        outputs.append({'step':index+1,'command':step.cmd,'result':compact(result),'full_result':str(dest)})
        if has_errors(result):
            halted=True
            break
    return {'steps':outputs,'completed':len(outputs)-(1 if halted else 0),'halted':halted,'skipped':len(parsed)-len(outputs)}


def annotate(root,db,row,args):
    hit(db,row['id'],args.id)
    im=image_rgb(cached_input(root,db,row['id'],f'id:{args.id}'))
    im.thumbnail((1400,1400))
    pen=ImageDraw.Draw(im)
    def point(xy):
        if len(xy)!=2 or not all(0<=float(t)<=1 for t in xy):
            raise ValueError('Annotation coordinates must be in [0,1]')
        return tuple(round(float(t)*(size-1)) for t,size in zip(xy,im.size))
    for mark in read_json(args.file):
        pts=[point(v) for v in mark['points']]
        if len(pts)<2:
            raise ValueError('A mark needs at least two points')
        pen.line(pts,fill='#24efff',width=4)
        x,y=pts[-1];a,b=pts[-2];theta=math.atan2(y-b,x-a)
        pen.polygon([(x,y),*((x-15*math.cos(theta+d),y-15*math.sin(theta+d)) for d in (-.5,.5))],fill='#24efff')
        pen.text(pts[0],mark.get('label',''),font=font(19),fill='white',stroke_width=2,stroke_fill='#363636')
    import io
    stream=io.BytesIO();im.save(stream,'PNG')
    out=root/'交付'/f"第{row['id']:03d}轮"/f'构图标注-{args.id:05d}.png'
    atomic(out,stream.getvalue())
    return {'annotation':str(out)}


def status(db,row,args):
    rid=row['id']
    if args.list:
        sql,params={
            'rounds':('SELECT * FROM rounds ORDER BY id',()),
            'items':('SELECT i.*,h.decision,h.category,h.reason,h.score FROM hits h JOIN items i ON h.item_id=i.id WHERE round_id=? ORDER BY i.id',(rid,)),
            'projects':('SELECT * FROM projects WHERE round_id=? ORDER BY rowid',(rid,)),
            'history':('SELECT action,detail FROM events WHERE round_id=? ORDER BY id',(rid,))}[args.list]
        data=[dict(r) for r in db.execute(sql+' LIMIT ? OFFSET ?',(*params,args.limit,max(0,args.offset)))]
        if args.list=='items' and not args.verbose:
            fields=('id','site','title','decision','category','reason','width','height')
            return [{k:r.get(k) for k in fields} for r in data]
        if args.list=='history' and not args.verbose:
            summaries=[]
            for entry in data:
                detail=json.loads(entry['detail'])
                if isinstance(detail,dict):
                    small={k:v for k,v in detail.items() if k in ('source','query','count','images','command','error','inherit','render')}
                    for key in ('ids','errors','pages'):
                        if isinstance(detail.get(key),list):
                            small[key]=detail[key][:6];small[key+'_total']=len(detail[key])
                else:
                    small={'records':len(detail)}
                summaries.append({'action':entry['action'],'summary':small})
            return summaries
        return data
    return dict(round=rid,brief=row['brief'],criteria=row['criteria'],sites=json.loads(row['sites']),parents=json.loads(row['parents']),
                refs=json.loads(row['refs']),counts=dict(db.execute('SELECT decision,count(*) FROM hits WHERE round_id=? GROUP BY decision',(rid,))))


def main(args=None):
    args=args or arguments()
    root=args.project.resolve()
    network.configure(root/'.design-refs'/'http-cache',args.refresh)
    db=open_project(root,args.cmd=='round')
    try:
        if args.cmd=='round':
            return new_round(root,db,args)
        row=lookup_round(db,args.round)
        for field in ('file','review'):
            value=getattr(args,field,None)
            if value and not value.is_absolute():
                setattr(args,field,root/value)
        if args.cmd=='batch':
            return batch(root,row,args)
        if args.cmd=='search':
            return search(db,row,args.site,args.query,args.start,args.pages,args.topics,args.render,args.steps)
        if args.cmd=='collect':
            return collect(db,row,args.url,args.artist,args.pages,args.start,args.render,args.steps)
        if args.cmd=='import':
            return {'ids':remember(db,row,read_json(args.file),'verified-page-import')}
        if args.cmd=='reuse':
            records=[]
            for iid in numbers(args.ids):
                old=db.execute('SELECT * FROM items WHERE id=?',(iid,)).fetchone()
                if not old:
                    raise ValueError(f'Unknown image #{iid}')
                records.append(dict(old))
            return {'ids':remember(db,row,records,'previous-round')}
        if args.cmd=='board':
            return preview(root,db,row,args)
        if args.cmd=='inspect':
            return inspect_images(root,db,row,args)
        if args.cmd=='review':
            return review(db,row,args.file)
        if args.cmd=='annotate':
            return annotate(root,db,row,args)
        if args.cmd=='export':
            if args.review:
                review(db,row,args.review)
            return export(root,db,row,args.mode,args.title)
        return status(db,row,args)
    except (ValueError,RuntimeError,OSError,KeyError,IndexError,sqlite3.Error) as exc:
        db.rollback()
        failed_rid=args.round or db.execute('SELECT MAX(id) FROM rounds').fetchone()[0]
        with db:
            record_event(db,failed_rid,'error',{'command':args.cmd,'error':str(exc)})
        raise
    finally:
        db.close()


if __name__=='__main__':
    try:
        parsed=arguments()
        out=main(parsed)
        # Full results remain available without flooding the model context.
        result_file=parsed.project.resolve()/'.design-refs'/'last-result.json'
        atomic(result_file,json.dumps(out,ensure_ascii=False,indent=2).encode('utf8'))
        shown=out if parsed.verbose else compact(out)
        if shown!=out and isinstance(shown,dict):
            shown['full_result']=str(result_file)
        print(json.dumps(shown,ensure_ascii=False,indent=2 if parsed.verbose else None))
        if has_errors(out):
            sys.exit(2)
    except (ValueError,RuntimeError,OSError,KeyError,IndexError,sqlite3.Error) as error:
        sys.exit(str(error))

