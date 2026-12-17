#!/usr/bin/env python3
"""Build WOW TV's compact channel data from the famelack-data dataset (MIT).

usage: build_data.py <famelack-data dir> <output dir>
env PROBE=1  -> also test every TV stream and drop the ones that don't answer.
"""
import json, os, sys, glob, time, shutil, concurrent.futures as cf, urllib.request, urllib.error, ssl

SRC, OUT = sys.argv[1], sys.argv[2]
PROBE = os.environ.get('PROBE') == '1'
ORIGIN = 'https://kimseunghwa102.github.io'
BAD = ('xxx', 'adult', 'erotic', 'porn')
KINDS = {'tv': 'tv', 'radio': 'radio', 'webcams': 'cam'}

def load(p):
    with open(p, encoding='utf-8') as f:
        return json.load(f)

def probe(url):
    """0 = dead, 1 = plays only with native HLS (no CORS), 2 = plays everywhere."""
    req = urllib.request.Request(url, headers={
        'Origin': ORIGIN, 'Referer': ORIGIN + '/',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'})
    try:
        with urllib.request.urlopen(req, timeout=12, context=ssl.create_default_context()) as r:
            if r.status != 200:
                return 0
            head = r.read(4096)
            if b'#EXTM3U' not in head[:1024] and b'#EXTINF' not in head and b'#EXT-X' not in head:
                return 0
            acao = r.headers.get('Access-Control-Allow-Origin', '')
            return 2 if acao in ('*', ORIGIN) else 1
    except Exception:
        return 0

def yt_probe(url):
    """YouTube's public oEmbed lookup: 1 = can play inside other sites, 0 = embedding off or video gone, None = can't tell."""
    vid = url.rstrip('/').split('/')[-1].split('?')[0]
    q = urllib.request.Request('https://www.youtube.com/oembed?format=json&url=https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3D' + vid,
                               headers={'User-Agent': 'Mozilla/5.0 (compatible; WOWTV-channel-check)'})
    try:
        with urllib.request.urlopen(q, timeout=12, context=ssl.create_default_context()) as r:
            return 1 if r.status == 200 else None
    except urllib.error.HTTPError as err:
        return 0 if err.code in (401, 403, 404) else None
    except Exception:
        return None

def compact(e, cats, with_cc=False):
    s = e.get('sources', {})
    o = {'i': e['nanoid'], 'n': e['name'].strip()}
    if s.get('streams'): o['s'] = s['streams']
    if s.get('youtube'): o['y'] = s['youtube']
    if e.get('languages'): o['l'] = e['languages']
    c = cats.get(e['nanoid'])
    if c: o['c'] = c
    if e.get('isGeoBlocked'): o['g'] = 1
    if with_cc: o['k'] = e.get('country', '')
    return o

def main():
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    meta = {'updated': time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime()), 'probed': PROBE,
            'countries': {}, 'count': {}, 'genres': {}}
    for cc, m in load(os.path.join(SRC, 'tv', 'countries_metadata.json')).items():
        meta['countries'][cc.lower()] = [m.get('country', cc), m.get('timeZone', '')]
    for src_kind, kind in KINDS.items():
        base = os.path.join(SRC, src_kind)
        cats = {}
        genre_entries = {}
        for f in sorted(glob.glob(os.path.join(base, 'categories', '*.json'))):
            g = os.path.basename(f)[:-5]
            if g in ('all', 'lgbtq'):
                continue
            for e in load(f):
                cats.setdefault(e['nanoid'], [])
                if g not in cats[e['nanoid']]:
                    cats[e['nanoid']].append(g)
                genre_entries.setdefault(g, []).append(e)
        per = {}
        for f in sorted(glob.glob(os.path.join(base, 'countries', '*.json'))):
            cc = os.path.basename(f)[:-5].lower()
            rows = [e for e in load(f) if not any(b in e['name'].lower() for b in BAD)]
            if rows:
                per[cc] = rows
        # optional reachability check for TV streams
        status = {}
        ytst = {}
        if PROBE and kind == 'tv':
            urls = {u for rows in per.values() for e in rows for u in e.get('sources', {}).get('streams', [])}
            with cf.ThreadPoolExecutor(64) as ex:
                for u, st in zip(urls, ex.map(probe, urls)):
                    status[u] = st
            ok = sum(1 for v in status.values() if v)
            print(f'probe: {ok}/{len(status)} streams answered', flush=True)
        if PROBE and any(e.get("sources", {}).get("youtube") for rows in per.values() for e in rows):
            yurls = {u for rows in per.values() for e in rows for u in e.get('sources', {}).get('youtube', [])}
            with cf.ThreadPoolExecutor(8) as ex:
                for u, st in zip(yurls, ex.map(yt_probe, yurls)):
                    ytst[u] = st
            known = [v for v in ytst.values() if v is not None]
            bad = sum(1 for v in known if v == 0)
            print(f'youtube: {len(known)}/{len(ytst)} checked, {bad} blocked or gone', flush=True)
            if not known or bad > len(known) * 0.6:
                print('youtube check looks unreliable from here, keeping all YouTube channels', flush=True)
                ytst.clear()
        dead = set()
        lenient = set()
        if status:
            for cc, rows in per.items():
                judged = [e for e in rows if e.get('sources', {}).get('streams') and not e.get('isGeoBlocked') and not e.get('sources', {}).get('youtube')]
                if len(judged) >= 5:
                    alive = sum(1 for e in judged if any(status.get(u) for u in e['sources']['streams']))
                    if alive / len(judged) < 0.4:
                        lenient.add(cc)  # most streams fail from here: likely blocked for this checker's region, not dead
            if lenient:
                print('lenient (region-blocked for the checker?):', ' '.join(sorted(lenient)), flush=True)
        def keep(e):
            s = e.get('sources', {})
            yt = s.get('youtube') or []
            if ytst and yt:
                yt = [u for u in yt if ytst.get(u) != 0]  # drop videos that can't play inside our page
                if not yt and not s.get('streams'):
                    dead.add(e['nanoid'])
                    return None
                e = dict(e); s = dict(s); e['sources'] = s
                if yt: s['youtube'] = yt
                else: s.pop('youtube', None)
            if not status or not s.get('streams'):
                return e
            good = [u for u in s['streams'] if status.get(u)]
            if not good:
                if e.get('isGeoBlocked') or s.get('youtube') or e.get('country', '').lower() in lenient:
                    return e  # can't judge geo-blocked streams from one place
                dead.add(e['nanoid'])
                return None
            e = dict(e); e['sources'] = dict(s); e['sources']['streams'] = good
            if all(status[u] == 1 for u in good):
                e['_native'] = 1
            return e
        out_dir = os.path.join(OUT, kind)
        os.makedirs(out_dir, exist_ok=True)
        counts = {}
        for cc, rows in per.items():
            items = []
            for e in rows:
                e2 = keep(e)
                if e2 is None:
                    continue
                o = compact(e2, cats)
                if e2.get('_native'): o['x'] = 1
                items.append(o)
            items.sort(key=lambda o: (o.get('g', 0), o['n'].lower()))
            if items:
                counts[cc] = len(items)
                with open(os.path.join(out_dir, cc + '.json'), 'w', encoding='utf-8') as f:
                    json.dump(items, f, ensure_ascii=False, separators=(',', ':'))
        gdir = os.path.join(OUT, kind + '-genre')
        os.makedirs(gdir, exist_ok=True)
        gcount = {}
        for g, rows in genre_entries.items():
            items = []
            seen = set()
            for e in rows:
                if e['nanoid'] in dead or e['nanoid'] in seen or any(b in e['name'].lower() for b in BAD):
                    continue
                seen.add(e['nanoid'])
                e2 = keep(e)
                if e2 is None:
                    continue
                o = compact(e2, cats, with_cc=True)
                if e2.get('_native'): o['x'] = 1
                items.append(o)
            items.sort(key=lambda o: (o.get('g', 0), o['n'].lower()))
            if items:
                gcount[g] = len(items)
                with open(os.path.join(gdir, g + '.json'), 'w', encoding='utf-8') as f:
                    json.dump(items, f, ensure_ascii=False, separators=(',', ':'))
        meta['count'][kind] = counts
        meta['genres'][kind] = dict(sorted(gcount.items(), key=lambda kv: -kv[1]))
        print(kind, sum(counts.values()), 'entries in', len(counts), 'countries;', len(dead), 'dropped', flush=True)
    with open(os.path.join(OUT, 'meta.json'), 'w', encoding='utf-8') as f:
        json.dump(meta, f, ensure_ascii=False, separators=(',', ':'))
    shutil.copy(os.path.join(SRC, 'LICENSE'), os.path.join(OUT, 'LICENSE-famelack-data.txt'))

main()
