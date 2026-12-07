#!/usr/bin/env python3
"""General pipeline: feed + per-distance starts (JSON-LD / mdash-list / prose) -> merge."""
import json, re, sys, datetime as dt, urllib.request
from collections import defaultdict
sys.path.insert(0,'/Users/garyjohnson/.pi/agent/skills/race-calendar-to-ics/scripts')
from merge import collapse
from prosestart import parse as parse_mdash, parse_start_time_field, parse_inline_starts, parse_tiles
from ics_build import distance_tag
from zoneinfo import ZoneInfo

TZ=ZoneInfo("America/New_York")
UA={"User-Agent":"Mozilla/5.0"}
def fetch(u): return urllib.request.urlopen(urllib.request.Request(u,headers=UA),timeout=45).read().decode('utf-8','replace')
def nodes(html):
    out=[]
    for m in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', html, re.S):
        try: d=json.loads(m)
        except: continue
        for n in (d if isinstance(d,list) else [d]):
            if isinstance(n,dict) and n.get('@type')=='SportsEvent': out.append(n)
    return out
def miles(label):
    """Miles from a raw distance label, or None if it isn't a distance.

    Delegates normalisation to ics_build.distance_tag so the adapter and the ICS
    emitter can never disagree ("Back Half 50 Mile" is 50mi, not a half).
    """
    if not label:
        return None
    tag = distance_tag(label)
    if not tag:
        return None
    m = re.match(r'(\d+(?:\.\d+)?)(K|mi)$', tag)
    if m:
        v = float(m.group(1))
        return round(v * 0.621371, 2) if m.group(2) == 'K' else v
    return {'Half': 13.1, 'Full': 26.2}.get(tag)


def miles_from_feed(label):
    return miles(label)


def clean_inline_label(ctx):
    """Inline prose context is noisy; keep a short trailing fragment that looks
    like a race label (distance words), else empty so the feed label is used."""
    if not ctx: return ''
    c=re.sub(r'\s+',' ',ctx).strip()
    # prefer a trailing "<something> <distance>" fragment
    m=re.search(r'([A-Za-z0-9][A-Za-z0-9 \'\-]{2,30}?(?:\d+(?:\.\d+)?\s*(?:K|Mile|Miler|Marathon)|Marathon|Half Marathon))\s*$', c, re.I)
    if m: return m.group(1).strip()
    return ''

feed=json.load(open('calendar.json'))['items']
byk=defaultdict(list)
for it in feed:
    for dd in it['distances']:
        byk[(it['name'],it['date'],it['location'],it['register_url'])].append(dd['label'])

cache={}; out=[]; unresolved=[]
for (name,date,loc,url),labels in byk.items():
    if name=='Full On CVNP': continue
    if url not in cache: cache[url]=fetch(url)
    h=cache[url]
    starts=[]   # (datetime, label)
    # A) JSON-LD timed nodes for this date
    for n in nodes(h):
        sd=n.get('startDate','')
        if 'T' in sd and sd.startswith(date):
            lbl=re.sub(r'\s*-\s*(Saturday|Sunday).*$','',n.get('name',''),flags=re.I).strip()
            starts.append((dt.datetime.fromisoformat(sd.replace('Z','+00:00')), lbl))
    # B) Event tiles: authoritative name -> official start pairing.
    # Tiles are NOT date-scoped: a series page lists every date's tile in one
    # response ("10 Mile - Saturday" AND "10 Mile - Sunday"). When a tile name
    # carries a weekday, keep it only if that weekday matches this event's date.
    tiles=parse_tiles(h,date)
    if tiles:
        want=dt.date.fromisoformat(date).strftime('%A').lower()
        def weekday_of(nm):
            mm=re.search(r'\b(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b', nm, re.I)
            return mm.group(1).lower() if mm else None
        marked=[t for t in tiles if weekday_of(t['name'])]
        # If ANY tile names a weekday, this is a multi-day series page and only
        # tiles marked for today (or unmarked but not contradicted) are valid.
        for t in tiles:
            mi=miles(t['name'])
            if mi is None or mi < 3.1068: continue
            wd=weekday_of(t['name'])
            if wd and wd!=want: continue
            if not wd and marked:
                # An unmarked tile on a weekday-marked page is ambiguous: it is
                # usually a race that runs both/all days. Accept it only if no
                # tile is marked for today (otherwise Saturday's 50K leaks into
                # Sunday and its earlier gun wins).
                if any(weekday_of(x['name'])==want for x in marked):
                    continue
            starts.append((dt.datetime.fromisoformat(f"{date}T{t['times'][-1]}:00").replace(tzinfo=TZ), t['name']))
    # C) mdash list (per-distance, site-wide)
    for r in parse_mdash(h):
        if r['date']==date:
            starts.append((dt.datetime.fromisoformat(f"{r['date']}T{r['time']}:00").replace(tzinfo=TZ), r['name']))
    # D) Start Time: field or inline "<t> start" (only if nothing better)
    if not starts:
        for r in parse_start_time_field(h,date):
            starts.append((dt.datetime.fromisoformat(f"{date}T{r['time']}:00").replace(tzinfo=TZ), ''))
    if not starts:
        for r in parse_inline_starts(h,date):
            lbl=clean_inline_label(r['name'])
            starts.append((dt.datetime.fromisoformat(f"{date}T{r['time']}:00").replace(tzinfo=TZ), lbl))
    # dedupe by (time,label)
    seen=set(); ded=[]
    for s,l in sorted(starts,key=lambda x:x[0]):
        if (s,l) in seen: continue
        seen.add((s,l)); ded.append((s,l))
    races=[]
    have=[(s,l,miles(l)) for s,l in ded]
    have=[x for x in have if x[2] is not None and x[2]>=3.1068]
    if have:
        for s,l,mi in have:
            races.append({'name':name,'start':s,'miles':mi,'label':l or f'{mi:g}mi','location':loc,'url':url})
    else:
        # no per-distance info: fall back to feed labels, longest first
        times=sorted({s for s,_ in ded})
        ds=sorted([(l,miles(l)) for l in labels if miles(l) and miles(l)>=3.1068], key=lambda x:-x[1])
        for i,(l,mi) in enumerate(ds):
            if not times: break
            races.append({'name':name,'start':times[min(i,len(times)-1)],'miles':mi,'label':l,'location':loc,'url':url})
    if not races:
        unresolved.append((name,date)); continue
    out.extend(collapse(races))

ser=[{**r,'start':r['start'].isoformat(),'end':r['end'].isoformat()} for r in out]
json.dump(ser,open('records_final.json','w'),indent=1)
print(f'{len(out)} events, {len(unresolved)} unresolved: {unresolved}')
for r in sorted(out,key=lambda x:x['start']):
    mf=' ['+', '.join(r['merged_from'])+']' if r.get('merged_from') else ''
    print(f"  {r['start'].strftime('%a %Y-%m-%d %H:%M')} -> {r['end'].strftime('%H:%M')} ({int((r['end']-r['start']).total_seconds()//60)}m) {r['name'][:24]:<24} {r.get('miles')}mi{mf}")
