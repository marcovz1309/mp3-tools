# -*- coding: utf-8 -*-
"""
New song suggestions based on your own collection.

Random songs from your collection are used as seeds; Last.fm says which songs are
listened to by the same people, Deezer adds the cover and a 30 s preview.
Songs you already have are skipped. The result is an HTML page with 👍 / 👎.
"""
import os, re, json, html, random, time, difflib
from collections import Counter, defaultdict

import core
import i18n
from i18n import T
from mutagen.id3 import ID3

SEEDS = 40
SUGGEST = 60
PER_ARTIST = 2
LOCAL_CHARS = re.compile(r"[čćšžđČĆŠŽĐ]")


# ------------------------------------------------------------------ reading the collection

def first_artist(a):
    a = re.split(r"\s+(?:feat\.?|ft\.?|featuring|x|vs\.?|&|and|y|con|with)\s+|,|/", a or "", flags=re.I)[0]
    return core.clean_search(a)


def read_song(path):
    try:
        tags = ID3(path)
    except Exception:
        tags = None
    artist = core.text(tags, "TPE1") if tags else ""
    title = core.text(tags, "TIT2") if tags else ""
    if not artist or not title or core.generic(title):
        for a, t, al in core.interpretations(path):
            if a and t:
                artist, title = artist or a, t if (not title or core.generic(title)) else title
                break
    return artist, title


def read_collection(src):
    """(artist, title) list from a folder or an .m3u playlist."""
    songs = []
    if os.path.isfile(src) and src.lower().endswith((".m3u", ".m3u8")):
        base = os.path.dirname(src)
        enc = "utf-8" if src.lower().endswith(".m3u8") else "cp1250"
        extinf = ""
        for l in open(src, encoding=enc, errors="replace").read().splitlines():
            l = l.strip().lstrip("﻿")
            if l.startswith("#EXTINF"):
                extinf = l.split(",", 1)[-1]
                continue
            if not l or l.startswith("#"):
                continue
            p = l if os.path.isabs(l) else os.path.join(base, l)
            if os.path.exists(p):
                songs.append(read_song(p))
            elif " - " in extinf:
                a, t = extinf.split(" - ", 1)
                songs.append((a.strip(), t.strip()))
            extinf = ""
    else:
        songs = [read_song(p) for p in core.mp3_files(src)]
    return [(a, t) for a, t in songs if a or t]


# ------------------------------------------------------------------ what you already have

SPLIT_ART = re.compile(r"\s+(?:feat\.?|ft\.?|featuring|x|vs\.?|&|and|y|con|with|i)\s+|,|/|\+", re.I)


def ckey(s):
    """'Don't Cha' = 'Dont Cha', 'AC/DC' = 'ACDC', 'Đorđe' = 'Djordje'."""
    return re.sub(r"[^a-z0-9]", "", core.norm(s))


def all_artists(a):
    out = {ckey(a)} | {ckey(x) for x in SPLIT_ART.split(a or "") if x and x.strip()}
    out.discard("")
    out |= {x[3:] for x in list(out) if x.startswith("the") and len(x) > 6}     # "The Weeknd" = "Weeknd"
    return out


class Owned:
    def __init__(self, songs):
        self.by_title = defaultdict(set)
        genres = "|".join(k for k, g in core.DANCE_GENRES)
        for a, t in songs:
            base = core.VERSION_RE.split(core.clean_search(t))[0]     # a remix means you have the original too
            base = re.split(rf"\b(?:{genres})\b", base, flags=re.I)[0]
            for tk in {ckey(core.clean_search(t)), ckey(t), ckey(base)}:
                if tk and len(tk) >= 3:
                    self.by_title[tk] |= all_artists(a) or {""}
        self.buckets = defaultdict(list)
        for tk in self.by_title:
            self.buckets[tk[:4]].append(tk)

    @staticmethod
    def art_match(mine, theirs):
        for x in theirs:
            for y in mine:
                if x and y and (x == y or (min(len(x), len(y)) >= 4 and (x in y or y in x))
                                or difflib.SequenceMatcher(None, x, y).ratio() >= 0.8):
                    return True
        return False

    def has(self, artist, title):
        theirs = all_artists(artist)
        for tk in {ckey(core.clean_search(title)), ckey(title)}:
            if not tk:
                continue
            mine = self.by_title.get(tk)
            if mine is None:
                for cand in self.buckets.get(tk[:4], ()):
                    if difflib.SequenceMatcher(None, tk, cand).ratio() >= 0.9:
                        mine = self.by_title[cand]
                        break
            if mine is not None and ("" in mine or self.art_match(mine, theirs) or len(tk) >= 14):
                return True
        return False


