# -*- coding: utf-8 -*-
"""
Tagging core: cleans MP3 tags, finds album art and missing info online,
keeps a backup of the original tags, and can level loudness (MP3Gain style).

CLI:  python core.py "D:\\Music" [--dry] [--force] [--no-rename] [--restore] [--loudness]
"""
import os, re, io, sys, json, time, difflib, argparse, unicodedata, threading, atexit
import requests
from PIL import Image
from mutagen.id3 import ID3, ID3NoHeaderError, APIC, TIT2, TPE1, TALB, TDRC, TCON, TRCK
from mutagen.mp3 import MP3

from edition import FEATURES, APP_NAME, VERSION
from i18n import T

UA = {"User-Agent": f"MP3Tools/{VERSION} ( music tagging tool; python-requests )"}
BROWSER = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"}
COVER_PX = 500
COVER_MAX_BYTES = 200_000
cover_cache, search_cache, last_call = {}, {}, {}


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def data_path(name, legacy=None):
    """File next to the program. Old (Croatian) file names from v1 are picked up once."""
    p = os.path.join(app_dir(), name)
    if legacy and not os.path.exists(p):
        old = os.path.join(app_dir(), legacy)
        if os.path.exists(old):
            try:
                os.replace(old, p)
            except Exception:
                return old
    return p


LOG_NAME, CHANGES_NAME, RENAMES_NAME = "mp3alati_log.txt", "mp3alati_changes.txt", "mp3alati_renamed.txt"

# ---------------------------------------------------------------- text cleanup

DOMAINS = r"com|net|org|info|biz|ru|hr|ba|rs|si|me|to|cc|tv|fm|in|eu|pl|de|uk|ws|su|cz|sk|hu|ro|bg|ua|mk|al|io|xyz|club|top|site|online|mobi"
URL_RE = re.compile(
    rf"(https?://[^\s\])}}]+|www\.[^\s\])}}]+|\b[\w-]+(\.[\w-]+)*\.({DOMAINS})\b(/[^\s\])}}]*)?)", re.I)
AD_RE = re.compile(
    r"\b(downloaded|ripped|encoded|uploaded|converted|brought to you|visit us|free download)\b[^()\[\]]*"
    r"|\b(official\s+(music\s+)?(video|audio)|lyrics?\s+video|music\s+video|\d{2,3}\s?kbps|hq)\b", re.I)
# frames that are almost always junk: comments, links, encoder, private data
DROP_PREFIX = ("COMM", "W", "PRIV", "TENC", "TSSE", "TCOP", "USER", "TOWN", "GEOB")


def strip_ads(s):
    """Remove links and ad text, keep things like (Remix) or (Live)."""
    if not s:
        return ""
    s = URL_RE.sub(" ", s)
    s = AD_RE.sub(" ", s)
    s = re.sub(r"\(\s*[-–:|.]*\s*\)|\[\s*[-–:|.]*\s*\]|\{\s*\}", " ", s)
    s = s.replace("_", " ")
    s = re.sub(r"\s+", " ", s)
    return s.strip(" -–_.|:,")


