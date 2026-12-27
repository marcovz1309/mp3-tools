# -*- coding: utf-8 -*-
"""Copy to a USB stick (only new/changed files + playlists) and duplicate finder."""
import os, re, time, shutil
from collections import defaultdict

from mutagen.id3 import ID3
from mutagen.mp3 import MP3

import core
import suggest
from i18n import T

FAT_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def fat_name(part):
    return FAT_BAD.sub("", part).strip().rstrip(".")[:120] or "_"


def song_info(path):
    """(artist, title, genre, seconds) from tags or the file name."""
    a = t = g = ""
    try:
        tags = ID3(path)
        a, t, g = core.text(tags, "TPE1"), core.text(tags, "TIT2"), core.text(tags, "TCON")
    except Exception:
        pass
    if not a or not t:
        for x, y, _ in core.interpretations(path):
            if y:
                a, t = a or x, t or y
                break
    try:
        dur = int(MP3(path).info.length)
    except Exception:
        dur = 0
    return a, t, g, dur


def sync_to_stick(src, dst, log, progress, stop, delete_extra=False, playlists=True):
    files = list(core.mp3_files(src))
    plan = [(p, os.path.join(dst, *[fat_name(x) for x in os.path.relpath(p, src).split(os.sep)])) for p in files]
    todo, need = [], 0
    for s, d in plan:
        try:
            ss = os.stat(s)
            if os.path.exists(d):
                ds = os.stat(d)
                if ds.st_size == ss.st_size and abs(ds.st_mtime - ss.st_mtime) < 3:
                    continue
            todo.append((s, d))
            need += ss.st_size
        except Exception:
            pass
    free = shutil.disk_usage(dst).free
    log(T("{n} songs, to copy: {c} ({gb} GB), free on the stick: {free} GB",
          n=len(files), c=len(todo), gb=f"{need / 1e9:.2f}", free=f"{free / 1e9:.2f}"))
    if need > free - 20e6:
        log(T("⚠ Not enough space on the stick. Nothing was copied."))
        return
    for i, (s, d) in enumerate(todo, 1):               # sorted, so the car plays them in order
        if stop():
            log(T("Stopped."))
            return
        progress(i, len(todo), os.path.basename(s))
        try:
            os.makedirs(os.path.dirname(d), exist_ok=True)
            shutil.copy2(s, d)
        except Exception as e:
            log(f"  ! {os.path.basename(s)}: {e}")
    log(T("Copied: {n} songs.", n=len(todo)))

    if delete_extra:
        keep = {os.path.normcase(d) for _, d in plan}
        n = 0
        for d in list(core.mp3_files(dst)):
            if os.path.normcase(d) not in keep:
                try:
                    os.remove(d)
                    n += 1
                except Exception:
                    pass
        for r, ds, fs in sorted(os.walk(dst), key=lambda x: -len(x[0])):
            if r != dst and not os.listdir(r):
                try:
                    os.rmdir(r)
                except Exception:
                    pass
        log(T("Removed from the stick (no longer on the computer): {n}", n=n))

    if playlists:
        log(T("Making playlists…"))
        by_genre, new = defaultdict(list), []
        cutoff = time.time() - 30 * 86400
        for i, (s, d) in enumerate(plan, 1):
            if stop():
                return
            if i % 50 == 0:
                progress(i, len(plan), T("playlists"))
            a, t, g, dur = song_info(s)
            line = (f"#EXTINF:{dur},{a} - {t}" if a else f"#EXTINF:{dur},{t}", os.path.relpath(d, dst).replace("/", "\\"))
            g = (g or core.genre_from_name(t, os.path.basename(s))).strip()
            if g and not g.isdigit():
                by_genre[g.title()].append(line)
            try:
                if (os.path.getctime(s) if os.name == "nt" else os.path.getmtime(s)) > cutoff:
                    new.append(line)
            except Exception:
                pass
        prefix = "_" + T("Playlist") + " - "
        for old in os.listdir(dst):
            if old.endswith(".m3u") and old.startswith(("_Playlist - ", "_Playlista - ", prefix)):
                try:
                    os.remove(os.path.join(dst, old))
                except Exception:
                    pass
        lists = {f"{T('Genre')} {g}": v for g, v in by_genre.items() if len(v) >= 5}
        if new:
            lists[T("New (last 30 days)")] = new
        for name, lines in lists.items():
            with open(os.path.join(dst, prefix + fat_name(name) + ".m3u"), "w", encoding="utf-8") as f:
                f.write("#EXTM3U\n")
                for ext, rel in lines:
                    f.write(f"{ext}\n{rel}\n")
        log(T("Playlists made: {n}  ({names})", n=len(lists), names=", ".join(sorted(lists)) or "-"))


def find_duplicates(folder, progress, stop):
    groups = defaultdict(list)
    files = list(core.mp3_files(folder))
    for i, p in enumerate(files, 1):
        if stop():
            return []
        if i % 20 == 0:
            progress(i, len(files), os.path.basename(p))
        a, t, g, dur = song_info(p)
        if not t:
            continue
        # brackets stay part of the title: "(Bachata)", "(Remix)", "(Live)" are different versions
        key = (suggest.ckey(suggest.first_artist(a)), re.sub(r"[^a-z0-9]", "", core.fold(core.strip_ads(t))))
        if not key[1]:
            continue
        try:
            br = int(MP3(p).info.bitrate / 1000)
        except Exception:
            br = 0
        try:
            tags = ID3(p)
            cover = any(k.startswith("APIC") for k in tags.keys())
            filled = sum(1 for k in ("TIT2", "TPE1", "TALB", "TDRC", "TCON") if core.text(tags, k))
        except Exception:
            cover, filled = False, 0
        groups[key].append({"path": p, "artist": a, "title": t, "dur": dur, "br": br, "cover": cover,
                            "size": os.path.getsize(p), "score": br + (40 if cover else 0) + 5 * filled})
    out = []
    for items in groups.values():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: x["dur"])
        cluster = [items[0]]
        for it in items[1:]:                           # more than 4 s apart = different version
            if abs(it["dur"] - cluster[-1]["dur"]) <= 4:
                cluster.append(it)
            else:
                if len(cluster) > 1:
                    out.append(sorted(cluster, key=lambda x: -x["score"]))
                cluster = [it]
        if len(cluster) > 1:
            out.append(sorted(cluster, key=lambda x: -x["score"]))
    out.sort(key=lambda c: (c[0]["artist"].lower(), c[0]["title"].lower()))
    return out


def move_to_duplicates(folder, paths, log):
    n = 0
    for p in paths:
        dst = os.path.join(folder, T("_duplicates"), os.path.relpath(p, folder))
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.exists(dst):
                base, ext = os.path.splitext(dst)
                dst = f"{base} ({int(time.time())}){ext}"
            shutil.move(p, dst)
            core.write_log_lines(p, [T('Duplicate moved to "{folder}"', folder=os.path.dirname(dst))])
            n += 1
        except Exception as e:
            log(f"  ! {os.path.basename(p)}: {e}")
    return n