# ------------------------------------------------------------------ Last.fm / Deezer

LASTFM_FILE = core.data_path("lastfm_key.txt", "lastfm_kljuc.txt")


def read_lastfm_key():
    try:
        k = open(LASTFM_FILE, encoding="utf-8").read().strip()
        return k if len(k) >= 20 else ""
    except Exception:
        return ""


def save_lastfm_key(k):
    with open(LASTFM_FILE, "w", encoding="utf-8") as f:
        f.write(k.strip())


class KeyError_(Exception):
    pass


def lastfm(method, key, **params):
    import requests
    for attempt in range(3):
        core.wait("lastfm", 0.25)
        try:
            r = requests.get("https://ws.audioscrobbler.com/2.0/", timeout=15, headers=core.UA,
                             params={"method": method, "api_key": key, "format": "json", **params})
            js = r.json()
        except Exception as e:
            core.note_error("lastfm", e)
            time.sleep(2)
            continue
        if js.get("error") in (10, 26):
            raise KeyError_(T("Last.fm does not accept the key."))
        if js.get("error") == 29:                    # rate limit
            time.sleep(5)
            continue
        return js
    return {}


def similar_tracks(key, artist, title):
    js = lastfm("track.getsimilar", key, artist=artist, track=title, limit=40, autocorrect=1)
    return [((t.get("artist") or {}).get("name", ""), t.get("name", ""), float(t.get("match") or 0))
            for t in ((js.get("similartracks") or {}).get("track", []) or [])]


def dz(path, params=None):
    return core.get_json("deezer", "https://api.deezer.com/" + path, params or {}, 0.12)


def deezer_track(artist, title):
    js = dz("search", {"q": f'artist:"{artist}" track:"{title}"', "limit": 5})
    for t in js.get("data", []):
        if core.sim(title, t.get("title")) >= 0.8 and core.sim(artist, (t.get("artist") or {}).get("name")) >= 0.7:
            alb = t.get("album") or {}
            return {"cover": alb.get("cover_medium", ""), "album": alb.get("title", ""),
                    "preview": t.get("preview", ""), "link": t.get("link", ""), "id": t.get("id"),
                    "rank": t.get("rank", 0), "album_id": alb.get("id")}
    return None


def album_year(album_id):
    if not album_id:
        return 0
    y = (dz(f"album/{album_id}").get("release_date") or "")[:4]
    return int(y) if y.isdigit() else 0


# ------------------------------------------------------------------ your ratings (👍 / 👎)
# The page saves a ratings file (Downloads). Next time liked songs become seeds and
# rejected ones (and artists rejected twice) are not suggested again.

def load_ratings():
    liked, disliked = {}, {}
    home = os.path.expanduser("~")
    for d in (core.app_dir(), os.path.join(home, "Downloads"), os.path.join(home, "Preuzimanja")):
        try:
            files = [f for f in os.listdir(d) if f.startswith(("mp3alati_ratings", "mp3prijedlozi_ocjene"))
                     and f.endswith(".json")]
        except Exception:
            continue
        for f in files:
            try:
                js = json.load(open(os.path.join(d, f), encoding="utf-8"))
            except Exception:
                continue
            for r in js.get("ratings", js.get("ocjene", [])):
                k = (ckey(r.get("artist", "")), ckey(r.get("title", "")))
                up = r.get("rating", r.get("ocjena")) == "up"
                (liked if up else disliked)[k] = (r.get("artist", ""), r.get("title", ""))
    for k in list(liked):
        disliked.pop(k, None)
    return liked, disliked


