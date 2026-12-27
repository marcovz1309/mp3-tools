# -*- coding: utf-8 -*-
"""Cover candidates for the review screen (several pictures per song to choose from)."""
import io, re, urllib.parse
from concurrent.futures import ThreadPoolExecutor

import requests
from PIL import Image

import core
from edition import FEATURES

SURE = 1.8          # score needed to save without asking (max ~2.6)
THUMB = 150
MAX_CANDS = 12


def score_song(artist, title, album, ga, gt, gal):
    ts = core.sim(title, gt) if title else 0.7
    as_ = core.sim(artist, ga) if artist else 0.7
    if ts < 0.6 or as_ < 0.5:
        return None
    s = ts + as_ - core.version_penalty(title, gt) - core.version_penalty((title or "") + " " + (album or ""), gal)
    s -= min(0.15, 0.3 * core.album_penalty(album, gal))
    if album:
        s += 0.6 * core.sim(album, gal)
    return s


def score_album(artist, album, ga, gal):
    als = core.sim(album, gal)
    if als < 0.7:
        return None
    as_ = core.sim(artist, ga) if artist else 0
    if artist and as_ < 0.5 and not core.is_various(ga):
        return None
    return als + as_ + 0.3 - min(0.15, 0.3 * core.album_penalty(album, gal))


def cands_itunes(artist, title, album):
    out = []
    url = "https://itunes.apple.com/search"

    def add(it, s):
        art = it.get("artworkUrl100") or ""
        if s is not None and art:
            out.append({"src": "iTunes", "album": it.get("collectionName", ""), "artist": it.get("artistName", ""),
                        "year": (it.get("releaseDate") or "")[:4], "genre": it.get("primaryGenreName", ""),
                        "score": s, "thumb": art.replace("100x100bb", "200x200bb"),
                        "full": art.replace("100x100bb", "600x600bb"), "key": "it" + str(it.get("collectionId"))})
    if title:
        js = core.get_json("itunes", url, {"term": f"{artist} {title}".strip(), "entity": "song", "limit": 25}, 3.0)
        for it in js.get("results", []):
            add(it, score_song(artist, title, album, it.get("artistName"), it.get("trackName"), it.get("collectionName")))
    if album:
        js = core.get_json("itunes", url, {"term": album, "entity": "album", "limit": 15}, 3.0)
        for it in js.get("results", []):
            add(it, score_album(artist, album, it.get("artistName"), it.get("collectionName")))
    return out


def cands_deezer(artist, title, album):
    out = []

    def add(alb, ga, s):
        if s is not None and alb.get("cover_medium"):
            out.append({"src": "Deezer", "album": alb.get("title", ""), "artist": ga, "year": "", "genre": "",
                        "score": s, "thumb": alb.get("cover_medium"), "full": alb.get("cover_xl") or alb.get("cover_big"),
                        "key": "dz" + str(alb.get("id")), "dz_album": alb})
    if title:
        for q in dict.fromkeys([f"{artist} {title}".strip(), title]):      # title alone too (Djordje / Đorđe)
            js = core.get_json("deezer", "https://api.deezer.com/search", {"q": q, "limit": 25}, 0.3)
            for it in js.get("data", []):
                add(it["album"], it["artist"]["name"],
                    score_song(artist, title, album, it["artist"]["name"], it.get("title"), it["album"].get("title")))
            if len(out) >= 3:
                break
    if album:
        js = core.get_json("deezer", "https://api.deezer.com/search/album", {"q": album, "limit": 15}, 0.3)
        for it in js.get("data", []):
            add(it, it["artist"]["name"], score_album(artist, album, it["artist"]["name"], it.get("title")))
    return out


