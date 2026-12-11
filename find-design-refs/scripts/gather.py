import sources
from catalog import add_rows, check_site, record_event
from urllib.parse import urlsplit


def remember(db,row,records,label):
    for it in records:
        if not isinstance(it.get('remote_id'), str) or not it['remote_id']:
            raise ValueError('Every asset requires a nonempty string remote_id')
        if sources.site_of(it['source'])!=it['site'] or not sources.media_ok(it['site'],it['url']):
            raise ValueError('Source page and media URL must match their platform')
    with db:
        db.execute('BEGIN IMMEDIATE')
        ids=add_rows(db,row,records)
        record_event(db,row['id'],'collect',{'source':label,'count':len(ids),'ids':ids})
    return ids


def store_projects(db,row,projects):
    with db:
        db.executemany('INSERT INTO projects VALUES(?,?,?,?,?) ON CONFLICT(round_id,code) DO UPDATE SET artist=COALESCE(NULLIF(excluded.artist,\'\'),projects.artist),title=excluded.title,url=excluded.url',
                       [(row['id'],*p) for p in projects])


def search(db,row,site,query,start,pages,topics,render=False,steps=12):
    check_site(row,site)
    if site in ('pinterest','huaban'):
        if site == 'huaban':
            import huaban
            if render:
                from urllib.parse import quote_plus
                return collect(db,row,'https://huaban.com/search?q='+quote_plus(query),'',pages,start,True,steps)
            urls=huaban.search_urls(query)[:topics]
        else:
            urls=sources.pinterest_search(query)[:topics]
        if not urls:
            raise ValueError(f'No public {site} URLs in discovery results. Locate verified same-site links with host web search, then collect them.')
        ids=[];errors=[]
        for url in urls:
            try:
                pins,_=sources.pinterest_page(url) if site=='pinterest' else huaban.collect(url)
                ids.extend(remember(db,row,pins,url))
            except (RuntimeError,ValueError) as exc:
                errors.append({'url':url,'error':str(exc)})
                if isinstance(exc,sources.HTTPFailure):
                    break
        result={'query':query,'topics':urls,'ids':list(dict.fromkeys(ids)),'errors':errors}
    else:
        projects=[]; coverage=[]; rendered=None
        for page in range(start,start+pages):
            try:
                if render:
                    if rendered is None:
                        from public_browser import search_pages
                        rendered=search_pages(query,start,pages,steps)
                    if page not in rendered:
                        raise ValueError('Requested search page did not load within the scrolling budget')
                    batch,total,raw=sources.normalize_art_search(rendered[page])
                else:
                    batch,total,raw=sources.art_search(query,page)
            except (ValueError,RuntimeError) as exc:
                coverage.append({'page':page,'error':str(exc)})
                break
            store_projects(db,row,batch)
            coverage.append({'page':page,'returned':raw,'reported_total':total})
            projects.extend(dict(code=code,artist=artist,title=title,url=url) for code,artist,title,url in batch)
            if raw==0 or (total is not None and page*50>=total):
                break
        result={'query':query,'pages':coverage,'projects':projects}
    with db:
        record_event(db,row['id'],'search',result)
    return result


def collect(db,row,url,artist,pages,start,render,steps):
    site=sources.site_of(url)
    check_site(row,site)
    if site=='huaban':
        import huaban
        pins,related=huaban.collect(url,render,steps)
        result={'ids':remember(db,row,pins,url),'related_links':related,'errors':[]}
        with db:
            record_event(db,row['id'],'huaban-page',{'source':url,'count':len(result['ids']),'render':render})
        return result
    if site=='pinterest':
        pins,related=sources.pinterest_page(url)
        errors=[]
        is_board=len(urlsplit(url).path.strip('/').split('/'))>=2 and not urlsplit(url).path.startswith(('/pin/','/ideas/','/search/'))
        if is_board and render:
            from public_browser import collection
            try:
                links=collection(url,steps)
            except Exception as exc:
                links={}
                errors.append({'stage':'rendered board','error':str(exc)})
            for link in links:
                try:
                    batch,_=sources.pinterest_page(link)
                    pins.extend(batch)
                except (RuntimeError,ValueError) as exc:
                    errors.append({'source':link,'error':str(exc)})
        if not pins:
            raise ValueError('No matching public pin records. Check the full URL, board scope or rendered list.')
        result={'ids':remember(db,row,pins,url),'related_ideas':related,'errors':errors}
        with db:
            record_event(db,row['id'],'pinterest-page',{'source':url,'count':len(result['ids']),'render':render,'errors':errors})
        return result
    kind,key,handle=sources.art_target(url)
    if kind=='search':
        return search(db,row,site,key,start,pages,0,render,steps)
    if kind=='artist':
        result=[];covered=[]
        for page in range(start,start+pages):
            data=sources.portfolio(key,page)
            batch=[p for p in data['data'] if not p.get('hide_as_adult') and not p.get('is_adult_content')]
            store_projects(db,row,[(p['hash_id'],key,p['title'],sources.ART_BASE+'/artwork/'+p['hash_id']) for p in batch])
            for p in batch:
                result.extend(remember(db,row,sources.art_assets(p),sources.ART_BASE+'/artwork/'+p['hash_id']))
            covered.append({'page':page,'projects':len(batch),'reported_total':data.get('total_count')})
            if not data['data']:
                break
        with db:
            record_event(db,row['id'],'portfolio',{'artist':key,'pages':covered})
        return {'ids':result,'pages':covered}
    if kind=='collection':
        if not render:
            raise ValueError('A scoped collection needs --render or verified project links from the visible collection.')
        from public_browser import collection
        links=collection(url,steps)
        projects=[]
        for link,title in links.items():
            typ,code,author=sources.art_target(link)
            if typ=='project':
                projects.append((code,author,title,link))
        store_projects(db,row,projects)
        with db:
            record_event(db,row['id'],'collection',{'source':url,'projects':[p[0] for p in projects],'scroll_budget':steps})
        return {'projects':projects}
    cached=db.execute("SELECT artist FROM projects WHERE code=? AND artist<>'' ORDER BY round_id DESC LIMIT 1",(key,)).fetchone()
    handle=artist or handle or (cached[0] if cached else '')
    try:
        project=sources.project_detail(key,handle,pages)
        pins=sources.art_assets(project)
    except (ValueError,RuntimeError):
        if not render:
            raise
        from public_browser import rendered_art
        pins=rendered_art(key,url,steps)
    return {'ids':remember(db,row,pins,url)}