def run(src, key, log=print, progress=None, min_year=0, max_year=0, less_known=False, skip_local=False,
        stop=None):
    """Build the suggestions page. Returns the .html path or None."""
    log(T("Reading the collection…"))
    songs = read_collection(src)
    if not songs:
        log(T("No songs found."))
        return None
    every = list(songs)                                 # "already have" also looks at sibling folders
    parent = os.path.dirname(os.path.abspath(src.rstrip("\\/")))
    if os.path.isdir(parent) and os.path.splitdrive(parent)[1] not in ("", "\\", "/"):
        log(T("Also checking what you have in {folder}…", folder=parent))
        every += read_collection(parent)
    owned = Owned(every)

    liked, disliked = load_ratings()
    bad_artists = {a for a, n in Counter(k[0] for k in disliked).items() if n >= 2}
    if liked or disliked:
        log(T("Your ratings: {up} 👍, {down} 👎", up=len(liked), down=len(disliked)))

    pool = list(dict.fromkeys((first_artist(x), core.clean_search(t)) for x, t in songs
                              if x and t and not core.generic(t) and not (skip_local and LOCAL_CHARS.search(x + t))))
    log(T("{n} songs, {m} usable as a starting point.", n=len(songs), m=len(pool)))
    likes = [(first_artist(a), core.clean_search(t)) for a, t in liked.values()]
    seeds = random.sample(likes, min(15, len(likes)))
    seeds += random.sample(pool, min(SEEDS - len(seeds), len(pool)))

    found = {}
    for i, (sa, st) in enumerate(seeds, 1):
        if stop and stop():
            return None
        if progress:
            progress(i, len(seeds) + SUGGEST, f"{sa} - {st}")
        for ta, tt, match in similar_tracks(key, sa, st):
            na, nt = core.norm(first_artist(ta)), core.norm(core.clean_search(tt))
            if not na or not nt or owned.has(ta, tt):
                continue
            ck = (ckey(ta), ckey(tt))
            if ck in liked or ck in disliked or ckey(first_artist(ta)) in bad_artists:
                continue
            if skip_local and LOCAL_CHARS.search(ta + tt):
                continue
            if re.search(r"karaoke|tribute|instrumental|8-bit|lullaby", tt + " " + ta, re.I):
                continue
            it = found.setdefault((na, nt), {"artist": ta, "title": tt, "score": 0.0, "why": []})
            it["score"] += match
            it["why"].append(f"{sa} – {st}")
    if not found:
        log(T("No suggestions (check the internet connection / Last.fm key)."))
        return None

    # songs suggested by several of your songs go first, plus a bit of randomness
    items = sorted(found.values(), key=lambda x: -(x["score"] + 0.15 * len(x["why"]) + random.random() * 0.1))
    pick, per = [], Counter()
    log(T("Getting covers and previews from Deezer…"))
    for it in items:
        if stop and stop():
            return None
        k = core.norm(first_artist(it["artist"]))
        if per[k] >= PER_ARTIST:
            continue
        try:
            d = deezer_track(first_artist(it["artist"]), core.clean_search(it["title"]))
        except Exception:
            d = None
        if less_known and d and d.get("rank", 0) > 700_000:
            continue
        y = 0
        if min_year or max_year:
            y = album_year(d.get("album_id")) if d else 0
            if not y or (min_year and y < min_year) or (max_year and y > max_year):
                continue
        d = d or {"cover": "", "album": "", "preview": "", "link": "", "id": None}
        per[k] += 1
        pick.append({**it, **d, "year": y, "id": d["id"] or f"x{len(pick)}", "why": list(dict.fromkeys(it["why"]))})
        if progress:
            progress(len(seeds) + len(pick), len(seeds) + SUGGEST, f"{it['artist']} - {it['title']}")
        if len(pick) >= SUGGEST:
            break
    if not pick:
        log(T("No suggestion matches the filter (years / less known)."))
        return None

    out = os.path.join(core.app_dir(), f"suggestions_{time.strftime('%Y-%m-%d_%H%M')}.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(render(pick, os.path.basename(src.rstrip("\\/")), len(songs)))
    core.cache_save()
    log(T("Done: {n} suggestions -> {file}", n=len(pick), file=out))
    return out


# ------------------------------------------------------------------ page

def render(pick, src_name, n_songs):
    data = [{"id": p["id"], "title": p["title"], "artist": p["artist"], "album": p["album"], "cover": p["cover"],
             "preview": p["preview"], "link": p["link"], "year": p.get("year") or "", "why": p["why"][:3]}
            for p in pick]
    words = {"lang": i18n.LANG, "title": T("Song suggestions"),
             "sub": T("Based on: {src} ({n} songs)", src=html.escape(src_name), n=n_songs) + " · " + time.strftime("%d.%m.%Y %H:%M"),
             "all": T("All"), "liked": T("I like it"), "save": T("Save ratings"),
             "save_tip": T("The program uses your ratings for the next suggestions"),
             "list": T("Songs you liked - copy and look them up:"), "copy": T("Copy list"),
             "play": T("Listen 30 s"), "up": T("I like it"), "down": T("No, remove"),
             "similar": T("similar to:"), "none": T("You haven't rated anything yet (👍 / 👎)."),
             "saved": T("Saved")}
    page = PAGE.replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
    page = page.replace("__WORDS__", json.dumps(words, ensure_ascii=False).replace("</", "<\\/"))
    for k in ("lang", "title", "sub", "all", "liked", "save", "save_tip", "list", "copy"):
        page = page.replace("{{" + k + "}}", words[k] if k == "sub" else html.escape(words[k]))
    return page


PAGE = r"""<!doctype html>
<html lang="{{lang}}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{title}}</title>
<style>
:root{--bg:#16171a;--panel:#212226;--line:#2e3036;--fg:#ececec;--muted:#9a9ca3;--acc:#1f6aa5;--ok:#2fa572}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.4 "Segoe UI",system-ui,sans-serif}
header{position:sticky;top:0;z-index:5;background:rgba(22,23,26,.95);backdrop-filter:blur(6px);border-bottom:1px solid var(--line);
 padding:12px 20px;display:flex;gap:16px;align-items:center;flex-wrap:wrap}
h1{font-size:18px;margin:0}.sub{color:var(--muted);font-size:13px}
.sp{flex:1}button{background:var(--panel);color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:7px 12px;cursor:pointer;font:inherit}
button:hover{border-color:var(--acc)}button.acc{background:var(--acc);border-color:var(--acc);color:#fff}
.tabs button.on{background:var(--acc);border-color:var(--acc);color:#fff}
main{padding:18px 20px;display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:14px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;overflow:hidden;display:flex;flex-direction:column}
.card.liked{border-color:var(--ok)}.card.hidden{display:none}
.cov{position:relative;aspect-ratio:1;background:#0d0d0f}.cov img{width:100%;height:100%;object-fit:cover;display:block}
.noimg{width:100%;height:100%;display:grid;place-items:center;font-size:64px;color:#3a3c42}
.play{position:absolute;right:10px;bottom:10px;width:46px;height:46px;border-radius:50%;border:0;background:var(--acc);color:#fff;
 font-size:18px;box-shadow:0 4px 14px rgba(0,0,0,.5)}
.play.on{background:var(--ok)}
.body{padding:10px 12px;display:flex;flex-direction:column;gap:4px;flex:1}
.t{font-weight:600}.al{color:var(--muted);font-size:12px}.why{color:var(--muted);font-size:12px;margin-top:2px}
.row{display:flex;gap:6px;padding:0 12px 12px;flex-wrap:wrap}.row a{color:var(--muted);font-size:12px;text-decoration:none;
 border:1px solid var(--line);border-radius:6px;padding:4px 8px}.row a:hover{color:var(--fg);border-color:var(--acc)}
.vote{margin-left:auto;display:flex;gap:6px}.vote button{padding:4px 9px}
#list{display:none;padding:18px 20px}#list textarea{width:100%;min-height:300px;background:var(--panel);color:var(--fg);
 border:1px solid var(--line);border-radius:8px;padding:12px;font:13px/1.5 Consolas,monospace}
</style></head><body>
<header>
 <div><h1>🎵 {{title}}</h1><div class="sub">{{sub}}</div></div>
 <div class="sp"></div>
 <div class="tabs"><button id="tAll" class="on">{{all}}</button> <button id="tLiked">👍 {{liked}} (<span id="nl">0</span>)</button></div>
 <button class="acc" id="saveR" title="{{save_tip}}">💾 {{save}}</button>
</header>
<main id="grid"></main>
<section id="list"><p class="sub">{{list}}</p>
 <textarea id="ta" readonly></textarea><p><button class="acc" id="copy">📋 {{copy}}</button></p></section>
<script>
const DATA=__DATA__, W=__WORDS__;
const K="mp3alati_ratings";let st={};try{st=JSON.parse(localStorage.getItem(K)||"{}")}catch(e){}
const save=()=>{try{localStorage.setItem(K,JSON.stringify(st))}catch(e){}};
const grid=document.getElementById("grid");let cur=null;
DATA.forEach(d=>{
 const c=document.createElement("div");c.className="card";c.dataset.id=d.id;
 const q=encodeURIComponent(d.artist+" "+d.title);
 const yt="https://www.youtube.com/results?search_query="+q, dzl=d.link||("https://www.deezer.com/search/"+q);
 c.innerHTML=`<div class="cov">${d.cover?`<img loading="lazy" src="${d.cover}" alt="">`:`<div class="noimg">♪</div>`}<button class="play" title="${W.play}">▶</button></div>
 <div class="body"><div class="t"></div><div class="a"></div><div class="al"></div><div class="why"></div></div>
 <div class="row"><a target="_blank" href="${dzl}">Deezer</a><a target="_blank" href="${yt}">YouTube</a>
 <div class="vote"><button class="up" title="${W.up}">👍</button><button class="dn" title="${W.down}">👎</button></div></div>`;
 c.querySelector(".t").textContent=d.title;c.querySelector(".a").textContent=d.artist;
 c.querySelector(".al").textContent=d.album+(d.year?" · "+d.year:"");c.querySelector(".why").textContent=W.similar+" "+d.why.join(" · ");
 const au=new Audio();au.preload="none";if(d.preview)au.src=d.preview;const pb=c.querySelector(".play");
 if(!d.preview)pb.style.display="none";
 pb.onclick=()=>{if(cur&&cur!==au){cur.pause();}if(au.paused){au.play();cur=au;}else au.pause()};
 au.onplay=()=>{document.querySelectorAll(".play.on").forEach(b=>{b.classList.remove("on");b.textContent="▶"});pb.classList.add("on");pb.textContent="❚❚"};
 au.onpause=au.onended=()=>{pb.classList.remove("on");pb.textContent="▶"};
 c.querySelector(".up").onclick=()=>{st[d.id]=st[d.id]==="up"?undefined:"up";save();paint()};
 c.querySelector(".dn").onclick=()=>{st[d.id]="dn";au.pause();save();paint()};
 grid.appendChild(c);
});
let tab="all";
function paint(){
 let nl=0;
 document.querySelectorAll(".card").forEach(c=>{const s=st[c.dataset.id];c.classList.toggle("liked",s==="up");
  if(s==="up")nl++;c.classList.toggle("hidden",s==="dn"||(tab==="liked"&&s!=="up"))});
 document.getElementById("nl").textContent=nl;
 document.getElementById("ta").value=DATA.filter(d=>st[d.id]==="up").map(d=>d.artist+" - "+d.title).join("\n");
 document.getElementById("list").style.display=tab==="liked"?"block":"none";
}
document.getElementById("tAll").onclick=()=>{tab="all";tAll.classList.add("on");tLiked.classList.remove("on");paint()};
document.getElementById("tLiked").onclick=()=>{tab="liked";tLiked.classList.add("on");tAll.classList.remove("on");paint()};
document.getElementById("copy").onclick=()=>{const t=document.getElementById("ta");t.select();
 (navigator.clipboard?navigator.clipboard.writeText(t.value):Promise.reject()).catch(()=>document.execCommand("copy"))};
document.getElementById("saveR").onclick=()=>{
 const r=DATA.filter(d=>st[d.id]).map(d=>({artist:d.artist,title:d.title,rating:st[d.id]}));
 if(!r.length){alert(W.none);return}
 const blob=new Blob([JSON.stringify({ratings:r},null,1)],{type:"application/json"});
 const a=document.createElement("a");a.href=URL.createObjectURL(blob);
 a.download="mp3alati_ratings_"+new Date().toISOString().slice(0,16).replace(/[:T]/g,"-")+".json";
 document.body.appendChild(a);a.click();a.remove();
 document.getElementById("saveR").textContent="✔ "+W.saved+" ("+r.length+")";
};
paint();
</script></body></html>"""