def clean_search(s):
    """Aggressive cleanup, used only for searching."""
    s = strip_ads(s)
    s = re.sub(r"\(.*?\)|\[.*?\]|\{.*?\}", " ", s)
    s = re.sub(r"\b(feat|ft|featuring)\b\.?.*", "", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip(" -–_.")


SPECIAL = {"ß": "ss", "ø": "o", "ł": "l", "æ": "ae", "œ": "oe", "ð": "d", "þ": "th", "ı": "i"}


def fold(s, dj="dj"):
    s = (s or "").lower().replace("đ", dj)
    s = "".join(SPECIAL.get(c, c) for c in s)
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


def norm(s, dj="dj"):
    s = fold(clean_search(s), dj).replace("&", " and ")
    s = re.sub(r"(\d)([a-z])", r"\1 \2", s)
    return re.sub(r"[^\w]+", " ", s).strip()


def _sim(a, b):
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if (a in b or b in a) and min(len(a), len(b)) >= 4:
        return 0.95
    return difflib.SequenceMatcher(None, a, b).ratio()


def sim(a, b):
    # "Djordje" and "Dorde" should both match "Đorđe"
    return max(_sim(norm(a, "dj"), norm(b, "dj")), _sim(norm(a, "d"), norm(b, "d")))


def is_various(name):
    return norm(name) in ("various artists", "various", "va", "soundtrack", "original soundtrack")


# ---------------------------------------------------------------- file names

VERSION_RE = re.compile(
    r"\b(remix|rmx|cover|version|verzija|mix|edit|bachata|acoustic|karaoke|instrumental|bootleg|mashup)\b", re.I)
OTHER_RE = re.compile(
    r"\b(live|uživo|remix|rmx|karaoke|tribute|cover|instrumental|acoustic|"
    r"hits|best of|greatest|collection|anthology|essential|kolekcija|zbirka)\b", re.I)
COMP_RE = re.compile(
    r"\b(christmas|xmas|navidad|weihnacht|bo[žz]i[ćc]|limited|deluxe|anniversary|remaster(ed)?|expanded|"
    r"hits|greatest|best of|the best|very best|collection|anthology|essential|essentials|ultimate|"
    r"gold|platinum|party|playlist|now that|bravo|vol\.?|volume|various|compilation|kolekcija|zbirka|"
    r"najve[ćc]i|hitovi|zlatna|the singles|singles|edition|ed\.)\b", re.I)


def generic(s):
    return bool(re.fullmatch(r"(track|pjesma|audio|song|unknown|untitled|nepoznato|titel)?\s*\d{0,3}", norm(s)))


def interpretations(path):
    """Possible readings of a file name: list of (artist, title, album)."""
    stem = os.path.splitext(os.path.basename(path))[0]
    stem = strip_ads(stem)
    stem = re.sub(r"^\s*\d{1,3}\s*[-._)]\s*", "", stem)
    if not re.search(r"\s[-–]\s", stem):
        stem = re.sub(r"^\s*\d{2,3}\s+(?=\D)", "", stem)
    parts = [p.strip() for p in re.split(r"\s+[-–]\s+", stem) if p.strip()]
    if parts and re.fullmatch(r"\d{1,3}", parts[0]):
        parts = parts[1:]
    if not parts:
        return []
    parts = ["" if generic(p) else p for p in parts]
    if len(parts) == 1:
        out = [("", parts[0], "")]
    elif len(parts) == 2:
        out = [(parts[0], parts[1], ""), ("", parts[1], parts[0])]
    else:
        rest = " - ".join(parts[2:])
        out = [(parts[1], rest, parts[0]),               # Album - Artist - Title
               (parts[0], rest, parts[1]),               # Artist - Album - Title
               (parts[0], " - ".join(parts[1:]), "")]    # Artist - Title with a dash
    # last resort: title without "Remix", "cover"... at least finds the original's cover
    for a, t, al in list(out):
        short = VERSION_RE.split(t)[0].strip(" -(")
        if short and short != t:
            out.append((a, short, al))
    return [c for c in out if c[1] or c[2]]


def file_title(path):
    for a, t, al in interpretations(path):
        if t and not generic(t):
            return t
    return ""


def safe_name(s):
    s = re.sub(r'[<>:"/\\|?*]', "", s)
    return re.sub(r"\s+", " ", s).strip(" .")


# ---------------------------------------------------------------- network

ERRORS = []
PAUSED = {}          # source -> time until we leave it alone (after "too many requests")
_wait_locks = {}
_wait_guard = threading.Lock()


def wait(src, sec):
    """Keep a minimum gap between requests to the same service (thread safe)."""
    with _wait_guard:
        lock = _wait_locks.setdefault(src, threading.Lock())
    with lock:
        t = time.time() - last_call.get(src, 0)
        if t < sec:
            time.sleep(sec - t)
        last_call[src] = time.time()


def note_error(where, err):
    msg = f"{time.strftime('%H:%M:%S')}  {where}: {err}"
    ERRORS.append(msg)
    del ERRORS[:-50]
    try:
        with open(data_path("errors.log", "greske_veze.txt"), "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass


# results are cached on disk, so re-runs are fast and send far fewer requests
CACHE_DAYS, CACHE_EMPTY_DAYS = 30, 3
_cache, _cache_new = None, 0
_cache_lock = threading.Lock()


def _cache_load():
    global _cache
    if _cache is None:
        try:
            with open(data_path("cache.json"), encoding="utf-8") as f:
                _cache = json.load(f)
        except Exception:
            _cache = {}
        now = time.time()
        _cache = {k: v for k, v in _cache.items() if v.get("x", 0) > now}
    return _cache


def cache_save():
    global _cache_new
    with _cache_lock:
        if _cache is None or not _cache_new:
            return
        try:
            p = data_path("cache.json")
            with open(p + ".tmp", "w", encoding="utf-8") as f:
                json.dump(_cache, f, ensure_ascii=False)
            os.replace(p + ".tmp", p)
            _cache_new = 0
        except Exception:
            pass


def cache_get(key):
    with _cache_lock:
        e = _cache_load().get(key)
    return e["d"] if e and e.get("x", 0) > time.time() else None


def cache_put(key, data):
    global _cache_new
    empty = not data or not any(v for v in data.values() if v not in (None, 0))
    with _cache_lock:
        _cache_load()[key] = {"x": time.time() + 86400 * (CACHE_EMPTY_DAYS if empty else CACHE_DAYS), "d": data}
        _cache_new += 1
        n = _cache_new
    if n >= 25:
        cache_save()


atexit.register(cache_save)


def _ckey(url, params):
    return url + "?" + json.dumps(params or {}, sort_keys=True, ensure_ascii=False)


# Deezer names genres in the language of the country you connect from; tags are always English
DZ_GENRES = {132: "Pop", 116: "Hip Hop", 152: "Rock", 113: "Dance", 165: "R&B", 85: "Alternative",
             106: "Electronic", 466: "Folk", 144: "Reggae", 129: "Jazz", 98: "Classical", 173: "Soundtrack",
             464: "Metal", 169: "Soul", 2: "African", 12: "Arabic", 16: "Asian", 153: "Blues", 75: "Brazilian",
             81: "Indian", 95: "Children's Music", 197: "Latin", 84: "Country"}


def dz_genre(js):
    g = (js.get("genres") or {}).get("data") or []
    if not g:
        return ""
    return DZ_GENRES.get(g[0].get("id"), "") or (g[0].get("name") or "")


def get_json(src, url, params, gap):
    key = _ckey(url, params)
    hit = cache_get(key)
    if hit is not None:
        return hit
    if time.time() < PAUSED.get(src, 0):
        return {}
    for attempt in range(3 if src != "mb" else 1):
        wait(src, gap)
        try:
            r = requests.get(url, params=params, timeout=15,
                             headers=dict(UA, **{"Accept-Language": "en"}) if src == "deezer" else UA)
        except Exception as e:
            note_error(src, f"{type(e).__name__}: {e}")
            raise
        if r.status_code in (403, 429, 503):
            if src == "mb":                       # MusicBrainz: don't wait, just skip it for a minute
                PAUSED[src] = time.time() + 60
                note_error(src, f"HTTP {r.status_code} - paused 1 min")
                return {}
            note_error(src, f"HTTP {r.status_code} {url}")
            time.sleep(5 * (attempt + 1))
            continue
        if r.status_code != 200:
            note_error(src, f"HTTP {r.status_code} {url}")
        r.raise_for_status()
        data = r.json()
        if isinstance(data, dict) and not data.get("error"):
            cache_put(key, data)
        return data
    return {}


# ---------------------------------------------------------------- matching

def version_penalty(wanted, got):
    w = set(m.lower() for m in OTHER_RE.findall(wanted or ""))
    g = set(m.lower() for m in OTHER_RE.findall(got or ""))
    return 0.4 * len(g - w)


def album_penalty(wanted, got):
    """Prefer the original album over compilations, Christmas, deluxe..."""
    w = set(m[0].lower() for m in COMP_RE.findall(wanted or ""))
    g = set(m[0].lower() for m in COMP_RE.findall(got or ""))
    return min(1.0, 0.5 * len(g - w))


def best_song(items, artist, title, album, ga, gt, gal):
    best, top = None, 0
    for it in items:
        ts = sim(title, gt(it))
        as_ = sim(artist, ga(it)) if artist else 0.7
        if ts < 0.75 or as_ < 0.6:
            continue
        s = ts + as_ + (0.6 * sim(album, gal(it)) if album else 0) \
            - version_penalty(title, gt(it)) - version_penalty(title + " " + (album or ""), gal(it)) \
            - album_penalty(album, gal(it))
        if s > top:
            best, top = it, s
    return best


def best_album(items, artist, album, ga, gal):
    best, top = None, 0
    for it in items:
        als = sim(album, gal(it))
        as_ = sim(artist, ga(it)) if artist else 0
        if als < 0.8 or not (as_ >= 0.6 or is_various(ga(it)) or not artist):
            continue
        s = als + as_ - album_penalty(album, gal(it))
        if s > top:
            best, top = it, s
    return best


# ---------------------------------------------------------------- sources

def _it_info(b, song=True):
    return {"artist": b.get("artistName"), "album": b.get("collectionName"),
            "year": (b.get("releaseDate") or "")[:4], "genre": b.get("primaryGenreName"),
            "cover": (b.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")}


def itunes(artist, title, album):
    url = "https://itunes.apple.com/search"
    if album:                                   # album first (matters for soundtracks)
        js = get_json("itunes", url, {"term": album, "entity": "album", "limit": 25}, 3.0)
        b = best_album(js.get("results", []), artist, album,
                       lambda x: x.get("artistName"), lambda x: x.get("collectionName"))
        if b:
            return _it_info(b)
    if title:
        for term in ([f"{artist} {title}", title] if artist else [title]):
            js = get_json("itunes", url, {"term": term, "entity": "song", "limit": 25}, 3.0)
            b = best_song(js.get("results", []), artist, title, album,
                          lambda x: x.get("artistName"), lambda x: x.get("trackName"),
                          lambda x: x.get("collectionName"))
            if b:
                return _it_info(b)
    return None


def deezer_album(alb, artist=""):
    info = {"artist": artist or (alb.get("artist") or {}).get("name", ""), "album": alb.get("title"),
            "year": "", "genre": "", "cover": alb.get("cover_xl") or alb.get("cover_big")}
    try:
        js = get_json("deezer", f"https://api.deezer.com/album/{alb['id']}", {}, 0.3)
        info["year"] = (js.get("release_date") or "")[:4]
        info["genre"] = dz_genre(js)
    except Exception:
        pass
    return info


def deezer(artist, title, album):
    if album:
        js = get_json("deezer", "https://api.deezer.com/search/album", {"q": album, "limit": 25}, 0.3)
        b = best_album(js.get("data", []), artist, album, lambda x: x["artist"]["name"], lambda x: x.get("title"))
        if b:
            return deezer_album(b, b["artist"]["name"])
    if title:
        qs = [f"{artist} {title}", f'artist:"{artist}" track:"{title}"', title] if artist else [title]
        for q in qs:
            js = get_json("deezer", "https://api.deezer.com/search", {"q": q, "limit": 25}, 0.3)
            b = best_song(js.get("data", []), artist, title, album,
                          lambda x: x["artist"]["name"], lambda x: x.get("title"),
                          lambda x: x["album"].get("title"))
            if b:
                return deezer_album(b["album"], b["artist"]["name"])
    return None


def _mb_artist(x):
    return (x.get("artist-credit") or [{}])[0].get("name", "")


def musicbrainz(artist, title, album):
    url = "https://musicbrainz.org/ws/2/"
    cand, who = [], ""
    if album:
        js = get_json("mb", url + "release/", {"query": f'release:"{clean_search(album)}"', "fmt": "json",
                                               "limit": 15}, 1.3)
        b = best_album(js.get("releases", []), artist, album, _mb_artist, lambda x: x.get("title"))
        if b:
            cand.append(b)
            who = _mb_artist(b)
    if not cand and title:
        q = f'recording:"{clean_search(title)}"' + (f' AND artist:"{clean_search(artist)}"' if artist else "")
        js = get_json("mb", url + "recording/", {"query": q, "fmt": "json", "limit": 15}, 1.3)
        b = best_song(js.get("recordings", []), artist, title, "", _mb_artist, lambda x: x.get("title"),
                      lambda x: "")
        if b:
            who = _mb_artist(b)
            rels = b.get("releases", [])
            if album:
                rels.sort(key=lambda r: -sim(album, r.get("title")))
            cand += rels[:5]
    for rel in cand:
        cover = f"https://coverartarchive.org/release/{rel['id']}/front-500"
        wait("caa", 0.5)
        try:
            if requests.head(cover, headers=UA, timeout=15, allow_redirects=True).status_code == 200:
                return {"artist": who, "album": rel.get("title"), "year": (rel.get("date") or "")[:4],
                        "genre": "", "cover": cover}
        except Exception:
            pass
    return None


# Spotify needs the user's own free key (developer.spotify.com -> Create app)
SPOTIFY_FILE = data_path("spotify_key.txt", "spotify_kljuc.txt")
_sp = {"token": None, "exp": 0, "off": False}


def spotify_keys():
    if not FEATURES["spotify"]:
        return None
    try:
        lines = [l.strip() for l in open(SPOTIFY_FILE, encoding="utf-8") if l.strip() and not l.startswith("#")]
        return (lines[0], lines[1]) if len(lines) >= 2 else None
    except Exception:
        return None


def save_spotify_keys(cid, secret):
    with open(SPOTIFY_FILE, "w", encoding="utf-8") as f:
        f.write("# Spotify Client ID / Client Secret\n" + cid.strip() + "\n" + secret.strip() + "\n")
    _sp.update(token=None, exp=0, off=False)


def spotify_token():
    if _sp["off"] or not FEATURES["spotify"]:
        return None
    if _sp["token"] and time.time() < _sp["exp"] - 60:
        return _sp["token"]
    k = spotify_keys()
    if not k:
        _sp["off"] = True
        return None
    try:
        r = requests.post("https://accounts.spotify.com/api/token", data={"grant_type": "client_credentials"},
                          auth=k, timeout=15)
    except Exception as e:
        note_error("spotify", e)
        return None
    if r.status_code != 200:
        _sp["off"] = True                          # wrong key -> stop asking
        return None
    js = r.json()
    _sp.update(token=js["access_token"], exp=time.time() + js.get("expires_in", 3600))
    return _sp["token"]


def spotify_ok():
    return bool(spotify_token())


def sp_get(path, params=None):
    key = _ckey("spotify:" + path, params)
    hit = cache_get(key)
    if hit is not None:
        return hit
    for attempt in range(3):
        tok = spotify_token()
        if not tok:
            return {}
        wait("spotify", 0.2)
        try:
            r = requests.get("https://api.spotify.com/v1/" + path, params=params or {},
                             headers={"Authorization": "Bearer " + tok}, timeout=15)
        except Exception as e:
            note_error("spotify", e)
            return {}
        if r.status_code == 429:
            time.sleep(min(int(r.headers.get("Retry-After", "5") or 5), 30))
            continue
        if r.status_code == 401:
            _sp["token"] = None
            continue
        if r.status_code != 200:
            return {}
        data = r.json()
        cache_put(key, data)
        return data
    return {}


def sp_img(alb):
    imgs = sorted(alb.get("images") or [], key=lambda i: -(i.get("width") or 0))
    return imgs[0]["url"] if imgs else ""


def sp_names(x):
    return ", ".join(a["name"] for a in x.get("artists", []))


def sp_info(alb):
    return {"artist": sp_names(alb), "album": alb.get("name", ""),
            "year": (alb.get("release_date") or "")[:4], "genre": "", "cover": sp_img(alb)}


def spotify(artist, title, album):
    if not spotify_token():
        return None
    if title:
        q = f"track:{title} artist:{artist}" if artist else title
        for qq in dict.fromkeys([q, f"{artist} {title}".strip(), title]):
            js = sp_get("search", {"q": qq, "type": "track", "limit": 20})
            b = best_song((js.get("tracks") or {}).get("items") or [], artist, title, album,
                          sp_names, lambda x: x.get("name"), lambda x: x["album"].get("name"))
            if b:
                return sp_info(b["album"])
    if album:
        js = sp_get("search", {"q": f"{artist} {album}".strip(), "type": "album", "limit": 20})
        b = best_album((js.get("albums") or {}).get("items") or [], artist, album, sp_names, lambda x: x.get("name"))
        if b:
            return sp_info(b)
    return None


def sp_album_tracks(alb_id):
    js = sp_get(f"albums/{alb_id}")
    tr = (js.get("tracks") or {}).get("items") or []
    if not tr:
        return None
    return {"src": "Spotify", "album": js.get("name", ""),
            "artist": ", ".join(a["name"] for a in js.get("artists", [])[:1]),
            "year": (js.get("release_date") or "")[:4], "genre": "", "cover": sp_img(js),
            "tracks": [{"title": t.get("name", ""), "dur": (t.get("duration_ms") or 0) / 1000,
                        "artist": ", ".join(a["name"] for a in t.get("artists", [])[:1])} for t in tr]}


def sources():
    out = [("Deezer", deezer)]
    if FEATURES["spotify"]:
        out.append(("Spotify", spotify))
    return out + [("iTunes", itunes), ("MusicBrainz", musicbrainz)]


def search(artist, title, album):
    key = (norm(artist), norm(title), norm(album))
    if key in search_cache:
        return search_cache[key]
    res = None
    for name, fn in sources():
        try:
            res = fn(clean_search(artist), clean_search(title), clean_search(album))
        except Exception:
            res = None
        if res and artist and res.get("artist") and sim(artist, res["artist"]) < 0.6 \
                and not is_various(res["artist"]):
            res = None                                  # different artist -> wrong hit
        if res and not artist:
            res["unsure"] = True                        # no artist -> can't tell if it's the right song
        if res and res.get("cover"):
            try:
                res["img"] = get_cover(res["cover"])
            except Exception:
                res["img"] = None
            if res["img"]:
                res["src"] = name
                break
        res = None
    search_cache[key] = res
    return res


# ---------------------------------------------------------------- years and genres

_orig_year = {}


def original_year(artist, title):
    """Year of the FIRST release of a recording (not of a compilation or remaster)."""
    artist, title = clean_search(artist), clean_search(title)
    if not artist or not title:
        return ""
    key = (norm(artist), norm(title))
    if key in _orig_year:
        return _orig_year[key]
    years = []
    try:
        js = get_json("mb", "https://musicbrainz.org/ws/2/recording/",
                      {"query": f'recording:"{title}" AND artist:"{artist}"', "fmt": "json", "limit": 15}, 1.3)
        for rec in js.get("recordings", []):
            y = (rec.get("first-release-date") or "")[:4]
            if y.isdigit() and sim(title, rec.get("title")) >= 0.85 and sim(artist, _mb_artist(rec)) >= 0.7 \
                    and not OTHER_RE.search(rec.get("disambiguation") or ""):
                years.append(int(y))
    except Exception:
        pass
    res = str(min(years)) if years else ""
    if res or time.time() >= PAUSED.get("mb", 0):
        _orig_year[key] = res
    return res


def best_year(artist, title, *found):
    ys = [int(str(y)[:4]) for y in (original_year(artist, title), *found)
          if str(y)[:4].isdigit() and int(str(y)[:4]) > 1900]
    return str(min(ys)) if ys else ""


DANCE_GENRES = [("bachata", "Bachata"), ("kizomba", "Kizomba"), ("semba", "Semba"), ("zouk", "Zouk"),
                ("merengue", "Merengue"), ("reggaeton", "Reggaeton"), ("salsa", "Salsa"), ("cha cha", "Cha Cha"),
                ("cumbia", "Cumbia"), ("tango", "Tango"), ("rumba", "Rumba"), ("samba", "Samba"),
                ("kompa", "Kompa"), ("dancehall", "Dancehall")]


def genre_from_name(*texts):
    t = " ".join(fold(x) for x in texts if x)
    for key, g in DANCE_GENRES:
        if re.search(rf"\b{key}\b", t):
            return g
    return ""


_year_hint = {}


def suggest_year(title):
    """For remixes/covers: the year of the ORIGINAL song. Returns (year, 'Artist – Title') or ('', '')."""
    base = VERSION_RE.split(strip_ads(title))[0]
    base = clean_search(re.sub(r"[\(\[].*$", "", base))
    if len(base) < 3:
        return "", ""
    key = norm(base)
    if key in _year_hint:
        return _year_hint[key]
    best = ("", "")
    try:
        js = get_json("mb", "https://musicbrainz.org/ws/2/recording/",
                      {"query": f'recording:"{base}"', "fmt": "json", "limit": 25}, 1.3)
        cands = []
        for rec in js.get("recordings", []):
            y = (rec.get("first-release-date") or "")[:4]
            if y.isdigit() and sim(base, rec.get("title")) >= 0.9 \
                    and not OTHER_RE.search((rec.get("title") or "") + " " + (rec.get("disambiguation") or "")):
                cands.append((int(y), _mb_artist(rec), rec.get("title", ""), rec.get("score", 0)))
        if cands:
            top = max(c[3] for c in cands)
            y, ra, rt, _ = min(c for c in cands if c[3] >= top - 10)
            best = (str(y), f"{ra} – {rt}")
    except Exception:
        pass
    if best[0] or time.time() >= PAUSED.get("mb", 0):
        _year_hint[key] = best
    return best


# ---------------------------------------------------------------- images

def to_jpeg(img):
    img = img.convert("RGB")
    img.thumbnail((COVER_PX, COVER_PX))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=88, progressive=False, optimize=True)
    return out.getvalue()


def get_cover(url):
    if url in cover_cache:
        return cover_cache[url]
    urls = [url]
    m = re.search(r"/(\d{3,4})x\1", url)                 # Deezer/iTunes: try smaller sizes too
    if m:
        urls += [url.replace(f"{m.group(1)}x{m.group(1)}", f"{n}x{n}") for n in (500, 250)]
    data = None
    for u in urls:
        for hdr in (BROWSER, UA):
            try:
                r = requests.get(u, headers=hdr, timeout=30)
                if r.status_code == 200 and r.content:
                    data = r.content
                    break
                note_error("cover", f"HTTP {r.status_code} {u[:80]}")
            except Exception as e:
                note_error("cover", f"{type(e).__name__}: {e}")
        if data:
            break
    cover_cache[url] = to_jpeg(Image.open(io.BytesIO(data))) if data else None
    return cover_cache[url]


IMG_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp")
_folder_img = {}


def folder_image(d):
    """Cover that sits in the folder itself (front.jpg, cover.jpg, folder.jpg...)."""
    if d in _folder_img:
        return _folder_img[d]
    try:
        imgs = [f for f in os.listdir(d) if f.lower().endswith(IMG_EXT)]
    except Exception:
        imgs = []
    good = [f for f in imgs if re.search(r"front|cover|folder|albumart|naslov", f, re.I)
            and not re.search(r"back|inlay|tray|inside|small", f, re.I)]
    other = [f for f in imgs if not re.search(r"back|inlay|tray|inside|cd|disc|small", f, re.I)]
    pick = good[0] if good else (other[0] if len(other) == 1 else None)
    best = None
    if pick:
        try:
            best = to_jpeg(Image.open(os.path.join(d, pick)))
        except Exception:
            best = None
    _folder_img[d] = best
    return best


def fix_cover(tags):
    """Make an existing cover car friendly: one front cover, baseline JPEG, max 500 px, < 200 KB."""
    pics = tags.getall("APIC")
    if not pics:
        return False
    front = next((p for p in pics if p.type == 3), pics[0])
    try:
        img = Image.open(io.BytesIO(front.data))
        fmt = img.format
        progressive = bool(img.info.get("progressive") or img.info.get("progression"))
        w, h = img.size
    except Exception:
        return False
    if (len(pics) == 1 and front.type == 3 and fmt == "JPEG" and not progressive
            and max(w, h) <= COVER_PX and len(front.data) <= COVER_MAX_BYTES
            and front.mime in ("image/jpeg", "image/jpg")):
        return False
    tags.delall("APIC")
    tags.add(APIC(encoding=0, mime="image/jpeg", type=3, desc="Cover", data=to_jpeg(img)))
    return True


# ---------------------------------------------------------------- whole album in a folder

def generic_album(s):
    return norm(s) in ("", "album", "unknown album", "unknown", "untitled", "nepoznat album", "nepoznato", "cd", "cd 1")


def track_no(path, tags):
    m = re.match(r"\s*(\d{1,3})", text(tags, "TRCK"))
    if m and int(m.group(1)) > 0:
        return int(m.group(1))
    stem = os.path.splitext(os.path.basename(path))[0]
    m = (re.search(r"\b(?:track|pjesma|trk)\s*[-_.]?\s*(\d{1,3})\b", stem, re.I)
         or re.match(r"\s*(\d{1,3})(?=\s|[-._)])", stem))
    return int(m.group(1)) if m else 0


def dz_album_tracks(alb_id):
    js = get_json("deezer", f"https://api.deezer.com/album/{alb_id}", {}, 0.3)
    tr = (js.get("tracks") or {}).get("data") or []
    if not tr:
        return None
    return {"src": "Deezer", "album": js.get("title", ""), "artist": (js.get("artist") or {}).get("name", ""),
            "year": (js.get("release_date") or "")[:4], "genre": dz_genre(js),
            "cover": js.get("cover_xl") or js.get("cover_big"),
            "tracks": [{"title": t.get("title", ""), "dur": t.get("duration", 0),
                        "artist": (t.get("artist") or {}).get("name", "")} for t in tr]}


def it_album_tracks(coll_id):
    js = get_json("itunes", "https://itunes.apple.com/lookup", {"id": coll_id, "entity": "song"}, 3.0)
    res = js.get("results", [])
    if len(res) < 2:
        return None
    a = res[0]
    songs = sorted([r for r in res[1:] if r.get("wrapperType") == "track"],
                   key=lambda r: (r.get("discNumber", 1), r.get("trackNumber", 0)))
    return {"src": "iTunes", "album": a.get("collectionName", ""), "artist": a.get("artistName", ""),
            "year": (a.get("releaseDate") or "")[:4], "genre": a.get("primaryGenreName", ""),
            "cover": (a.get("artworkUrl100") or "").replace("100x100bb", "600x600bb"),
            "tracks": [{"title": r.get("trackName", ""), "dur": (r.get("trackTimeMillis") or 0) / 1000,
                        "artist": r.get("artistName", "")} for r in songs]}


def album_fit(items, alb):
    """How many files match the album's track list (by duration or by title)."""
    tr = alb["tracks"]
    hits = 0
    for k, it in enumerate(items):
        j = it["no"] - 1 if it["no"] else k
        it["_t"] = None
        cand = [j] if 0 <= j < len(tr) else []
        if it["title"]:
            best = max(range(len(tr)), key=lambda x: sim(it["title"], tr[x]["title"]))
            if sim(it["title"], tr[best]["title"]) >= 0.85:
                cand = [best] + cand
        for x in cand:
            t = tr[x]
            if abs(t["dur"] - it["dur"]) <= 4 or (it["title"] and sim(it["title"], t["title"]) >= 0.85):
                it["_t"] = (x, t)
                hits += 1
                break
    return hits


def find_album(items, artist, album, base):
    n = len(items)
    seen, best, best_hits = set(), None, 0

    def consider(alb):
        nonlocal best, best_hits
        if not alb:
            return
        h = album_fit(items, alb)
        if album and h:
            h += 0.3 * sim(album, alb["album"])
        if h > best_hits:
            best, best_hits = alb, h

    for q in dict.fromkeys(q for q in (f"{artist} {album}".strip(), base, album) if q):
        js = get_json("deezer", "https://api.deezer.com/search/album", {"q": q, "limit": 10}, 0.3)
        for a in js.get("data", []):
            if a["id"] in seen or (artist and sim(artist, a["artist"]["name"]) < 0.5
                                   and not is_various(a["artist"]["name"])):
                continue
            seen.add(a["id"])
            if abs(a.get("nb_tracks", n) - n) > max(4, n // 2):
                continue
            consider(dz_album_tracks(a["id"]))
        if best_hits >= 0.8 * n:
            return best, int(best_hits)

    if artist and best_hits < 0.8 * n:                  # every album of that artist
        js = get_json("deezer", "https://api.deezer.com/search/artist", {"q": artist, "limit": 3}, 0.3)
        for ar in [x for x in js.get("data", []) if sim(artist, x["name"]) >= 0.8][:1]:
            js = get_json("deezer", f"https://api.deezer.com/artist/{ar['id']}/albums", {"limit": 100}, 0.3)
            for a in sorted(js.get("data", []), key=lambda a: -sim(album or base, a.get("title")))[:40]:
                if a["id"] in seen:
                    continue
                seen.add(a["id"])
                consider(dz_album_tracks(a["id"]))
                if best_hits >= 0.9 * n:
                    break

    if best_hits < 0.8 * n and spotify_token():
        js = sp_get("search", {"q": f"{artist} {album}".strip() or base, "type": "album", "limit": 10})
        for a in (js.get("albums") or {}).get("items") or []:
            an = sp_names(a)
            if artist and sim(artist, an) < 0.5 and not is_various(an):
                continue
            consider(sp_album_tracks(a["id"]))
            if best_hits >= 0.9 * n:
                break

    if best_hits < 0.8 * n:
        js = get_json("itunes", "https://itunes.apple.com/search",
                      {"term": f"{artist} {album}".strip() or base, "entity": "album", "limit": 6}, 3.0)
        for a in js.get("results", []):
            if artist and sim(artist, a.get("artistName")) < 0.5:
                continue
            consider(it_album_tracks(a.get("collectionId")))
    return best, int(best_hits)


EDITION_RE = re.compile(
    r"\b(19|20)\d\d\b|\b(special|deluxe|limited|expanded|anniversary|collector'?s?|bonus|platinum|gold|"
    r"remaster(ed)?|edition|version|ed\.)\b", re.I)


def album_variants(album):
    """'Love&Hate-Special Edition 2004' -> ['Love&Hate-Special Edition 2004', 'Love & Hate']"""
    out = [album]
    short = EDITION_RE.sub(" ", strip_ads(album))
    short = re.sub(r"[-–_/|:]+", " ", short).replace("&", " & ")
    short = re.sub(r"\s+", " ", short).strip(" &-")
    if short and norm(short) != norm(album):
        out.append(short)
    return out


def album_track_lookup(artist, album, no, dur):
    """Song without a title but with album + track number -> title from the album's track list.
    Returns (info, sure)."""
    if not album or not no:
        return None, False
    variants = album_variants(album)
    albums, seen = [], set()

    def ok_album(name, art):
        if artist and sim(artist, art) < 0.6 and not is_various(art):
            return False
        return max(sim(v, name) for v in variants) >= 0.75

    for v in variants:
        q = f"{artist} {v}".strip()
        try:
            js = get_json("deezer", "https://api.deezer.com/search/album", {"q": q, "limit": 10}, 0.3)
            for a in js.get("data", []):
                if a["id"] not in seen and ok_album(a.get("title"), a["artist"]["name"]) \
                        and a.get("nb_tracks", no) >= no:
                    seen.add(a["id"])
                    albums.append(("dz", a["id"]))
        except Exception:
            pass
        if spotify_token():
            js = sp_get("search", {"q": q, "type": "album", "limit": 10})
            for a in (js.get("albums") or {}).get("items") or []:
                if a["id"] not in seen and ok_album(a.get("name"), sp_names(a)) and a.get("total_tracks", no) >= no:
                    seen.add(a["id"])
                    albums.append(("sp", a["id"]))
        if albums:
            break
    if not albums:
        for v in variants:
            try:
                js = get_json("itunes", "https://itunes.apple.com/search",
                              {"term": f"{artist} {v}".strip(), "entity": "album", "limit": 10}, 3.0)
            except Exception:
                continue
            for a in js.get("results", []):
                if ok_album(a.get("collectionName"), a.get("artistName")) and a.get("trackCount", no) >= no:
                    albums.append(("it", a["collectionId"]))
            if albums:
                break

    fallback = None
    for kind, aid in albums[:6]:
        try:
            alb = {"dz": dz_album_tracks, "sp": sp_album_tracks, "it": it_album_tracks}[kind](aid)
        except Exception:
            alb = None
        if not alb or len(alb["tracks"]) < no:
            continue
        t = alb["tracks"][no - 1]
        info = {"title": t["title"], "artist": t["artist"] or alb["artist"], "album": alb["album"],
                "year": alb["year"], "genre": alb["genre"], "cover": alb["cover"], "src": alb["src"]}
        if dur and t["dur"] and abs(t["dur"] - dur) <= 6:
            return info, True                     # duration matches too -> sure
        fallback = fallback or info
    return fallback, False


def file_duration(path):
    try:
        return MP3(path).info.length
    except Exception:
        return 0


# ---------------------------------------------------------------- tags

def text(tags, key):
    f = tags.get(key)
    return str(f.text[0]).strip() if f is not None and getattr(f, "text", None) else ""


def remove_junk(tags):
    n = 0
    for key in list(tags.keys()):
        if key.startswith(DROP_PREFIX) or (key.startswith("TXXX") and "replaygain" not in key.lower()
                                           and GAIN_TAG not in key):
            del tags[key]
            n += 1
        elif key.startswith("T") and hasattr(tags[key], "text"):
            fr = tags[key]
            old = [str(t) for t in fr.text]
            new = [t for t in (strip_ads(t) for t in old) if t]
            if new != old:
                if new:
                    fr.text = new
                else:
                    del tags[key]
                n += 1
    return n


def setf(tags, frame, cls, val, done, label):
    if val and not text(tags, frame):
        tags.add(cls(encoding=1, text=val))
        done.append(label)


def fix_filename(path, tags, dry=False):
    """'Track 03.mp3' + a real title in the tag -> 'Artist - 03 - Title.mp3'."""
    title = text(tags, "TIT2")
    if not title or generic(title) or file_title(path):
        return path
    artist = text(tags, "TPE1")
    no = track_no(path, tags)
    name = " - ".join(p for p in (artist, f"{no:02d}" if no else "", title) if p)
    new = os.path.join(os.path.dirname(path), safe_name(name) + os.path.splitext(path)[1])
    if new.lower() == path.lower() or os.path.exists(new) or dry:
        return path
    try:
        rename_file(path, new)
    except Exception:
        return path
    return new


def tail_layout(path):
    """Where the tags at the end of the file start: (size, start of APE/Lyrics3, has ID3v1, end of audio+extra)."""
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        tail_len = min(size, 400000)
        f.seek(size - tail_len)
        tail = f.read()
    v1 = tail[-128:-125] == b"TAG"
    end = len(tail) - (128 if v1 else 0)
    start = end
    changed = True
    while changed:
        changed = False
        if start >= 32 and tail[start - 32:start - 24] == b"APETAGEX":
            ape_size = int.from_bytes(tail[start - 20:start - 16], "little")
            flags = int.from_bytes(tail[start - 12:start - 8], "little")
            total = ape_size + (32 if flags & 0x80000000 else 0)
            if 0 < total <= start:
                start -= total
                changed = True
        if start >= 15 and tail[start - 9:start] == b"LYRICS200":
            try:
                lsize = int(tail[start - 15:start - 9])
            except ValueError:
                lsize = -1
            if 0 < lsize <= start - 15 and tail[start - 15 - lsize:start - 15 - lsize + 11] == b"LYRICSBEGIN":
                start -= 15 + lsize
                changed = True
        if start >= 9 and tail[start - 9:start] == b"LYRICSEND":
            b = tail.rfind(b"LYRICSBEGIN", max(0, start - 5100 - 9), start)
            if b >= 0:
                start = b
                changed = True
    base = size - tail_len
    return size, base + start, v1, base + end


def head_end(path):
    with open(path, "rb") as f:
        h = f.read(10)
    if len(h) < 10 or h[:3] != b"ID3":
        return 0
    sz = (h[6] << 21) | (h[7] << 14) | (h[8] << 7) | h[9]
    return 10 + sz + (10 if h[5] & 0x10 else 0)


def strip_extra_tags(path, dry=False):
    """Remove old APEv2 / Lyrics3 tags (Winamp shows those instead of ID3)."""
    try:
        size, start, v1, end = tail_layout(path)
    except Exception:
        return False
    if start == end:
        return False
    if dry:
        return True
    backup_original(path)
    with open(path, "r+b") as f:
        id3v1 = b""
        if v1:
            f.seek(size - 128)
            id3v1 = f.read(128)
        f.seek(start)
        f.write(id3v1)
        f.truncate()
    return True


# ---------------------------------------------------------------- loudness
# Same idea as MP3Gain: change "global_gain" in every MP3 frame (1.5 dB per step).
# Audio is not re-encoded, so there's no quality loss and it can be undone exactly.

TARGET_LUFS = -16.0
GAIN_TAG = "MP3OMOTI_GAIN"
_BR1 = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320]
_BR2 = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]
_SR = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}


def _hdr(b, i):
    if i + 4 > len(b) or b[i] != 0xFF or (b[i + 1] & 0xE0) != 0xE0:
        return None
    ver = (b[i + 1] >> 3) & 3          # 3=MPEG1, 2=MPEG2, 0=MPEG2.5
    layer = (b[i + 1] >> 1) & 3        # 1 = Layer III
    if ver == 1 or layer != 1:
        return None
    bri, sri = b[i + 2] >> 4, (b[i + 2] >> 2) & 3
    if bri in (0, 15) or sri == 3:
        return None
    br = (_BR1 if ver == 3 else _BR2)[bri] * 1000
    sr = _SR[ver][sri]
    return {"ver": ver, "crc": not (b[i + 1] & 1), "mono": (b[i + 3] >> 6) == 3, "sr": sr,
            "len": (144 if ver == 3 else 72) * br // sr + ((b[i + 2] >> 1) & 1)}


def _gain_offsets(h):
    nch = 1 if h["mono"] else 2
    if h["ver"] == 3:
        base = 9 + (5 if nch == 1 else 3) + 4 * nch
        return [base + (gr * nch + ch) * 59 + 21 for gr in range(2) for ch in range(nch)]
    base = 8 + (1 if nch == 1 else 2)
    return [base + ch * 63 + 21 for ch in range(nch)]


def _side_len(h):
    if h["ver"] == 3:
        return 17 if h["mono"] else 32
    return 9 if h["mono"] else 17


def _crc16(data):
    crc = 0xFFFF
    for byte in data:
        for k in range(7, -1, -1):
            bit = ((byte >> k) & 1) ^ ((crc >> 15) & 1)
            crc = ((crc << 1) & 0xFFFF) ^ (0x8005 if bit else 0)
    return crc


def _get8(b, pos):
    by, bi = divmod(pos, 8)
    return ((b[by] << 8 | b[by + 1]) >> (8 - bi)) & 0xFF


def _set8(b, pos, v):
    by, bi = divmod(pos, 8)
    w = (b[by] << 8 | b[by + 1])
    mask = 0xFF << (8 - bi)
    w = (w & ~mask & 0xFFFF) | ((v & 0xFF) << (8 - bi))
    b[by], b[by + 1] = w >> 8, w & 0xFF


def shift_gain(path, steps):
    """Add 'steps' (1.5 dB each) to global_gain of every frame. Returns the number of frames changed."""
    if not steps:
        return 0
    he = head_end(path)
    size, start, v1, end = tail_layout(path)
    with open(path, "rb") as f:
        f.seek(he)
        audio = bytearray(f.read(start - he))
    i, n, first, ref = 0, 0, True, None
    while i < len(audio) - 4:
        h = _hdr(audio, i)
        if not h or (ref and (h["ver"], h["sr"]) != ref) or i + h["len"] > len(audio):
            i += 1
            continue
        nxt = _hdr(audio, i + h["len"]) if i + h["len"] + 4 <= len(audio) else h
        if ref is None and not nxt:
            i += 1                                   # false sync
            continue
        ref = (h["ver"], h["sr"])
        si = i + 4 + (2 if h["crc"] else 0)
        sl = _side_len(h)
        if first and (bytes(audio[si + sl:si + sl + 4]) in (b"Xing", b"Info") or audio[i + 36:i + 40] == b"VBRI"):
            first = False                            # info frame, no audio
            i += h["len"]
            continue
        first = False
        side = audio[si:si + sl]
        for pos in _gain_offsets(h):
            g = _get8(side, pos)
            if g:
                _set8(side, pos, max(1, min(255, g + steps)))
        audio[si:si + sl] = side
        if h["crc"]:
            c = _crc16(bytes(audio[i + 2:i + 4]) + bytes(side))
            audio[i + 4], audio[i + 5] = c >> 8, c & 0xFF
        n += 1
        i += h["len"]
    with open(path, "r+b") as f:
        f.seek(he)
        f.write(audio)
    return n


def gain_applied(path):
    try:
        fr = ID3(path).get("TXXX:" + GAIN_TAG)
        return int(str(fr.text[0])) if fr and fr.text else 0
    except Exception:
        return 0


def _set_gain_tag(path, steps):
    from mutagen.id3 import TXXX
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()
    tags.delall("TXXX:" + GAIN_TAG)
    if steps:
        tags.add(TXXX(encoding=1, desc=GAIN_TAG, text=str(steps)))
    tags.save(path, v2_version=3, v1=2)


def undo_gain(path):
    st = gain_applied(path)
    if st:
        shift_gain(path, -st)
        _set_gain_tag(path, 0)
        write_log_lines(path, [T("Loudness restored ({db} dB)", db=f"{-st * 1.5:+.1f}")])
    return st


def loudness_available():
    try:
        import numpy, soundfile  # noqa
        return True
    except Exception:
        return False


def measure_loudness(path):
    """Approximate loudness (LUFS, EBU R128 style) and peak. Needs numpy + soundfile."""
    import numpy as np
    import soundfile as sf
    with sf.SoundFile(path) as snd:
        sr = snd.samplerate
        blk = int(sr * 0.4)
        f = np.fft.rfftfreq(blk, 1 / sr)
        f[0] = 1.0
        w = (f / 38.0) ** 4 / (1 + (f / 38.0) ** 4) * 10 ** (0.4 / (1 + (1500.0 / f) ** 2))   # ~K-weighting
        energies, peak = [], 0.0
        for chunk in snd.blocks(blocksize=blk * 25, dtype="float32", always_2d=True):
            peak = max(peak, float(np.abs(chunk).max()) if chunk.size else 0.0)
            nb = len(chunk) // blk
            if not nb:
                continue
            x = chunk[:nb * blk].reshape(nb, blk, chunk.shape[1])
            spec = np.abs(np.fft.rfft(x, axis=1)) ** 2
            energies.extend(((spec * w[None, :, None]).sum(axis=1) / (blk * blk / 2)).sum(axis=1).tolist())
    e = np.array(energies)
    if not len(e):
        return None, peak
    gated = e[-0.691 + 10 * np.log10(np.maximum(e, 1e-12)) > -70]
    if not len(gated):
        return None, peak
    rel = -0.691 + 10 * np.log10(gated.mean()) - 10
    gated = gated[(-0.691 + 10 * np.log10(np.maximum(gated, 1e-12))) > rel]
    return float(-0.691 + 10 * np.log10(gated.mean())), peak


def normalize_file(path, target=None):
    import math
    if gain_applied(path):
        return 0, None
    lufs, peak = measure_loudness(path)
    if lufs is None:
        return 0, None
    steps = int(round(((TARGET_LUFS if target is None else target) - lufs) / 1.5))
    if steps > 0 and peak > 0:                       # only boost as far as it won't clip
        steps = min(steps, max(0, int(math.floor(-20 * math.log10(peak) / 1.5))))
    if steps == 0:
        return 0, lufs
    backup_original(path)
    shift_gain(path, steps)
    _set_gain_tag(path, steps)
    write_log_lines(path, [T("Loudness: {lufs} LUFS → {db} dB", lufs=f"{lufs:.1f}", db=f"{steps * 1.5:+.1f}")])
    return steps, lufs


def mp3_files(folder):
    skip = {"backup", "_duplikati", "_duplicates", "$recycle.bin", "system volume information"}
    for r, ds, fs in os.walk(folder):
        ds[:] = [d for d in ds if d.lower() not in skip]
        for f in sorted(fs):
            if f.lower().endswith(".mp3"):
                yield os.path.join(r, f)


def normalize_folder(folder, log=print, progress=None, stop=None):
    files = list(mp3_files(folder))
    n = 0
    for i, p in enumerate(files, 1):
        if stop and stop():
            break
        if progress:
            progress(i, len(files), os.path.basename(p))
        try:
            st, l = normalize_file(p)
            if st:
                n += 1
                log(f"  {st * 1.5:+5.1f} dB  ({l:.1f} LUFS)  {os.path.basename(p)}")
        except Exception as e:
            note_error("loudness", f"{os.path.basename(p)}: {e}")
            log(f"  ! {os.path.basename(p)}: {e}")
    return n, len(files)


# ---------------------------------------------------------------- backup / restore
# Before the FIRST change of a file, its original head (ID3v2 + picture) and tail
# (ID3v1, APE, Lyrics3) are stored in "backup" next to the program.

_bk_lock = threading.Lock()
_bk_index = None


def backup_dir():
    d = os.path.join(app_dir(), "backup")
    os.makedirs(d, exist_ok=True)
    return d


def _bk_load():
    global _bk_index
    if _bk_index is None:
        try:
            with open(os.path.join(backup_dir(), "index.json"), encoding="utf-8") as f:
                _bk_index = json.load(f)
        except Exception:
            _bk_index = {}
    return _bk_index


def _bk_save():
    try:
        p = os.path.join(backup_dir(), "index.json")
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            json.dump(_bk_index, f, ensure_ascii=False, indent=0)
        os.replace(p + ".tmp", p)
    except Exception as e:
        note_error("backup", e)


def _key(p):
    return os.path.normcase(os.path.abspath(p))


def has_backup(path):
    with _bk_lock:
        return _key(path) in _bk_load()


def backup_stats():
    with _bk_lock:
        n = len(_bk_load())
    try:
        size = sum(os.path.getsize(os.path.join(backup_dir(), f)) for f in os.listdir(backup_dir()))
    except Exception:
        size = 0
    return n, size


def backup_original(path):
    with _bk_lock:
        idx = _bk_load()
        k = _key(path)
        if k in idx:
            return
        try:
            he = head_end(path)
            size, start, v1, end = tail_layout(path)
            with open(path, "rb") as f:
                head = f.read(he)
                f.seek(start)
                tail = f.read()
            name = f"{int(time.time() * 1000)}_{len(idx)}.bin"
            with open(os.path.join(backup_dir(), name), "wb") as f:
                f.write(len(head).to_bytes(8, "little") + head + tail)
            idx[k] = {"orig": os.path.abspath(path), "file": name, "time": time.strftime("%Y-%m-%d %H:%M")}
            _bk_save()
        except Exception as e:
            note_error("backup", f"{os.path.basename(path)}: {e}")


def rename_file(old, new):
    os.rename(old, new)
    with _bk_lock:
        idx = _bk_load()
        e = idx.pop(_key(old), None)
        if e:
            idx[_key(new)] = e
            _bk_save()
    log_rename(old, new)


def restore(path):
    """Put the original tags, picture, loudness and name back. Returns the new path or None."""
    with _bk_lock:
        e = _bk_load().get(_key(path))
    gain_undone = False
    try:
        if gain_applied(path):
            undo_gain(path)
            gain_undone = True
    except Exception as ex:
        note_error("restore", f"{os.path.basename(path)}: {ex}")
    if not e:
        return path if gain_undone else None
    try:
        with open(os.path.join(backup_dir(), e["file"]), "rb") as f:
            blob = f.read()
        hl = int.from_bytes(blob[:8], "little")
        old_head, old_tail = blob[8:8 + hl], blob[8 + hl:]
        he = head_end(path)
        size, start, v1, end = tail_layout(path)
        with open(path, "rb") as f:
            f.seek(he)
            audio = f.read(start - he)
        with open(path + ".restore.tmp", "wb") as f:
            f.write(old_head + audio + old_tail)
        os.replace(path + ".restore.tmp", path)
        target = e["orig"]
        if _key(target) != _key(path) and not os.path.exists(target):
            os.rename(path, target)
            log_rename(path, target)
            path = target
        with _bk_lock:
            idx = _bk_load()
            for k2 in [k for k, v in idx.items() if v is e or v.get("file") == e["file"]]:
                idx.pop(k2, None)
            _bk_save()
        try:
            os.remove(os.path.join(backup_dir(), e["file"]))
        except Exception:
            pass
        write_log_lines(path, [T("↩ Restored to original (tags, picture, file name)")])
        return path
    except Exception as ex:
        note_error("restore", f"{os.path.basename(path)}: {ex}")
        return None


def restore_folder(folder, log=print, progress=None, stop=None):
    f0 = _key(folder)
    with _bk_lock:
        keys = [k for k in _bk_load() if k.startswith(f0)]
    n = 0
    for i, k in enumerate(keys, 1):
        if stop and stop():
            return n
        if progress:
            progress(i, len(keys), os.path.basename(k))
        orig = _bk_load().get(k, {}).get("orig")
        p = k if os.path.exists(k) else (orig if orig and os.path.exists(orig) else None)
        if p and restore(p):
            n += 1
            log(f"  ↩ {os.path.basename(p)}")
    for p in mp3_files(folder):                      # files where only loudness was changed
        try:
            if gain_applied(p):
                undo_gain(p)
                n += 1
        except Exception:
            pass
    return n


# ---------------------------------------------------------------- change log

CHANGE_LOG = None
_log_lock = threading.Lock()


def frame_name(fid):
    names = {"TIT2": T("Title"), "TPE1": T("Artist"), "TPE2": T("Album artist"), "TALB": T("Album"),
             "TDRC": T("Year"), "TYER": T("Year"), "TCON": T("Genre"), "TRCK": T("Track"), "TPOS": T("Disc"),
             "COMM": T("Comment"), "APIC": T("Picture"), "TENC": T("Encoded by"), "TSSE": T("Encoder"),
             "TCOP": "Copyright", "PRIV": T("Private data"), "USLT": T("Lyrics"), "GEOB": T("Embedded file")}
    return names.get(fid, fid)


def set_change_log(folder):
    global CHANGE_LOG
    CHANGE_LOG = os.path.join(folder, CHANGES_NAME)


def _img_desc(data):
    try:
        im = Image.open(io.BytesIO(data))
        return f"{im.format} {im.size[0]}×{im.size[1]}, {len(data) // 1024} KB"
    except Exception:
        return f"{len(data) // 1024} KB"


def describe(tags):
    d = {}
    for key in tags.keys():
        fr = tags[key]
        fid = key[:4]
        name = key if fid in ("TXXX", "WXXX") else frame_name(fid)
        if fid == "APIC":
            val = _img_desc(fr.data)
            name = T("Picture") + ("" if getattr(fr, "type", 3) == 3 else f" ({fr.type})")
        elif fid.startswith("W"):
            val = getattr(fr, "url", "")
            name = "Link" + (f" {fid}" if fid != "WXXX" else "")
        elif hasattr(fr, "text"):
            val = " / ".join(str(t) for t in fr.text)
        else:
            val = "(data)"
        d[name] = d[name] + " | " + val if name in d else val
    return d


def write_log_lines(path, lines):
    if not lines:
        return
    target = CHANGE_LOG or os.path.join(app_dir(), CHANGES_NAME)
    try:
        with _log_lock, open(target, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M')}  {path}\n")
            for l in lines:
                f.write(f"      {l}\n")
    except Exception:
        pass


def log_rename(old, new):
    try:
        with open(os.path.join(os.path.dirname(old), RENAMES_NAME), "a", encoding="utf-8") as f:
            f.write(f"{old}\t=>\t{new}\n")
    except Exception:
        pass
    write_log_lines(new, [T('File name: "{old}" → "{new}"', old=os.path.basename(old), new=os.path.basename(new))])


def save_tags(tags, path):
    backup_original(path)
    try:
        old_tags = ID3(path)
        old = describe(old_tags)
        old_ver = f"ID3v2.{old_tags.version[1]}"
    except Exception:
        old, old_ver = {}, T("no ID3v2")
    extra = strip_extra_tags(path)
    tags.save(path, v2_version=3, v1=2)
    new = describe(tags)
    lines = []
    for k in list(old) + [k for k in new if k not in old]:
        a, b = old.get(k), new.get(k)
        if a == b:
            continue
        if a is None:
            lines.append(f'{k}: ({T("empty")}) → "{b}"')
        elif b is None:
            lines.append(f'{k}: "{a}" → ({T("removed")})')
        else:
            lines.append(f'{k}: "{a}" → "{b}"')
    if extra:
        lines.append(T("Old APEv2 / Lyrics3 tag removed"))
    if old_ver != "ID3v2.3" and (lines or old_ver == "ID3v2.4"):
        lines.append(T("Tag format: {old} → ID3v2.3", old=old_ver))
    write_log_lines(path, lines)


# ---------------------------------------------------------------- album folders

def album_pass(root, log, dry=False, rename=True, progress=None):
    """Folders that look like one album (01, 02... / Track 1...) are matched as a whole album:
    titles, track numbers, album, year, cover; files without a title in the name get renamed."""
    done = set()
    dirs = [(d, sorted(f for f in fs if f.lower().endswith(".mp3"))) for d, _, fs in os.walk(root)]
    dirs = [(d, fs) for d, fs in dirs if 3 <= len(fs) <= 60]
    for di, (d, fs) in enumerate(dirs, 1):
        if progress:
            progress(T("Looking for album folders… {i}/{n}", i=di, n=len(dirs)))
        items = []
        for f in fs:
            p = os.path.join(d, f)
            try:
                tags = ID3(p)
            except ID3NoHeaderError:
                tags = ID3()
            except Exception:
                continue
            items.append({"path": p, "tags": tags, "dur": file_duration(p), "no": track_no(p, tags),
                          "title": file_title(p),
                          "tag_title": "" if generic(text(tags, "TIT2")) else text(tags, "TIT2"),
                          "has_cover": any(k.startswith("APIC") for k in tags.keys())})
        n = len(items)
        if n < 3:
            continue
        nums = [it["no"] for it in items if it["no"]]
        if len(nums) / n < 0.6 or len(set(nums)) < 0.8 * len(nums) or max(nums or [0]) > n + 10:
            continue                                   # not an album
        bad = max(sum(1 for it in items if not it["tag_title"]),
                  sum(1 for it in items if generic_album(text(it["tags"], "TALB"))),
                  sum(1 for it in items if not it["has_cover"])) / n
        if bad < 0.5:
            continue                                   # already fine
        items.sort(key=lambda it: (it["no"] or 999, it["path"]))

        base = strip_ads(os.path.basename(d))
        parts = [p.strip() for p in re.split(r"\s+[-–]\s+", base) if p.strip()]
        tag_art = [text(it["tags"], "TPE1") for it in items if text(it["tags"], "TPE1")]
        tag_alb = [text(it["tags"], "TALB") for it in items if not generic_album(text(it["tags"], "TALB"))]
        artist = max(set(tag_art), key=tag_art.count) if tag_art else (parts[0] if len(parts) > 1 else base)
        album = max(set(tag_alb), key=tag_alb.count) if tag_alb else (" - ".join(parts[1:]) if len(parts) > 1 else "")
        artist, album = clean_search(artist), clean_search(album)

        try:
            alb, hits = find_album(items, artist, album, clean_search(base))
        except Exception as e:
            log(f"  ! ALBUM  {base}: {e}")
            continue
        if not alb or hits < max(2, 0.7 * n):
            log("  ? ALBUM  " + T("{name} -> not recognised ({hits}/{n}), songs go one by one",
                                  name=base, hits=hits, n=n))
            continue
        album_fit(items, alb)
        local = folder_image(d)
        try:
            cover = local or get_cover(alb["cover"])
        except Exception:
            cover = local
        total = len(alb["tracks"])
        log("  ALBUM  " + T("{name} -> {album} ({year}), {hits}/{n} songs, cover: {src}",
                            name=base, album=f"{alb['artist']} - {alb['album']}", year=alb["year"],
                            hits=hits, n=n, src=T("from folder") if local else alb["src"]))
        for it in items:
            if not it["_t"]:
                continue
            x, t = it["_t"]
            tags = it["tags"]
            remove_junk(tags)
            for cls, fr, v in ((TIT2, "TIT2", t["title"]), (TPE1, "TPE1", t["artist"] or alb["artist"]),
                               (TALB, "TALB", alb["album"]), (TDRC, "TDRC", alb["year"]),
                               (TCON, "TCON", alb["genre"]), (TRCK, "TRCK", f"{x + 1}/{total}")):
                if v:
                    tags.delall(fr)
                    tags.add(cls(encoding=1, text=v))
            if cover:
                tags.delall("APIC")
                tags.add(APIC(encoding=0, mime="image/jpeg", type=3, desc="Cover", data=cover))
            path = it["path"]
            if not dry:
                save_tags(tags, path)
                if rename and not it["title"]:
                    new = os.path.join(d, safe_name(f"{alb['artist']} - {x + 1:02d} - {t['title']}") + ".mp3")
                    if new.lower() != path.lower() and not os.path.exists(new):
                        rename_file(path, new)
                        log(f"         {os.path.basename(path)}  =>  {os.path.basename(new)}")
                        path = new
            done.add(_key(path))
    return done


# ---------------------------------------------------------------- one song, no window

def process(path, force, dry, log):
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()

    done = []
    if remove_junk(tags):
        done.append(T("cleaned"))

    has_cover = any(k.startswith("APIC") for k in tags.keys())
    artist, title, album = text(tags, "TPE1"), text(tags, "TIT2"), text(tags, "TALB")
    if generic(title):
        title = ""
        tags.delall("TIT2")
    if generic_album(album):
        album = ""
        tags.delall("TALB")
    need_cover = force or not has_cover
    need_info = not album or not text(tags, "TDRC")

    # no title ("Track03") but album + track number -> title from the album's track list
    if not title and not file_title(path):
        no = track_no(path, tags)
        alb_name = album or next((al for a, t, al in interpretations(path) if al), "")
        info, sure = album_track_lookup(clean_search(artist or next(
            (a for a, t, al in interpretations(path) if a), "")), alb_name, no, file_duration(path))
        if info and sure:
            setf(tags, "TIT2", TIT2, info["title"], done, T("title from album"))
            setf(tags, "TPE1", TPE1, info["artist"], done, T("artist"))
            setf(tags, "TALB", TALB, info["album"], done, T("album"))
            setf(tags, "TDRC", TDRC, info["year"], done, T("year"))
            setf(tags, "TCON", TCON, info["genre"], done, T("genre"))
            if need_cover:
                img = None
                try:
                    img = folder_image(os.path.dirname(path)) or get_cover(info["cover"])
                except Exception:
                    pass
                if img:
                    tags.delall("APIC")
                    tags.add(APIC(encoding=0, mime="image/jpeg", type=3, desc="Cover", data=img))
                    done.append(T("cover"))
            name = os.path.basename(path)
            if not dry:
                save_tags(tags, path)
                new = os.path.join(os.path.dirname(path), safe_name(f"{info['artist']} - {no:02d} - {info['title']}") + ".mp3")
                if new.lower() != path.lower() and not os.path.exists(new):
                    rename_file(path, new)
                    name += f"  =>  {os.path.basename(new)}"
            log(f"  + {name}  ->  {', '.join(done)}   [{info['album']} #{no} | {info['src']}]")
            return "ok"
        if info:
            title = info["title"]

    cands = [(artist, title, album)] if title else []
    for a, t, al in interpretations(path):
        cands.append((artist or a, title or t, album or al))

    found, used, unsure = None, cands[0] if cands else ("", "", ""), None
    if (need_cover or need_info) and cands:
        for c in cands:
            found = search(*c)
            if found and found.get("unsure"):
                unsure = unsure or found
                found = None
                continue
            if found:
                used = c
                break

    # write the FULL title from the file name, with (Bachata), (Remix)... even if a shorter one matched
    full_title = used[1]
    longer = [t for a_, t, al_ in interpretations(path)
              if a_ == used[0] and t != used[1] and norm(t).startswith(norm(used[1]))]
    if longer:
        full_title = max(longer, key=len)
    setf(tags, "TIT2", TIT2, strip_ads(full_title), done, T("title"))
    setf(tags, "TPE1", TPE1, strip_ads(used[0]), done, T("artist"))
    if found:
        setf(tags, "TALB", TALB, found.get("album") or strip_ads(used[2]), done, T("album"))
        if not text(tags, "TDRC"):
            setf(tags, "TDRC", TDRC, best_year(used[0], used[1], found.get("year") or ""), done, T("year"))
        setf(tags, "TCON", TCON, genre_from_name(used[1], os.path.basename(path)) or found.get("genre"),
             done, T("genre"))
        if need_cover:
            tags.delall("APIC")
            tags.add(APIC(encoding=0, mime="image/jpeg", type=3, desc="Cover", data=found["img"]))
            done.append(T("cover"))
    else:
        setf(tags, "TALB", TALB, strip_ads(used[2]), done, T("album"))
        setf(tags, "TCON", TCON, genre_from_name(used[1], os.path.basename(path)), done, T("genre"))
        local = folder_image(os.path.dirname(path)) if need_cover else None
        if local:
            tags.delall("APIC")
            tags.add(APIC(encoding=0, mime="image/jpeg", type=3, desc="Cover", data=local))
            done.append(T("cover from folder"))
            found = {"album": text(tags, "TALB"), "src": T("folder")}

    name = os.path.basename(path)
    if fix_cover(tags):
        done.append(T("cover made car friendly"))
    if not done and strip_extra_tags(path, dry=True):
        done.append(T("old APE/Lyrics3 tags removed"))
    if not done and len(tags) and tuple(getattr(tags, "version", (2, 3, 0)))[:2] == (2, 4):
        done.append(T("converted to ID3v2.3"))
    if done and not dry:
        save_tags(tags, path)
    new = fix_filename(path, tags, dry)
    if new != path:
        name += f"  =>  {os.path.basename(new)}"
        done.append(T("renamed"))
    if not done:
        return "skip"
    if found:
        log(f"  + {name}  ->  {', '.join(done)}   [{found.get('album')} | {found['src']}]")
        return "ok"
    if not need_cover:
        log(f"  = {name}  ->  {', '.join(done)}  ({T('already had a cover')})")
        return "ok"
    if unsure:
        log(f"  ? {name}  ->  " + T("NOT SURE, cover not saved (no artist; maybe {guess}) -> check in the app",
                                     guess=f"{unsure.get('artist')} - {unsure.get('album')}"))
        return "fail"
    log(f"  X {name}  ->  {T('no cover found')}  ({', '.join(done)})")
    return "fail"


def run_batch(folder, log=print, progress=None, dry=False, rename=True, force=False, stop=None):
    """Fix a whole folder without asking anything."""
    set_change_log(folder)
    with open(os.path.join(folder, LOG_NAME), "w", encoding="utf-8") as logfile:
        def lg(m):
            log(m)
            logfile.write(m + "\n")
            logfile.flush()

        lg(T("Looking for folders that are whole albums…"))
        album_done = album_pass(folder, lg, dry, rename, progress=(lambda m: progress(0, 1, m)) if progress else None)
        files = [p for p in mp3_files(folder) if _key(p) not in album_done]
        lg(T("Albums: {n} songs done.", n=len(album_done)))
        lg(T("Found {n} MP3 files in {folder}", n=len(files), folder=folder)
           + ("   (" + T("TEST RUN, nothing is saved") + ")" if dry else ""))
        stats = {"ok": 0, "skip": 0, "fail": 0}
        try:
            for i, p in enumerate(files, 1):
                if stop and stop():
                    lg(T("Stopped. Next run continues where it left off."))
                    break
                if progress:
                    progress(i, len(files), os.path.basename(p))
                try:
                    stats[process(p, force, dry, lg)] += 1
                except KeyboardInterrupt:
                    raise
                except Exception as e:
                    lg(f"  ! {os.path.basename(p)}: {e}")
                    stats["fail"] += 1
        except KeyboardInterrupt:
            lg(T("Stopped. Next run continues where it left off."))
        lg(T("Done: {ok} fixed, {skip} already fine, {fail} without a cover.", **stats))
    cache_save()
    return stats


def main():
    from i18n import set_lang, system_lang
    set_lang(system_lang())
    ap = argparse.ArgumentParser(description=f"{APP_NAME} {VERSION}")
    ap.add_argument("folder", nargs="?")
    ap.add_argument("--force", action="store_true", help="replace existing covers too")
    ap.add_argument("--dry", action="store_true", help="test run, save nothing")
    ap.add_argument("--no-rename", action="store_true", help="don't rename files")
    ap.add_argument("--restore", action="store_true", help="restore every song in the folder to the original")
    ap.add_argument("--loudness", action="store_true", help="level loudness (needs numpy + soundfile)")
    a = ap.parse_args()
    folder = a.folder or input(T("Music folder: ")).strip().strip('"')
    if not os.path.isdir(folder):
        print(T("Folder not found: {folder}", folder=folder))
        return
    set_change_log(folder)
    prog = lambda i, t, nm: print(f"\r[{i}/{t}] {str(nm)[:50]:50}", end="", flush=True)
    if a.restore:
        print(T("Restored to original: {n} songs.", n=restore_folder(folder)))
    elif a.loudness:
        n, tot = normalize_folder(folder, progress=prog)
        print("\n" + T("Loudness levelled: {n} of {tot} songs changed.", n=n, tot=tot))
    else:
        run_batch(folder, log=lambda m: print("\r" + m), progress=prog, dry=a.dry,
                  rename=not a.no_rename, force=a.force)


if __name__ == "__main__":
    main()

