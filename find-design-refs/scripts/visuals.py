"""Local visual comparison aids. Host-model review supplies semantic judgement."""
import io
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from catalog import atomic
from sources import media_ok, request


def image_rgb(path):
    with Image.open(path) as im:
        return ImageOps.exif_transpose(im).convert('RGB')


def thumbnail(root, item):
    path = root / '.design-refs' / 'thumbs' / f"{item['id']}.jpg"
    if path.exists():
        try:
            return path, image_rgb(path)
        except OSError:
            pass
    failures = []
    # Do not silently turn a failed thumbnail batch into original-image downloads.
    for url in [item['thumb'] or item['url']]:
        try:
            if not media_ok(item['site'], url):
                raise ValueError('Unexpected media host')
            im = image_rgb(io.BytesIO(request(url)))
            im.thumbnail((420,420),Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf,'JPEG',quality=93)
            atomic(path, buf.getvalue())
            return path,im
        except (RuntimeError,OSError,ValueError) as e:
            failures.append(str(e))
    raise ValueError(', '.join(failures))


def features(im):
    rgb = np.asarray(im.resize((48,40),Image.Resampling.BILINEAR),dtype=float)/255
    lin = np.where(rgb<=.04045,rgb/12.92,((rgb+.055)/1.055)**2.4)
    xyz = lin @ [[.4124564,.2126729,.0193339],[.3575761,.7151522,.119192],[.1804375,.072175,.9503041]]
    xyz /= [.95047,1,1.08883]
    v = np.where(xyz>(6/29)**3,np.cbrt(xyz),xyz/(3*(6/29)**2)+4/29)
    light = 116*v[:,:,1]-16
    lab = np.stack((light,500*(v[:,:,0]-v[:,:,1]),200*(v[:,:,1]-v[:,:,2])),axis=2)
    directions = np.array([[1,0,0],[0,1,0],[0,0,1],[.58,.58,.58],[0,.71,.71],[.71,-.71,0],[.71,0,-.71]])
    projected = lab @ directions.T
    quantiles = [.03,.12,.25,.5,.75,.88,.97]
    def distribution(region):
        return np.quantile(region.reshape(-1,7),quantiles,axis=0).flatten()
    global_color = distribution(projected)
    bands = np.concatenate([distribution(b) for b in np.array_split(projected,4,axis=0)])
    grid = light.reshape(5,8,6,8).mean((1,3))
    dy,dx = np.gradient(light)
    edges = np.hypot(dx,dy).reshape(5,8,6,8).mean((1,3))
    return {'color':np.r_[global_color,bands*.35],
            'light':np.r_[grid.flatten(),np.quantile(light,quantiles)],
            'layout':np.r_[(grid-grid.mean()).flatten(),edges.flatten()*2]}


def distances(f, refs):
    # Per-dimension averaging lets separate references control color and layout.
    by_dimension = {}
    for dim,target in refs:
        by_dimension.setdefault(dim,[]).append(float(np.mean(np.abs(f[dim]-target[dim]))))
    return float(np.mean([np.mean(values) for values in by_dimension.values()])) if refs else None


def near_pairs(root, ids):
    """Flag likely re-uploads for visual review. Preserve all project IDs."""
    buckets={}
    pairs=[]
    for iid in ids:
        path=root/'.design-refs'/'thumbs'/f'{iid}.jpg'
        im=image_rgb(path)
        grid=np.asarray(im.convert('L').resize((9,8),Image.Resampling.LANCZOS))
        signature=int.from_bytes(np.packbits(grid[:,1:]>grid[:,:-1]).tobytes(),'big')
        ratio=im.width/im.height
        tone=im.resize((1,1),Image.Resampling.BOX).getpixel((0,0))
        keys=[(i,(signature>>(16*i))&65535) for i in range(4)]
        compared=set()
        best=None
        for key in keys:
            for other,code,r,c in buckets.get(key,[]):
                if other in compared:
                    continue
                compared.add(other)
                delta=(code^signature).bit_count()
                if delta<=3 and abs(r/ratio-1)<.06 and max(abs(a-b) for a,b in zip(c,tone))<17:
                    if best is None or delta<best[0]:
                        best=(delta,other)
        if best:
            pairs.append([best[1],iid])
        for key in keys:
            buckets.setdefault(key,[]).append((iid,signature,ratio,tone))
    return pairs


def rank_images(root, rows, refs, workers):
    prepared = [(dim,features(image_rgb(path))) for dim,path in refs]
    def one(item):
        try:
            _,im = thumbnail(root,item)
            return item['id'],distances(features(im),prepared) if prepared else None,''
        except (OSError,ValueError,RuntimeError) as e:
            return item['id'],None,str(e)
    with ThreadPoolExecutor(workers) as pool:
        return list(pool.map(one,rows))


def font(size):
    for path in (Path(os.environ.get('WINDIR','C:/Windows'))/'Fonts/msyh.ttc',
                 Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf')):
        if path.exists():
            return ImageFont.truetype(str(path),size)
    return ImageFont.load_default()


def draw_tile(canvas, draw, src, index, label, mode):
    x,y=index%4*290,index//4*226
    im = image_rgb(src)
    if mode == 'gray':
        im = ImageOps.grayscale(im).convert('RGB')
    im.thumbnail((282,180),Image.Resampling.LANCZOS)
    left,top=x+(290-im.width)//2,y+(182-im.height)//2
    canvas.paste(im,(left,top))
    if mode == 'grid':
        for fraction in (1/3,2/3):
            xx=left+int(im.width*fraction)
            yy=top+int(im.height*fraction)
            draw.line((xx,top,xx,top+im.height-1),fill='#e8cda6')
            draw.line((left,yy,left+im.width-1,yy),fill='#e8cda6')
    face=font(14)
    fitted=label
    if draw.textlength(fitted,font=face)>278:
        while fitted and draw.textlength(fitted+'…',font=face)>278:
            fitted=fitted[:-1]
        fitted+='…'
    draw.text((x+5,y+183),fitted,font=face,fill='#241f1c')
    if mode == 'palette':
        palette=im.resize((96,80)).quantize(6).convert('RGB').getcolors()
        end=x+5
        for count,col in sorted(palette,reverse=True):
            width=round(count/(96*80)*278)
            draw.rectangle((end,y+207,end+width,y+218),fill=col)
            end+=width


def boards(folder, prefix, tiles, mode='color', page_size=24):
    outputs=[]
    for start in range(0,len(tiles),page_size):
        chunk=tiles[start:start+page_size]
        image=Image.new('RGB',(1160,226*((len(chunk)+3)//4)),'#eeeae5')
        draw=ImageDraw.Draw(image)
        for i,(path,label) in enumerate(chunk):
            draw_tile(image,draw,path,i,label,mode)
        buf=io.BytesIO()
        image.save(buf,'JPEG',quality=90)
        out=folder/f'{prefix}-{start//page_size+1:03}.jpg'
        atomic(out,buf.getvalue())
        outputs.append(str(out))
    return outputs