def cands_spotify(artist, title, album):
    out = []
    if not core.spotify_token():
        return out

    def add(alb, ga, s):
        img = core.sp_img(alb)
        if s is None or not img:
            return
        imgs = sorted(alb.get("images") or [], key=lambda i: i.get("width") or 0)
        thumb = next((i["url"] for i in imgs if (i.get("width") or 0) >= 250), img)
        out.append({"src": "Spotify", "album": alb.get("name", ""), "artist": ga,
                    "year": (alb.get("release_date") or "")[:4], "genre": "", "score": s,
                    "thumb": thumb, "full": img, "key": "sp" + alb.get("id", "")})
    if title:
        for q in dict.fromkeys([f"{artist} {title}".strip(), title]):
            js = core.sp_get("search", {"q": q, "type": "track", "limit": 20})
            for it in (js.get("tracks") or {}).get("items") or []:
                add(it["album"], core.sp_names(it),
                    score_song(artist, title, album, core.sp_names(it), it.get("name"), it["album"].get("name")))
            if len(out) >= 3:
                break
    if album:
        js = core.sp_get("search", {"q": f"{artist} {album}".strip(), "type": "album", "limit": 10})
        for it in (js.get("albums") or {}).get("items") or []:
            add(it, core.sp_names(it), score_album(artist, album, core.sp_names(it), it.get("name")))
    return out


def cands_mb(artist, title, album, limit=4):
    out = []
    if not title:
        return out
    q = f'recording:"{core.clean_search(title)}"' + (f' AND artist:"{core.clean_search(artist)}"' if artist else "")
    js = core.get_json("mb", "https://musicbrainz.org/ws/2/recording/", {"query": q, "fmt": "json", "limit": 10}, 1.3)
    seen = set()
    for rec in js.get("recordings", []):
        ga = core._mb_artist(rec)
        s = score_song(artist, title, album, ga, rec.get("title"), "")
        if s is None:
            continue
        for rel in rec.get("releases", [])[:3]:
            rg = (rel.get("release-group") or {}).get("id") or rel["id"]
            if rg in seen:
                continue
            seen.add(rg)
            thumb = f"https://coverartarchive.org/release/{rel['id']}/front-250"
            core.wait("caa", 0.4)
            try:
                if requests.head(thumb, headers=core.UA, timeout=10, allow_redirects=True).status_code != 200:
                    continue
            except Exception:
                continue
            out.append({"src": "MusicBrainz", "album": rel.get("title", ""), "artist": ga,
                        "year": (rel.get("date") or "")[:4], "genre": "",
                        "score": s + 0.6 * core.sim(album, rel.get("title")) - core.version_penalty(title, rel.get("title")),
                        "thumb": thumb, "full": f"https://coverartarchive.org/release/{rel['id']}/front-500",
                        "key": "mb" + rg})
            if len(out) >= limit:
                return out
    return out


WIKI_LANGS = ("hr", "sr", "bs", "en", "de")


def wiki_images(artist, title, album, n=4):
    """Album/single pictures from the Wikipedia infobox (no key needed)."""
    out, seen = [], set()
    qs = ([f"{album} {artist} album".strip()] if album else []) + ([f"{title} {artist}".strip()] if title else [])
    for lang in WIKI_LANGS:
        for q in qs:
            try:
                core.wait("wiki", 0.2)
                r = requests.get(f"https://{lang}.wikipedia.org/w/api.php", headers=core.UA, timeout=12, params={
                    "action": "query", "format": "json", "generator": "search", "gsrsearch": q, "gsrlimit": 3,
                    "prop": "pageimages", "piprop": "original|thumbnail", "pithumbsize": 300, "pilicense": "any"})
                pages = (r.json().get("query") or {}).get("pages") or {}
            except Exception:
                continue
            for p in sorted(pages.values(), key=lambda p: p.get("index", 9)):
                img = (p.get("original") or {}).get("source", "")
                pt = p.get("title", "")
                if not img or img in seen or not re.search(r"\.(jpe?g|png)$", img, re.I):
                    continue
                if max(core.sim(album, pt) if album else 0, core.sim(title, pt) if title else 0) < 0.6:
                    continue
                seen.add(img)
                out.append({"src": f"Wikipedia {lang}", "caption": pt[:30], "web": True, "album": "", "score": 0,
                            "thumb": (p.get("thumbnail") or {}).get("source", img), "full": img, "key": "wiki" + img})
                if len(out) >= n:
                    return out
        if out:
            return out
    return out


def web_images(query, n=3):
    """Image search via DuckDuckGo (unofficial, personal edition only)."""
    if not FEATURES["web_search"]:
        return []
    sess = requests.Session()
    sess.headers.update({**core.BROWSER, "Referer": "https://duckduckgo.com/"})
    r = sess.get("https://duckduckgo.com/", params={"q": query, "iax": "images", "ia": "images"}, timeout=8)
    m = re.search(r"vqd=[\"']?([\d-]+)", r.text)
    if not m:
        raise RuntimeError("DuckDuckGo: no answer")
    r = sess.get("https://duckduckgo.com/i.js", timeout=8,
                 params={"l": "wt-wt", "o": "json", "q": query, "vqd": m.group(1), "f": ",,,,,", "p": "1"})
    r.raise_for_status()
    out = []
    for it in r.json().get("results", []):
        w, h = it.get("width") or 0, it.get("height") or 0
        if w and h and (min(w, h) < 200 or abs(w - h) / max(w, h) > 0.25):
            continue                                       # too small or not square -> not a cover
        dom = urllib.parse.urlparse(it.get("url", "")).netloc.replace("www.", "")
        out.append({"src": "Web", "caption": dom[:26] + (f"\n{w}×{h}" if w else ""), "web": True, "album": "",
                    "score": 0, "thumb": it.get("thumbnail"), "full": it.get("image"), "key": "web" + it.get("image", "")})
        if len(out) >= n:
            break
    return out


def find_candidates(queries, thumbs=True):
    """queries = [(artist, title, album), ...]. Returns sorted candidates."""
    allc = {}
    for artist, title, album in queries:
        a, t, al = core.clean_search(artist), core.clean_search(title), core.clean_search(album)
        for fn in (cands_deezer, cands_spotify, cands_itunes):
            if fn is cands_itunes and sum(1 for c in allc.values() if c["score"] >= SURE) >= 2:
                continue                                   # good hits already, iTunes is slow
            try:
                for c in fn(a, t, al):
                    if not a:
                        c["score"] -= 0.5                  # no artist -> less reliable
                    if c["key"] not in allc or allc[c["key"]]["score"] < c["score"]:
                        allc[c["key"]] = c
            except Exception as e:
                core.note_error(fn.__name__, f"{type(e).__name__}: {e}")
        if len(allc) < 6:
            try:
                for c in cands_mb(a, t, al):
                    allc.setdefault(c["key"], c)
            except Exception:
                pass
        if len(allc) >= MAX_CANDS:
            break

    def rank(c):                                           # equal hits: older release (original) first
        y = str(c.get("year") or "")[:4]
        return -(c["score"] - (0.002 * (int(y) - 1950) if y.isdigit() and int(y) > 1950 else 0.05))
    res = sorted(allc.values(), key=rank)[:MAX_CANDS]
    if thumbs and not any(c["score"] >= SURE for c in res):
        artist, title, album = queries[0]
        alb = core.clean_search(album) or next((c["album"] for c in res if c.get("album")), "")
        try:
            res += wiki_images(core.clean_search(artist), core.clean_search(title), alb)
        except Exception:
            pass
    if thumbs:
        load_thumbs(res)
    return res


def fetch_thumb(url):
    for hdr in (core.BROWSER, core.UA):
        try:
            r = requests.get(url, headers=hdr, timeout=6)
            if r.status_code == 200:
                im = Image.open(io.BytesIO(r.content)).convert("RGB")
                im.thumbnail((THUMB, THUMB))
                return im
            core.note_error("thumb", f"HTTP {r.status_code} {url[:80]}")
            if r.status_code not in (401, 403):
                return None
        except Exception as e:
            core.note_error("thumb", f"{type(e).__name__}: {e}")
            return None
    return None


def load_thumbs(cands):
    todo = [c for c in cands if "thumb_img" not in c and c.get("thumb")]
    if todo:
        with ThreadPoolExecutor(8) as ex:
            for c, im in zip(todo, ex.map(lambda c: fetch_thumb(c["thumb"]), todo)):
                c["thumb_img"] = im

