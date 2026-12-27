# -*- coding: utf-8 -*-
"""MP3 Tools - desktop app (CustomTkinter)."""
import os, io, sys, json, time, queue, bisect, threading, traceback, webbrowser, urllib.parse
import tkinter as tk
from tkinter import filedialog, messagebox

import customtkinter as ctk
import requests
from PIL import Image, ImageGrab
from mutagen.id3 import ID3, APIC, TIT2, TPE1, TALB, TDRC, TCON

import core
import finder
import suggest
import tools
import i18n
from i18n import T
from edition import PUBLIC, FEATURES, APP_NAME, VERSION, AUTHOR, HOMEPAGE, HISTORY

ACCENT = ("#3b8ed0", "#1f6aa5")
GREEN, GREEN_HOVER = "#2fa572", "#278a5f"
YELLOW, RED = ("#b7791f", "#e3a72f"), ("#c0392b", "#e0524f")
MUTED = ("gray40", "gray62")
PANEL = ("gray90", "gray17")
CARD = ("gray84", "gray22")
CARD_ON = ("#dbe8f5", "#2d3640")

SETTINGS_FILE = core.data_path("settings.json", "postavke.json")


def load_settings():
    try:
        return json.load(open(SETTINGS_FILE, encoding="utf-8"))
    except Exception:
        return {}


def save_settings(d):
    try:
        json.dump(d, open(SETTINGS_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    except Exception:
        pass


def is_dark():
    return ctk.get_appearance_mode() == "Dark"


def pick(c):
    """(light, dark) tuple -> current colour."""
    return c[1] if is_dark() else c[0]


# ================================================================== song model (review screen)

ST_AUTO, ST_MANUAL, ST_REVIEW, ST_NOTFOUND, ST_SKIPPED, ST_ERROR = "auto", "manual", "review", "notfound", "skipped", "error"


class Song:
    def __init__(self, path):
        self.path = path
        self.name = os.path.basename(path)
        self.status = ""
        self.cands = None
        self.loading = self.busy = self.web_done = False
        self.web_token = 0
        self.orig_year = self.year_hint = None
        self.year_fix = ""
        try:
            self.tags = ID3(path)
        except Exception:
            self.tags = ID3()
        self.has_cover = any(k.startswith("APIC") for k in self.tags.keys())
        self._current, self._has_img = None, False
        self.cover_info, self.small_cover = "", False
        if self.has_cover:
            try:
                ap = self.tags.getall("APIC")[0]
                im = Image.open(io.BytesIO(ap.data))
                fmt, (w, h) = im.format or "?", im.size
                prog = bool(im.info.get("progressive") or im.info.get("progression"))
                bad = fmt != "JPEG" or prog or max(w, h) > core.COVER_PX or len(ap.data) > core.COVER_MAX_BYTES
                self.small_cover = max(w, h) < 300
                self.cover_info = (f"{fmt}{' progressive' if prog else ''} {w}×{h}, {len(ap.data) // 1024} KB"
                                   + ("\n⚠ " + T("the car can't read this") if bad else "")
                                   + ("\n⚠ " + T("small picture (under 300 px)") if self.small_cover else ""))
                self._has_img = True
            except Exception:
                self.cover_info = "⚠ " + T("picture can't be opened")
        t = lambda k: core.strip_ads(core.text(self.tags, k))
        self.title, self.artist, self.album = t("TIT2"), t("TPE1"), t("TALB")
        self.year, self.genre = t("TDRC"), t("TCON")
        self.tag_album = self.album
        if core.generic(self.title):
            self.title = ""
        self.interp = core.interpretations(path)
        if self.interp:
            a, ti, al = self.interp[0]
            self.title, self.artist, self.album = self.title or ti, self.artist or a, self.album or al

    @property
    def current(self):
        if self._current is None and self._has_img:
            try:
                im = Image.open(io.BytesIO(self.tags.getall("APIC")[0].data)).convert("RGB")
                im.thumbnail((finder.THUMB, finder.THUMB))
                self._current = im
            except Exception:
                self._has_img = False
        return self._current

    def queries(self):
        q = [(self.artist, self.title, self.album)]
        for a, t, al in self.interp[:3]:
            c = (self.artist or a, self.title or t, self.album or al)
            if c not in q:
                q.append(c)
        return q[:3]


# ================================================================== small helpers

def h1(master, text):
    return ctk.CTkLabel(master, text=text, font=ctk.CTkFont(size=20, weight="bold"), anchor="w")


def muted(master, text, **kw):
    return ctk.CTkLabel(master, text=text, text_color=MUTED, anchor="w", justify="left", **kw)


def grey_button(master, text, command, **kw):
    return ctk.CTkButton(master, text=text, command=command, fg_color=("gray78", "gray28"),
                         hover_color=("gray70", "gray35"), text_color=("gray10", "gray90"), **kw)


# ================================================================== task pages (folder + run + log)

class TaskPage(ctk.CTkFrame):
    title, desc = "", ""

    def __init__(self, app, master):
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.q = queue.Queue()
        self.running = self._stop = False
        h1(self, self.title).pack(fill="x", padx=24, pady=(20, 4))
        muted(self, self.desc, wraplength=820).pack(fill="x", padx=24, pady=(0, 12))
        self.opts = ctk.CTkFrame(self, fg_color="transparent")
        self.opts.pack(fill="x", padx=24)
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=24, pady=10)
        self.btn = ctk.CTkButton(bar, text=T("Start"), width=150, command=self.toggle)
        self.btn.pack(side="left")
        self.pb = ctk.CTkProgressBar(bar)
        self.pb.set(0)
        self.pb.pack(side="left", fill="x", expand=True, padx=14)
        self.plbl = muted(bar, "", width=260)
        self.plbl.pack(side="left")
        self.extra = ctk.CTkFrame(self, fg_color="transparent", height=1)
        self.extra.pack(fill="x", padx=24)
        self.logw = ctk.CTkTextbox(self, font=ctk.CTkFont(family="Consolas", size=12), wrap="none")
        self.logw.pack(fill="both", expand=True, padx=24, pady=(6, 20))
        self.after(200, self.poll)

    def folder_row(self, label, key, file_ok=False):
        row = ctk.CTkFrame(self.opts, fg_color="transparent")
        row.pack(fill="x", pady=4)
        ctk.CTkLabel(row, text=label, width=150, anchor="w").pack(side="left")
        v = tk.StringVar(value=self.app.settings.get(key, ""))
        ctk.CTkEntry(row, textvariable=v).pack(side="left", fill="x", expand=True, padx=(0, 8))

        def choose():
            d = filedialog.askdirectory(title=label, initialdir=v.get() or None)
            if d:
                v.set(os.path.normpath(d))
        ctk.CTkButton(row, text="…", width=40, command=choose).pack(side="left")
        if file_ok:
            def choose_file():
                d = filedialog.askopenfilename(title=label, filetypes=[("Playlist", "*.m3u *.m3u8")])
                if d:
                    v.set(os.path.normpath(d))
            grey_button(row, ".m3u", choose_file, width=60).pack(side="left", padx=(6, 0))
        v.trace_add("write", lambda *a: self.app.set(key, v.get()))
        return v

    def switch(self, text, key, default=False, master=None):
        v = tk.BooleanVar(value=self.app.settings.get(key, default))
        ctk.CTkSwitch(master or self.opts, text=text, variable=v,
                      command=lambda: self.app.set(key, v.get())).pack(anchor="w", pady=4)
        return v

    def log(self, m):
        self.q.put(("log", m))

    def progress(self, i, n, txt=""):
        self.q.put(("prog", (i, n, txt)))

    def stop(self):
        return self._stop

    def toggle(self):
        if self.running:
            self._stop = True
            self.btn.configure(text="…")
            return
        args = self.prepare()
        if args is None:
            return
        self.running, self._stop = True, False
        self.btn.configure(text=T("Stop"), fg_color=RED, hover_color=RED)
        self.logw.delete("1.0", "end")

        def go():
            try:
                self.work(*args)
            except Exception as e:
                self.log(f"{T('Error')}: {type(e).__name__}: {e}")
            finally:
                core.cache_save()
                self.q.put(("done", None))
        threading.Thread(target=go, daemon=True).start()

    def poll(self):
        try:
            while True:
                k, d = self.q.get_nowait()
                if k == "log":
                    self.logw.insert("end", d + "\n")
                    self.logw.see("end")
                elif k == "prog":
                    i, n, t = d
                    self.pb.set(i / max(n, 1))
                    self.plbl.configure(text=f"{i}/{n}  {str(t)[:30]}")
                elif k == "done":
                    self.running = False
                    self.btn.configure(text=T("Start"), fg_color=ACCENT, hover_color=("#36719f", "#144870"))
                    self.finished()
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(200, self.poll)

    def need_dir(self, v, what=None):
        d = v.get().strip().strip('"')
        if not os.path.isdir(d):
            messagebox.showwarning(APP_NAME, T("Choose {what}.", what=what or T("the music folder")))
            return None
        return d

    def prepare(self):
        return ()

    def work(self, *a):
        pass

    def finished(self):
        pass


class BatchPage(TaskPage):
    def __init__(self, app, master):
        self.title = T("Automatic, no questions")
        self.desc = T("Fixes a whole folder on its own: recognises albums, fills in tags, adds covers it is sure "
                      "about and renames 'Track 03' files. Anything it isn't sure about is left for the review "
                      "screen. Log: {log}", log=core.LOG_NAME)
        super().__init__(app, master)
        self.dir = self.folder_row(T("Folder"), "batch_folder")
        self.dry = self.switch(T("Test run only (saves nothing, just shows the log)"), "batch_dry")
        self.ren = self.switch(T("Rename files without a title (Track 03.mp3 → Artist - 03 - Title.mp3)"),
                               "batch_ren", True)

    def prepare(self):
        d = self.need_dir(self.dir)
        return None if d is None else (d,)

    def work(self, d):
        core.run_batch(d, log=self.log, progress=self.progress, dry=self.dry.get(), rename=self.ren.get(),
                       stop=self.stop)


class LoudnessPage(TaskPage):
    def __init__(self, app, master):
        self.title = T("Even loudness")
        self.desc = T("So you don't have to keep turning the volume in the car. Only the gain inside the MP3 frames "
                      "is changed (like MP3Gain): no re-encoding, no quality loss, and it can be undone exactly. "
                      "Loud songs get quieter, quiet ones louder as far as they can without distortion. "
                      "About 1-2 s per song.")
        super().__init__(app, master)
        self.dir = self.folder_row(T("Folder"), "gl_folder")
        row = ctk.CTkFrame(self.opts, fg_color="transparent")
        row.pack(fill="x", pady=4)
        ctk.CTkLabel(row, text=T("Target loudness"), width=150, anchor="w").pack(side="left")
        self.target = ctk.CTkSegmentedButton(row, values=["-18", "-16", "-14", "-12"],
                                             command=lambda v: self.app.set("gl_target", int(v)))
        self.target.set(str(self.app.settings.get("gl_target", -16)))
        self.target.pack(side="left")
        muted(row, "  LUFS   " + T("(-16 recommended; -14 is louder but quiet songs gain less)")).pack(side="left")
        self.undo = self.switch(T("Undo levelling in this folder (back to the original loudness)"), "gl_undo")

    def prepare(self):
        d = self.need_dir(self.dir)
        if d is None:
            return None
        if not self.undo.get() and not core.loudness_available():
            messagebox.showerror(APP_NAME, T("Measuring loudness needs the add-ons 'numpy' and 'soundfile'.\n"
                                             "Run: python -m pip install numpy soundfile"))
            return None
        return (d,)

    def work(self, d):
        core.set_change_log(d)
        if self.undo.get():
            files = list(core.mp3_files(d))
            n = 0
            for i, p in enumerate(files, 1):
                if self.stop():
                    break
                self.progress(i, len(files), os.path.basename(p))
                if core.undo_gain(p):
                    n += 1
            self.log(T("Original loudness restored: {n} songs.", n=n))
            return
        core.TARGET_LUFS = float(self.target.get())
        n, tot = core.normalize_folder(d, log=self.log, progress=self.progress, stop=self.stop)
        self.log(T("Done: {n} of {tot} songs changed (the rest were fine or already levelled).", n=n, tot=tot))


class StickPage(TaskPage):
    def __init__(self, app, master):
        self.title = T("Copy to USB stick")
        self.desc = T("Copies only new and changed songs (skips the rest), in folder and name order so the car "
                      "plays them nicely sorted. Names are adjusted for the stick (FAT32).")
        super().__init__(app, master)
        self.src = self.folder_row(T("Music on the computer"), "st_src")
        self.dst = self.folder_row(T("USB stick (folder)"), "st_dst")
        self.pls = self.switch(T("Make playlists: by genre and 'New (last 30 days)'"), "st_pls", True)
        self.dele = self.switch(T("Delete songs from the stick that are no longer on the computer (careful!)"), "st_del")

    def prepare(self):
        s = self.need_dir(self.src, T("the music folder on the computer"))
        if s is None:
            return None
        d = self.need_dir(self.dst, T("the USB stick"))
        if d is None:
            return None
        if os.path.normcase(os.path.abspath(d)).startswith(os.path.normcase(os.path.abspath(s))):
            messagebox.showwarning(APP_NAME, T("The stick can't be inside the music folder."))
            return None
        if self.dele.get() and not messagebox.askyesno(
                APP_NAME, T("MP3 files that are not in '{src}' will be deleted from '{dst}'. Continue?", src=s, dst=d)):
            return None
        return (s, d)

    def work(self, s, d):
        tools.sync_to_stick(s, d, self.log, self.progress, self.stop, self.dele.get(), self.pls.get())


class DuplicatesPage(TaskPage):
    def __init__(self, app, master):
        self.title = T("Duplicates")
        self.desc = T("Finds the same song more than once (same artist, title and length; remix and live versions "
                      "count as different). The best copy is kept, the ticked ones are moved to the {folder} "
                      "folder - nothing is deleted.", folder=T("_duplicates"))
        super().__init__(app, master)
        self.dir = self.folder_row(T("Folder"), "dup_folder")
        self.listf = ctk.CTkScrollableFrame(self.extra, height=260)
        self.listf.pack(fill="x", pady=(0, 6))
        self.move_btn = ctk.CTkButton(self.extra, text=T("Move ticked to {folder}", folder=T("_duplicates")),
                                      command=self.move)
        self.move_btn.pack(anchor="e")
        self.logw.configure(height=120)
        self.groups, self.checks = [], []

    def prepare(self):
        d = self.need_dir(self.dir)
        return None if d is None else (d,)

    def work(self, d):
        self.folder = d
        self.log(T("Reading songs…"))
        self.groups = tools.find_duplicates(d, self.progress, self.stop)
        self.log(T("{n} songs have duplicates ({extra} extra copies).", n=len(self.groups),
                   extra=sum(len(g) - 1 for g in self.groups)))

    def finished(self):
        for w in self.listf.winfo_children():
            w.destroy()
        self.checks = []
        for g in self.groups[:300]:
            ctk.CTkLabel(self.listf, text=f"{g[0]['artist']} - {g[0]['title']}  ({len(g)})",
                         font=ctk.CTkFont(weight="bold"), anchor="w").pack(fill="x", pady=(8, 2))
            for i, it in enumerate(g):
                v = tk.BooleanVar(value=i > 0)
                info = (f"{it['br']} kbps · {it['dur'] // 60}:{it['dur'] % 60:02d} · "
                        f"{T('cover') if it['cover'] else '-'} · {it['size'] / 1e6:.1f} MB   {it['path']}")
                ctk.CTkCheckBox(self.listf, text=info, variable=v).pack(fill="x", padx=12, pady=1)
                self.checks.append((it["path"], v))
        if len(self.groups) > 300:
            muted(self.listf, T("… and {n} more (run again after moving these)", n=len(self.groups) - 300)).pack(fill="x")

    def move(self):
        paths = [p for p, v in self.checks if v.get() and os.path.exists(p)]
        if not paths or not messagebox.askyesno(APP_NAME, T("Move {n} songs to '{folder}'?", n=len(paths),
                                                              folder=os.path.join(self.folder, T("_duplicates")))):
            return
        core.set_change_log(self.folder)
        n = tools.move_to_duplicates(self.folder, paths, self.log)
        self.log(T("Moved: {n}. Once you've checked them, the folder can be deleted.", n=n))
        self.groups = [[it for it in g if os.path.exists(it["path"])] for g in self.groups]
        self.groups = [g for g in self.groups if len(g) > 1]
        self.finished()


class SuggestPage(TaskPage):
    def __init__(self, app, master):
        self.title = T("New song suggestions")
        self.desc = T("Takes random songs from your collection and finds similar ones (Last.fm: what the same "
                      "people listen to). Songs you already have are skipped. The page has 30 s previews, 👍/👎 and "
                      "'Save ratings' - next time the program learns from your ratings.")
        super().__init__(app, master)
        self.src = self.folder_row(T("Folder or .m3u"), "pr_src", file_ok=True)
        row = ctk.CTkFrame(self.opts, fg_color="transparent")
        row.pack(fill="x", pady=4)
        ctk.CTkLabel(row, text=T("Years"), width=150, anchor="w").pack(side="left")
        self.y1 = tk.StringVar(value=str(self.app.settings.get("pr_od", "")))
        self.y2 = tk.StringVar(value=str(self.app.settings.get("pr_do", "")))
        muted(row, T("from") + " ").pack(side="left")
        ctk.CTkEntry(row, textvariable=self.y1, width=70).pack(side="left")
        muted(row, "  " + T("to") + " ").pack(side="left")
        ctk.CTkEntry(row, textvariable=self.y2, width=70).pack(side="left")
        muted(row, "   " + T("(empty = all)")).pack(side="left")
        self.less = self.switch(T("Less known (skip the biggest hits)"), "pr_less")
        self.local = self.switch(T("Skip songs with č ć š ž đ (ex-YU)"), "pr_local", not PUBLIC)
        self.out = None

    def prepare(self):
        s = self.src.get().strip().strip('"')
        if not os.path.exists(s):
            messagebox.showwarning(APP_NAME, T("Choose a music folder or an .m3u playlist."))
            return None
        k = suggest.read_lastfm_key()
        if not k:
            messagebox.showwarning(APP_NAME, T("Enter your Last.fm API key in Settings (free)."))
            self.app.show("settings")
            return None
        y1 = int(self.y1.get()) if self.y1.get().strip().isdigit() else 0
        y2 = int(self.y2.get()) if self.y2.get().strip().isdigit() else 0
        self.app.set("pr_od", self.y1.get().strip())
        self.app.set("pr_do", self.y2.get().strip())
        return (s, k, y1, y2)

    def work(self, s, k, y1, y2):
        try:
            self.out = suggest.run(s, k, log=self.log, progress=self.progress, min_year=y1, max_year=y2,
                                   less_known=self.less.get(), skip_local=self.local.get(), stop=self.stop)
        except suggest.KeyError_ as e:
            self.log(str(e))

    def finished(self):
        if self.out:
            webbrowser.open("file:///" + self.out.replace("\\", "/"))
            self.out = None


class RestorePage(TaskPage):
    def __init__(self, app, master):
        self.title = T("Restore original")
        self.desc = T("Before the FIRST change of a song the program keeps its original (in the 'backup' folder "
                      "next to the program). Here you restore a whole folder: tags, pictures, loudness and file "
                      "names - exactly as they were. A single song can be restored on the review screen.")
        super().__init__(app, master)
        self.dir = self.folder_row(T("Folder"), "vr_folder")
        self.info = muted(self.opts, "")
        self.info.pack(fill="x", pady=4)
        self.refresh()

    def refresh(self):
        n, size = core.backup_stats()
        self.info.configure(text=T("Saved originals: {n}  ({mb} MB in {folder})", n=n, mb=f"{size / 1e6:.0f}",
                                   folder=core.backup_dir()))

    def prepare(self):
        d = self.need_dir(self.dir)
        if d is None or not messagebox.askyesno(APP_NAME, T("Restore ALL songs in '{folder}' to the original?\n"
                                                            "Everything the program changed will be undone.", folder=d)):
            return None
        return (d,)

    def work(self, d):
        core.set_change_log(d)
        self.log(T("Restored to original: {n} songs.", n=core.restore_folder(d, log=self.log, progress=self.progress,
                                                                              stop=self.stop)))

    def finished(self):
        self.refresh()


# ================================================================== settings

class SettingsPage(ctk.CTkScrollableFrame):
    def __init__(self, app, master):
        super().__init__(master, fg_color="transparent")
        self.app = app
        h1(self, T("Settings")).pack(fill="x", padx=24, pady=(20, 12))

        box = self.section(T("Appearance"))
        row = ctk.CTkFrame(box, fg_color="transparent")
        row.pack(fill="x", pady=4)
        ctk.CTkLabel(row, text=T("Language"), width=150, anchor="w").pack(side="left")
        names = dict(i18n.LANGS)
        lang = ctk.CTkOptionMenu(row, values=[n for c, n in i18n.LANGS],
                                 command=lambda n: app.change_lang(next(c for c, x in i18n.LANGS if x == n)))
        lang.set(names.get(i18n.LANG, "English"))
        lang.pack(side="left")

        if FEATURES["spotify"]:
            box = self.section("Spotify")
            muted(box, T("Optional. Spotify needs a free key (once, 2 minutes):\n"
                         "1. Open developer.spotify.com/dashboard and log in with your Spotify account\n"
                         "2. Create app: any name, Redirect URI http://127.0.0.1, tick 'Web API', Save\n"
                         "3. Open the app -> Settings -> copy the Client ID and Client Secret here"),
                  wraplength=760).pack(fill="x")
            k = core.spotify_keys() or ("", "")
            self.sp_id, self.sp_sec = tk.StringVar(value=k[0]), tk.StringVar(value=k[1])
            for lbl, v, show in (("Client ID", self.sp_id, ""), ("Client Secret", self.sp_sec, "•")):
                r = ctk.CTkFrame(box, fg_color="transparent")
                r.pack(fill="x", pady=3)
                ctk.CTkLabel(r, text=lbl, width=150, anchor="w").pack(side="left")
                ctk.CTkEntry(r, textvariable=v, width=380, show=show).pack(side="left")
            r = ctk.CTkFrame(box, fg_color="transparent")
            r.pack(fill="x", pady=6)
            grey_button(r, "developer.spotify.com",
                        lambda: webbrowser.open("https://developer.spotify.com/dashboard")).pack(side="left")
            ctk.CTkButton(r, text=T("Save and check"), command=self.save_spotify).pack(side="left", padx=8)
            self.sp_res = muted(r, "")
            self.sp_res.pack(side="left", padx=8)

        box = self.section("Last.fm")
        muted(box, T("Needed for song suggestions. Free key: log in on last.fm, Application name: anything, "
                     "the rest empty -> Submit, then copy the 'API key' here."), wraplength=760).pack(fill="x")
        r = ctk.CTkFrame(box, fg_color="transparent")
        r.pack(fill="x", pady=6)
        ctk.CTkLabel(r, text="API key", width=150, anchor="w").pack(side="left")
        self.lf = tk.StringVar(value=suggest.read_lastfm_key())
        ctk.CTkEntry(r, textvariable=self.lf, width=380, show="•").pack(side="left")
        ctk.CTkButton(r, text=T("Save"), width=90, command=self.save_lastfm).pack(side="left", padx=8)
        grey_button(r, T("Get a key"),
                    lambda: webbrowser.open("https://www.last.fm/api/account/create")).pack(side="left")

        box = self.section(T("Data"))
        n, size = core.backup_stats()
        muted(box, T("Program folder: {folder}\nSaved originals: {n} ({mb} MB) · cache, keys and settings are "
                     "stored next to the program.", folder=core.app_dir(), n=n, mb=f"{size / 1e6:.0f}"),
              wraplength=760).pack(fill="x")
        r = ctk.CTkFrame(box, fg_color="transparent")
        r.pack(fill="x", pady=6)
        grey_button(r, T("Open program folder"), lambda: os.startfile(core.app_dir())
                    if hasattr(os, "startfile") else None).pack(side="left")
        grey_button(r, T("Clear search cache"), self.clear_cache).pack(side="left", padx=8)

        box = self.section(T("About"))
        about = f"{APP_NAME} {VERSION}" + (f" · {AUTHOR}" if AUTHOR else "")
        if PUBLIC:
            about += "\n" + T("Free software, GPL-3.0 licence. Data: Deezer, iTunes, MusicBrainz / Cover Art "
                              "Archive, Wikipedia, Last.fm.")
        muted(box, about, wraplength=760).pack(fill="x")
        ctk.CTkLabel(box, text=T("Version history"), font=ctk.CTkFont(weight="bold"), anchor="w").pack(fill="x", pady=(10, 2))
        for v, txt in HISTORY:
            muted(box, f"{v}   {T(txt)}", wraplength=760).pack(fill="x")
        if HOMEPAGE:
            grey_button(box, HOMEPAGE, lambda: webbrowser.open(HOMEPAGE)).pack(anchor="w", pady=6)

    def section(self, title):
        f = ctk.CTkFrame(self, fg_color=PANEL, corner_radius=10)
        f.pack(fill="x", padx=24, pady=8)
        ctk.CTkLabel(f, text=title, font=ctk.CTkFont(size=15, weight="bold"), anchor="w").pack(fill="x", padx=16, pady=(12, 6))
        inner = ctk.CTkFrame(f, fg_color="transparent")
        inner.pack(fill="x", padx=16, pady=(0, 12))
        return inner

    def save_spotify(self):
        if not self.sp_id.get().strip() or not self.sp_sec.get().strip():
            self.sp_res.configure(text=T("Fill in both fields."), text_color=YELLOW)
            return
        core.save_spotify_keys(self.sp_id.get(), self.sp_sec.get())
        ok = core.spotify_ok()
        self.sp_res.configure(text="✔ " + T("Works!") if ok else "✗ " + T("Spotify did not accept the key."),
                              text_color=GREEN if ok else RED)

    def save_lastfm(self):
        suggest.save_lastfm_key(self.lf.get())
        messagebox.showinfo(APP_NAME, T("Saved."))

    def clear_cache(self):
        try:
            os.remove(core.data_path("cache.json"))
        except Exception:
            pass
        core._cache = None
        messagebox.showinfo(APP_NAME, T("Cache cleared."))


# ================================================================== review screen

class CoversPage(ctk.CTkFrame):
    FILTERS = ("review", "all", "done", "weak")

    def __init__(self, app, master):
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.songs, self.idx, self.view = [], -1, []
        self.sel, self.items, self.thumbs = None, [], []
        self.jobs, self.results, self.auto_q = queue.Queue(), queue.Queue(), queue.Queue()
        self.auto_on, self.auto_running, self.web_seq = True, False, 0
        self.flt = "review"
        self.load_msg = ""
        self.loading_dir = False
        threading.Thread(target=self.worker, daemon=True).start()
        threading.Thread(target=self.auto_worker, daemon=True).start()

        # top bar
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(14, 8))
        ctk.CTkButton(top, text=T("Choose folder"), command=self.choose_folder).pack(side="left")
        self.folder_lbl = ctk.CTkLabel(top, text=T("No folder chosen"), anchor="w", text_color=MUTED)
        self.folder_lbl.pack(side="left", padx=12, fill="x", expand=True)
        self.only_missing = tk.BooleanVar(value=True)
        ctk.CTkSwitch(top, text=T("Only without cover"), variable=self.only_missing,
                      command=self.rebuild_list).pack(side="left", padx=6)
        self.check_years = tk.BooleanVar(value=False)
        ctk.CTkSwitch(top, text=T("Check years"), variable=self.check_years,
                      command=lambda: self.songs and self.check_years.get() and self.auto_q.put(self.songs)
                      ).pack(side="left", padx=6)
        self.auto_btn = grey_button(top, T("Pause"), self.toggle_auto, width=100)
        self.auto_btn.pack(side="left", padx=(6, 0))

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(0, weight=1)

        # left: list
        left = ctk.CTkFrame(body, width=340, fg_color=PANEL, corner_radius=10)
        left.grid(row=0, column=0, sticky="ns", padx=(0, 12))
        left.pack_propagate(False)
        self.find = ctk.CTkEntry(left, placeholder_text=T("Search song…"))
        self.find.pack(fill="x", padx=10, pady=(10, 6))
        self.find.bind("<KeyRelease>", lambda e: self.rebuild_list())
        self.fbtn = ctk.CTkSegmentedButton(left, values=self.filter_names(), command=self.set_filter)
        self.fbtn.set(self.filter_names()[0])
        self.fbtn.pack(fill="x", padx=10, pady=(0, 6))
        lf = ctk.CTkFrame(left, fg_color="transparent")
        lf.pack(fill="both", expand=True, padx=6, pady=(0, 8))
        self.lst = tk.Listbox(lf, bd=0, highlightthickness=0, activestyle="none", font=("Segoe UI", 10))
        sb = ctk.CTkScrollbar(lf, command=self.lst.yview)
        self.lst.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.lst.pack(side="left", fill="both", expand=True)
        self.lst.bind("<<ListboxSelect>>", lambda e: self.on_list())
        self.style_list()

        # right: song
        right = ctk.CTkFrame(body, fg_color=PANEL, corner_radius=10)
        right.grid(row=0, column=1, sticky="nsew")
        head = ctk.CTkFrame(right, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(14, 8))
        self.name_lbl = ctk.CTkLabel(head, text=T("No song selected"), text_color=MUTED,
                                     font=ctk.CTkFont(size=16, weight="bold"), anchor="w")
        self.name_lbl.pack(side="left")
        self.same_album = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(head, text=T("Same cover for this album"), variable=self.same_album).pack(side="right")
        self.badge = ctk.CTkLabel(head, text="", corner_radius=10, fg_color=("#f5e6c8", "#4a3a14"),
                                  text_color=YELLOW, font=ctk.CTkFont(size=11))
        form = ctk.CTkFrame(right, fg_color="transparent")
        form.pack(fill="x", padx=16)
        form.grid_columnconfigure((1, 3), weight=1)
        self.vars = {}
        for i, (k, lbl) in enumerate((("title", T("Title")), ("artist", T("Artist")), ("album", T("Album")),
                                      ("year", T("Year")), ("genre", T("Genre")))):
            ctk.CTkLabel(form, text=lbl, text_color=MUTED, anchor="w", width=70).grid(
                row=i // 2, column=(i % 2) * 2, sticky="w", pady=3)
            v = tk.StringVar()
            ctk.CTkEntry(form, textvariable=v).grid(row=i // 2, column=(i % 2) * 2 + 1, sticky="we", padx=(0, 14), pady=3)
            self.vars[k] = v
        grey_button(form, T("Search again"), self.research).grid(row=2, column=3, sticky="we", padx=(0, 14))
        self.hint_btn = ctk.CTkButton(form, text="", command=self.take_hint, anchor="w",
                                      fg_color=("#e3eef8", "#26323f"), hover_color=("#d2e3f3", "#2c3a4a"),
                                      text_color=("#1f6aa5", "#9cc7f0"), border_width=1, border_color=ACCENT)
        self.hint_btn.grid(row=3, column=0, columnspan=4, sticky="we", pady=(6, 0), padx=(0, 14))
        self.hint_btn.grid_remove()

        bar = ctk.CTkFrame(right, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=10)
        if FEATURES["web_search"]:
            self.web_btn = ctk.CTkButton(bar, text=T("Search the web"), command=self.web_search)
        else:
            self.web_btn = ctk.CTkButton(bar, text="Wikipedia", command=self.web_search)
        self.web_btn.pack(side="left")
        grey_button(bar, T("Google images"), self.google).pack(side="left", padx=6)
        grey_button(bar, T("Paste (Ctrl+V)"), self.paste).pack(side="left")
        grey_button(bar, T("Load picture…"), self.load_file).pack(side="left", padx=6)

        self.grid_f = ctk.CTkScrollableFrame(right, fg_color="transparent")
        self.grid_f.pack(fill="both", expand=True, padx=10)
        for c in range(4):
            self.grid_f.grid_columnconfigure(c, weight=1, uniform="cards")

        foot = ctk.CTkFrame(right, fg_color="transparent")
        foot.pack(fill="x", padx=16, pady=(8, 4))
        grey_button(foot, T("Previous"), lambda: self.go(self.idx - 1), width=110).pack(side="left")
        grey_button(foot, T("Skip"), self.skip, width=100).pack(side="left", padx=6)
        grey_button(foot, T("Restore original"), self.restore_song).pack(side="left")
        ctk.CTkButton(foot, text=T("Save and next (Enter)"), command=self.save_next,
                      fg_color=GREEN, hover_color=GREEN_HOVER).pack(side="right")
        self.pb = ctk.CTkProgressBar(foot)
        self.pb.set(0)
        self.pb.pack(side="left", fill="x", expand=True, padx=14)
        self.status = muted(right, T("Choose a folder with songs."))
        self.status.pack(fill="x", padx=16, pady=(0, 10))

        top_w = self.app
        top_w.bind("<Return>", lambda e: self.active() and self.save_next())
        top_w.bind("<Control-v>", lambda e: self.active() and self.paste())
        top_w.bind("<Control-V>", lambda e: self.active() and self.paste())
        top_w.bind("<Next>", lambda e: self.active() and self.skip())
        top_w.bind("<Prior>", lambda e: self.active() and self.go(self.idx - 1))
        for n in range(1, 10):
            top_w.bind(str(n), lambda e, n=n: self.active() and self.key_pick(e, n))
        self.after(150, self.poll)

    def active(self):
        return self.app.current == "covers"

    def take_over(self, old):
        """Language change: keep the loaded folder and songs of the old screen."""
        old.auto_on = False
        if not old.songs:
            return
        self.folder = old.folder
        self.folder_lbl.configure(text=self.folder)
        self.only_missing.set(old.only_missing.get())
        self.check_years.set(old.check_years.get())
        self.flt, self.load_msg = old.flt, old.load_msg
        self.fbtn.set(self.filter_names()[self.FILTERS.index(self.flt)])
        for s in old.songs:
            s.loading = False
            s.web_token = 0
        self.songs, idx = old.songs, old.idx
        self.rebuild_list()
        if 0 <= idx < len(self.songs):
            self.go(idx)
        self.auto_q.put(self.songs)

    # ------------------------------------------------------------ labels / colours
    def filter_names(self):
        return [T("To review"), T("All"), T("Done"), T("Weak")]

    def set_filter(self, name):
        self.flt = self.FILTERS[self.filter_names().index(name)]
        self.rebuild_list()

    def style_list(self):
        if is_dark():
            self.lst.configure(bg="#2b2b2b", fg="#dce4ee", selectbackground="#1f6aa5", selectforeground="white")
        else:
            self.lst.configure(bg="#ebebeb", fg="#1a1a1a", selectbackground="#3b8ed0", selectforeground="white")
        for pos, i in enumerate(self.view):
            self.lst.itemconfig(pos, fg=self.row_color(self.songs[i].status))

    def label(self, st):
        return {ST_AUTO: T("saved automatically"), ST_MANUAL: T("saved by you"), ST_REVIEW: T("not sure, check"),
                ST_NOTFOUND: T("nothing found"), ST_SKIPPED: T("skipped"), ST_ERROR: T("error")}.get(st, "")

    MARK = {ST_AUTO: "✔ ", ST_MANUAL: "✎ ", ST_REVIEW: "● ", ST_NOTFOUND: "✗ ", ST_SKIPPED: "– ", ST_ERROR: "! "}

    def row_color(self, st):
        return {ST_AUTO: "#2fa572", ST_MANUAL: "#2fa572", ST_REVIEW: pick(YELLOW), ST_NOTFOUND: pick(RED),
                ST_ERROR: pick(RED), ST_SKIPPED: "gray55"}.get(st, "#dce4ee" if is_dark() else "#1a1a1a")

    # ------------------------------------------------------------ background work
    def worker(self):
        while True:
            kind, payload = self.jobs.get()
            try:
                if kind == "cands":
                    self.results.put(("cands", (payload, finder.find_candidates(payload.queries()))))
                    self.year_info(payload)
                elif kind == "thumbs":
                    finder.load_thumbs(payload.cands or [])
                    self.results.put(("cands", (payload, payload.cands)))
                    self.year_info(payload)
                elif kind == "load":
                    self.load_folder(payload)
            except Exception as e:
                self.results.put(("msg", f"{T('Error')}: {e}"))

    def load_folder(self, folder):
        msg = lambda m: self.results.put(("msg", m))
        core.set_change_log(folder)
        with open(os.path.join(folder, core.LOG_NAME), "a", encoding="utf-8") as alog:
            album_done = core.album_pass(folder, lambda m: (alog.write(m + "\n"), alog.flush()), progress=msg)
        files = list(core.mp3_files(folder))
        songs, fixed = [], {"cover": 0, "junk": 0, "title": 0}
        for i, p in enumerate(files, 1):
            if i % 50 == 0:
                msg(T("Reading songs… {i}/{n}", i=i, n=len(files)))
            try:
                core.strip_extra_tags(p)
            except Exception:
                pass
            s = Song(p)
            try:                                       # untouched songs too: junk out, car-friendly cover, v2.3
                junk = bool(core.remove_junk(s.tags))
                cov = core.fix_cover(s.tags)
                fixed["junk"] += junk
                fixed["cover"] += cov
                changed = junk or cov
                if not core.text(s.tags, "TIT2") or core.generic(core.text(s.tags, "TIT2")):
                    two = [(a, t) for a, t, al in core.interpretations(p) if a and t]
                    if two:
                        a, t = two[0]
                        s.tags.delall("TIT2")
                        s.tags.add(TIT2(encoding=1, text=core.strip_ads(t)))
                        if not core.text(s.tags, "TPE1"):
                            s.tags.add(TPE1(encoding=1, text=core.strip_ads(a)))
                        changed = True
                        fixed["title"] += 1
                if len(s.tags) and (changed or tuple(getattr(s.tags, "version", (2, 3, 0)))[:2] == (2, 4)):
                    core.save_tags(s.tags, p)
                    s = Song(p)
            except Exception as e:
                core.note_error("load", f"{os.path.basename(p)}: {e}")
            new = core.fix_filename(p, s.tags)
            if new != p:
                if core._key(p) in album_done:
                    album_done.add(core._key(new))
                p, s.path, s.name = new, new, os.path.basename(new)
            if core._key(p) in album_done:
                s.status = ST_AUTO
            songs.append(s)
        parts = [T("{n} pictures made car friendly", n=fixed["cover"]) if fixed["cover"] else "",
                 T("{n} songs cleaned of junk", n=fixed["junk"]) if fixed["junk"] else "",
                 T("{n} titles filled from file names", n=fixed["title"]) if fixed["title"] else ""]
        self.load_msg = ", ".join(x for x in parts if x)
        self.results.put(("loaded", songs))

    def year_info(self, song):
        if song.year:
            return
        if song.orig_year is None:
            y = core.original_year(song.artist, song.title)
            if y or time.time() >= core.PAUSED.get("mb", 0):
                song.orig_year = y
        if not song.orig_year and song.year_hint is None:
            h = core.suggest_year(song.title)
            if h[0] or time.time() >= core.PAUSED.get("mb", 0):
                song.year_hint = h
        self.results.put(("yearinfo", song))

    def auto_worker(self):
        """Saves sure hits by itself; everything else waits for you."""
        while True:
            songs = self.auto_q.get()
            self.auto_running = True
            first = [x for x in songs if not x.has_cover]
            second = [x for x in songs if x.has_cover and x.title and x.artist
                      and (not x.tag_album or not x.year or x.small_cover or self.check_years.get())]
            order = first + second
            total = len(order)
            for i, s in enumerate(order, 1):
                while not self.auto_on:
                    time.sleep(0.3)
                if songs is not self.songs:
                    break
                cur = self.songs[self.idx] if 0 <= self.idx < len(self.songs) else None
                if s.status or s.busy or s is cur:
                    continue
                if s.has_cover:
                    self.fill_info(s, cur)
                else:
                    self.auto_one(s, cur)
                self.results.put(("row", s))
                self.results.put(("progress", (i, total)))
            self.auto_running = False
            self.results.put(("progress", (total, total)))

    def auto_one(self, s, cur):
        s.busy = True
        try:
            if not self.title_from_album(s):
                if s.cands is None:
                    s.cands = finder.find_candidates(s.queries(), thumbs=False)
                best = s.cands[0] if s.cands else None
                if best and s.artist and core.sim(s.artist, best.get("artist", "")) < 0.7 \
                        and not core.is_various(best.get("artist", "")):
                    best["score"] = min(best["score"], finder.SURE - 0.01)      # other artist -> ask
                if best and best["score"] >= finder.SURE and s.status == "" and s is not cur:
                    cover = core.get_cover(best["full"])
                    if cover:
                        self.write(s, cover, self.auto_fields(s, best))
                        s.status = ST_AUTO
                    else:
                        s.status = ST_REVIEW
                elif s.status == "":
                    s.status = ST_REVIEW if best else ST_NOTFOUND
        except Exception as e:
            core.note_error("auto", f"{s.name}: {type(e).__name__}: {e}")
            s.status = s.status or ST_ERROR
        s.busy = False

    def fill_info(self, s, cur):
        """Has a cover but no album/year -> fill it in when the hit is sure. Small covers get replaced."""
        s.busy = True
        try:
            if s.cands is None:
                s.cands = finder.find_candidates(s.queries(), thumbs=False)
            best = s.cands[0] if s.cands else None
            if best and best["score"] >= finder.SURE and s.status == "" and s is not cur and (
                    core.sim(s.artist, best.get("artist", "")) >= 0.7 or core.is_various(best.get("artist", ""))):
                f = self.auto_fields(s, best)
                cover = None
                if s.small_cover:
                    try:
                        cover = core.get_cover(best["full"])
                    except Exception:
                        cover = None
                if f["album"] != s.tag_album or f["year"] != s.year or cover:
                    self.write(s, cover, f)
                    if cover:
                        s.small_cover = False
                    s.status = ST_AUTO
            if self.check_years.get() and s.year[:4].isdigit() and s.status in ("", ST_AUTO) and s is not cur:
                years = [c.get("year") for c in (s.cands or [])[:3]
                         if c["score"] >= finder.SURE and str(c.get("year") or "").isdigit()]
                oy = core.best_year(s.artist, s.title, *years)
                if oy and abs(int(oy) - int(s.year[:4])) >= 2:
                    s.year_fix = oy
                    s.status = ST_REVIEW
        except Exception as e:
            core.note_error("fill", f"{s.name}: {type(e).__name__}: {e}")
        s.busy = False

    def title_from_album(self, s):
        """'Track03' + album in the tag -> title from the album's track list. True when saved."""
        if s.title or core.file_title(s.path) or not s.album:
            return False
        no = core.track_no(s.path, s.tags)
        info, sure = core.album_track_lookup(core.clean_search(s.artist), s.album, no, core.file_duration(s.path))
        if not info:
            return False
        s.title = info["title"]
        s.artist = s.artist or info["artist"]
        if not sure:
            return False
        cover = core.folder_image(os.path.dirname(s.path))
        if not cover:
            try:
                cover = core.get_cover(info["cover"])
            except Exception:
                cover = None
        self.write(s, cover, {"title": info["title"], "artist": s.artist, "album": s.tag_album or info["album"],
                              "year": s.year or info["year"], "genre": s.genre or info["genre"]})
        new = os.path.join(os.path.dirname(s.path), core.safe_name(f"{s.artist} - {no:02d} - {info['title']}") + ".mp3")
        if new.lower() != s.path.lower() and not os.path.exists(new):
            try:
                core.rename_file(s.path, new)
                s.path, s.name = new, os.path.basename(new)
            except Exception:
                pass
        s.status = ST_AUTO
        return True

    def auto_fields(self, s, c):
        f = {"title": s.title, "artist": s.artist, "album": s.tag_album or c.get("album") or s.album,
             "year": s.year or c.get("year", ""),
             "genre": s.genre or core.genre_from_name(s.title, s.name) or c.get("genre", "")}
        if c.get("dz_album") and (not f["year"] or not f["genre"]):
            info = core.deezer_album(c["dz_album"])
            f["year"] = f["year"] or info.get("year", "")
            f["genre"] = f["genre"] or info.get("genre", "")
        if not s.year:
            f["year"] = core.best_year(s.artist, s.title, f["year"])
        return f

    # ------------------------------------------------------------ UI loop
    def poll(self):
        if not self.winfo_exists():
            return
        try:
            while True:
                kind, data = self.results.get_nowait()
                if kind == "msg":
                    self.status.configure(text=data)
                elif kind == "loaded":
                    self.loading_dir = False
                    self.songs, self.idx = data, -1
                    self.rebuild_list()
                    n_alb = sum(1 for x in self.songs if x.status == ST_AUTO)
                    self.status.configure(text=(T("Albums recognised: {n} songs done.", n=n_alb) + "  " if n_alb else "")
                                          + T("Automatic mode is running.") + "  " + self.load_msg)
                    self.auto_q.put(self.songs)
                elif kind == "progress":
                    self.show_progress(*data)
                elif kind == "cands":
                    song, res = data
                    extra = [c for c in (song.cands or []) if (c.get("pasted") or c.get("web")) and c not in res]
                    song.cands, song.loading = extra + list(res), False
                    if self.cur() is song:
                        self.update_hint(song)
                        if not any(c.get("thumb_img") is not None for c in song.cands) and not song.web_done:
                            self.web_search()
                        else:
                            self.show_cands()
                elif kind == "row":
                    self.row_changed(data)
                elif kind == "yearinfo":
                    if self.cur() is data:
                        if data.orig_year and not self.vars["year"].get().strip() and not core.text(data.tags, "TDRC"):
                            ys = [int(y) for y in (data.orig_year, (self.sel or {}).get("year")) if y and str(y).isdigit()]
                            self.vars["year"].set(str(min(ys)))
                        self.update_hint(data)
                elif kind == "webdone":
                    song, token, found, m = data
                    if song.web_token != token:
                        continue
                    song.web_token = 0
                    song.cands = [c for c in (song.cands or []) if not c.get("web")] + found
                    if self.cur() is song:
                        self.web_btn_reset()
                        self.status.configure(text=m)
                        self.show_cands()
        except queue.Empty:
            pass
        self.after(150, self.poll)

    def cur(self):
        return self.songs[self.idx] if 0 <= self.idx < len(self.songs) else None

    def request(self, song):
        if song.loading or song.busy:
            return
        if song.cands is None:
            song.loading = True
            self.jobs.put(("cands", song))
        elif any("thumb_img" not in c for c in song.cands):
            song.loading = True
            self.jobs.put(("thumbs", song))

    def choose_folder(self):
        d = filedialog.askdirectory(title=T("Music folder"))
        if d:
            self.folder = os.path.normpath(d)
            self.folder_lbl.configure(text=self.folder)
            self.status.configure(text=T("Reading songs…"))
            self.loading_dir = True
            self.jobs.put(("load", self.folder))

    # ------------------------------------------------------------ list
    def visible(self, s):
        q = core.fold(self.find.get().strip())
        if q:
            return all(w in core.fold(s.name) for w in q.split())
        if self.flt == "weak":
            return s.small_cover
        if self.only_missing.get() and s.has_cover and s.status in ("", ST_SKIPPED):
            return False
        if self.flt == "review":
            return s.status in (ST_REVIEW, ST_NOTFOUND, ST_ERROR) or (s.status == "" and s.has_cover)
        if self.flt == "done":
            return s.status in (ST_AUTO, ST_MANUAL)
        return True

    def rebuild_list(self):
        self.view = [i for i, s in enumerate(self.songs) if self.visible(s)]
        self.lst.delete(0, "end")
        self.lst.insert("end", *[self.MARK.get(self.songs[i].status, "   ") + self.songs[i].name for i in self.view])
        for pos, i in enumerate(self.view):
            st = self.songs[i].status
            if st:
                self.lst.itemconfig(pos, fg=self.row_color(st))
        if self.idx in self.view:
            self.select_row(self.idx)
        elif self.view and (self.idx < 0 or self.flt != "all"):
            self.go(self.view[0])
        n = sum(1 for s in self.songs if s.status in (ST_REVIEW, ST_NOTFOUND))
        names = self.filter_names()
        names[0] = f"{names[0]} · {n}" if n else names[0]
        cur_i = self.FILTERS.index(self.flt)
        self.fbtn.configure(values=names)
        self.fbtn.set(names[cur_i])

    def row_changed(self, s):
        if s not in self.songs:
            return
        i = self.songs.index(s)
        if i in self.view:
            self.paint_row(i)
        elif self.visible(s):
            pos = bisect.bisect(self.view, i)
            self.view.insert(pos, i)
            self.lst.insert(pos, "")
            self.paint_row(i)
        if self.idx < 0 and self.view:
            self.go(self.view[0])

    def paint_row(self, i):
        s = self.songs[i]
        pos = bisect.bisect_left(self.view, i)
        self.lst.delete(pos)
        self.lst.insert(pos, self.MARK.get(s.status, "   ") + s.name)
        self.lst.itemconfig(pos, fg=self.row_color(s.status))
        if i == self.idx:
            self.lst.selection_set(pos)

    def select_row(self, i):
        pos = self.view.index(i)
        self.lst.selection_clear(0, "end")
        self.lst.selection_set(pos)
        self.lst.see(pos)

    def on_list(self):
        sel = self.lst.curselection()
        if sel and self.view[sel[0]] != self.idx:
            self.go(self.view[sel[0]])

    def show_progress(self, i, total):
        c = {k: sum(1 for s in self.songs if s.status == k) for k in (ST_AUTO, ST_MANUAL, ST_REVIEW, ST_NOTFOUND)}
        self.pb.set(i / max(total, 1))
        head = T("Automatic mode finished.") if i >= total else (
            T("Automatic {i}/{n}", i=i, n=total) + ("  (" + T("paused") + ")" if not self.auto_on else ""))
        err = f"     ⚠ {core.ERRORS[-1][10:100]}" if core.ERRORS else ""
        self.status.configure(text=f"{head}   ✔ {c[ST_AUTO]}   ✎ {c[ST_MANUAL]}   ● {c[ST_REVIEW]}   "
                                   f"✗ {c[ST_NOTFOUND]}   {self.load_msg}{err}",
                              text_color=YELLOW if core.ERRORS else MUTED)
        if i >= total or i % 10 == 0:
            self.rebuild_counts()

    def rebuild_counts(self):
        n = sum(1 for s in self.songs if s.status in (ST_REVIEW, ST_NOTFOUND))
        names = self.filter_names()
        if n:
            names[0] = f"{names[0]} · {n}"
        self.fbtn.configure(values=names)
        self.fbtn.set(names[self.FILTERS.index(self.flt)])

    def toggle_auto(self):
        self.auto_on = not self.auto_on
        self.auto_btn.configure(text=(T("Pause")) if self.auto_on else (T("Continue")))

    def go(self, i):
        if not self.songs or not 0 <= i < len(self.songs):
            return
        self.idx = i
        s = self.songs[i]
        if i in self.view:
            self.select_row(i)
        self.name_lbl.configure(text=s.name if len(s.name) < 60 else s.name[:57] + "…", text_color=("gray10", "gray90"))
        if s.status:
            col = GREEN if s.status in (ST_AUTO, ST_MANUAL) else (RED if s.status in (ST_NOTFOUND, ST_ERROR) else YELLOW)
            bg = {GREEN: ("#d7f0e3", "#1f3b2d"), RED: ("#f6dada", "#4a2020")}.get(col, ("#f5e6c8", "#4a3a14"))
            self.badge.configure(text=f"  {self.label(s.status)}  ", text_color=col, fg_color=bg)
            self.badge.pack(side="left", padx=10)
        else:
            self.badge.pack_forget()
        for k in self.vars:
            self.vars[k].set(getattr(s, k))
        if not self.vars["genre"].get():
            self.vars["genre"].set(core.genre_from_name(s.title, s.name))
        self.update_hint(s)
        self.sel = None
        self.request(s)
        if s.web_token:
            self.web_btn.configure(text=T("Stop search"), command=self.web_cancel)
        else:
            self.web_btn_reset()
        if s.cands is not None and not s.web_done and not s.busy and s.cands is not None and \
                not any(c.get("thumb_img") is not None for c in s.cands) and \
                not any("thumb_img" not in c for c in s.cands):
            self.after(50, self.web_search)
        for j in [j for j in self.view if j > i][:3]:
            self.request(self.songs[j])
        self.show_cands()

    def needs_me(self, s):
        return s.status in (ST_REVIEW, ST_NOTFOUND, ST_ERROR) or (s.status == "" and (s.has_cover or not self.auto_running))

    def next_open(self):
        order = [j for j in self.view if j > self.idx] + [j for j in self.view if j < self.idx]
        for j in order:
            if self.needs_me(self.songs[j]):
                return self.go(j)
        if self.flt == "review":
            self.rebuild_list()
        self.status.configure(text=T("No more songs waiting for you. 👍") +
                              ("  " + T("Automatic mode is still running, new ones will appear.") if self.auto_running else ""))

    def skip(self):
        s = self.cur()
        if s:
            if s.status in ("", ST_REVIEW, ST_NOTFOUND):
                s.status = ST_SKIPPED
                self.row_changed(s)
            self.next_open()

    def restore_song(self):
        s = self.cur()
        if not s or s.busy:
            return
        if not core.has_backup(s.path) and not core.gain_applied(s.path):
            self.status.configure(text=T("No saved original for this song (it wasn't changed by this version)."))
            return
        if not messagebox.askyesno(APP_NAME, T("Restore '{name}' to the original?\nTags, picture, loudness and "
                                               "file name will be as before.", name=s.name)):
            return
        new = core.restore(s.path)
        if not new:
            messagebox.showerror(APP_NAME, T("Restore failed, see errors.log."))
            return
        ns = Song(new)
        ns.status = ST_SKIPPED
        self.songs[self.idx] = ns
        self.row_changed(ns)
        self.go(self.idx)
        self.status.configure(text=T("Restored: {name}", name=ns.name))

    # ------------------------------------------------------------ picture grid
    def show_cands(self):
        for w in self.grid_f.winfo_children():
            w.destroy()
        self.thumbs.clear()
        s = self.cur()
        if not s:
            return
        items = []
        if s.current is not None:
            items.append({"src": T("Current cover"), "album": "", "thumb_img": s.current, "keep": True,
                          "caption": s.cover_info})
        ready = sorted([c for c in (s.cands or []) if c.get("thumb_img") is not None],
                       key=lambda c: 0 if c.get("pasted") else 1)
        items += ready
        waiting = s.cands is None or any("thumb_img" not in c for c in s.cands) or bool(s.web_token)
        if not items:
            muted(self.grid_f, T("Looking for pictures…") if waiting else
                  T("Nothing found.\nFix the title/artist and press 'Search again', or use "
                    "Google images → copy the picture → Ctrl+V."), font=ctk.CTkFont(size=14)
                  ).grid(row=0, column=0, columnspan=4, sticky="w", padx=12, pady=20)
            return
        if self.sel is None:
            self.sel = items[0]
            self.apply_fields(self.sel)
        for n, c in enumerate(items):
            on = c is self.sel
            card = ctk.CTkFrame(self.grid_f, fg_color=CARD_ON if on else CARD, corner_radius=8,
                                border_width=2, border_color=pick(ACCENT) if on else pick(CARD))
            card.grid(row=n // 4, column=n % 4, padx=6, pady=6, sticky="n")
            img = ctk.CTkImage(light_image=c["thumb_img"], dark_image=c["thumb_img"],
                               size=c["thumb_img"].size)
            self.thumbs.append(img)
            pic = ctk.CTkLabel(card, image=img, text="", cursor="hand2")
            pic.pack(padx=8, pady=(8, 4))
            cap = c.get("caption") or (f"{c['album'][:28]}" + (f" ({c['year']})" if c.get("year") else "")
                                       if c.get("album") else "")
            ctk.CTkLabel(card, text=f"{n + 1}. {c['src']}", font=ctk.CTkFont(size=12, weight="bold")).pack()
            ctk.CTkLabel(card, text=cap, text_color=MUTED, font=ctk.CTkFont(size=11), wraplength=finder.THUMB,
                         justify="center").pack(padx=6, pady=(0, 8))
            for w in (card, pic):
                w.bind("<Button-1>", lambda e, c=c: self.pick_item(c))
                w.bind("<Double-Button-1>", lambda e, c=c: (self.pick_item(c), self.save_next()))
        if waiting:
            muted(self.grid_f, T("Looking for more pictures…")).grid(row=99, column=0, columnspan=4, sticky="w", padx=12)
        self.items = items

    def pick_item(self, c):
        self.sel = c
        self.apply_fields(c)
        self.show_cands()

    def apply_fields(self, c):
        s = self.cur()
        if not s or not c.get("album") or c.get("pasted") or c.get("web"):
            return
        if not core.text(s.tags, "TALB"):
            self.vars["album"].set(c["album"])
        if not core.text(s.tags, "TDRC"):
            ys = [y for y in (c.get("year"), s.orig_year) if y and str(y).isdigit()]
            if ys:
                self.vars["year"].set(str(min(int(y) for y in ys)))
        if c.get("genre") and not core.text(s.tags, "TCON"):
            self.vars["genre"].set(c["genre"])

    def update_hint(self, s):
        if s.year_fix and self.vars["year"].get().strip()[:4] != s.year_fix:
            self.hint_btn.configure(text=T("The tag says {tag}, the original came out in {year} – click to "
                                                   "fix, then Enter", tag=self.vars["year"].get().strip(), year=s.year_fix))
            self.hint_btn.grid()
            return
        y, src = s.year_hint or ("", "")
        if y and not self.vars["year"].get().strip():
            self.hint_btn.configure(text=T("Suggested year: {year} ({src}) – click to use", year=y, src=src[:40]))
            self.hint_btn.grid()
        else:
            self.hint_btn.grid_remove()

    def take_hint(self):
        s = self.cur()
        if s:
            if s.year_fix:
                self.vars["year"].set(s.year_fix)
            elif s.year_hint and s.year_hint[0]:
                self.vars["year"].set(s.year_hint[0])
        self.hint_btn.grid_remove()

    def key_pick(self, e, n):
        if isinstance(e.widget, tk.Entry):
            return
        if self.items and n <= len(self.items):
            self.pick_item(self.items[n - 1])

    def research(self):
        s = self.cur()
        if not s:
            return
        for k in self.vars:
            setattr(s, k, self.vars[k].get().strip())
        s.interp = []
        s.cands, s.loading = None, False
        s.status = s.status or ST_REVIEW
        self.sel = None
        self.request(s)
        self.show_cands()

    def add_manual(self, img, label):
        s = self.cur()
        if not s:
            return
        th = img.convert("RGB")
        th.thumbnail((finder.THUMB, finder.THUMB))
        c = {"src": label, "album": "", "thumb_img": th, "img": img, "pasted": True, "score": 99}
        s.cands = [c] + (s.cands or [])
        self.sel = c
        self.show_cands()

    # ------------------------------------------------------------ web / paste
    def web_btn_reset(self):
        self.web_btn.configure(text=(T("Search the web")) if FEATURES["web_search"] else "Wikipedia",
                               command=self.web_search)

    def web_search(self):
        s = self.cur()
        if not s or s.busy or s.web_token:
            return
        s.web_done = True
        art, tit, alb = (self.vars[k].get().strip() for k in ("artist", "title", "album"))
        q = " ".join(x for x in (art, alb if alb and not tit else tit) if x) + " album cover"
        self.web_seq += 1
        token = s.web_token = self.web_seq
        self.web_btn.configure(text=T("Stop search"), command=self.web_cancel)
        self.status.configure(text=T("Searching: {q}…  (you can still paste or pick a picture)", q=q))

        def run():
            err = ""
            try:
                wk = []
                if not any(c.get("src", "").startswith("Wikipedia") for c in (s.cands or [])):
                    try:
                        wk = finder.wiki_images(core.clean_search(art), core.clean_search(tit), core.clean_search(alb))
                    except Exception:
                        wk = []
                try:
                    web = finder.web_images(q)
                except Exception as e:
                    web, err = [], str(e)
                found = (wk[:1] + web)[:3] if FEATURES["web_search"] else wk[:3]
                finder.load_thumbs(found)
                found = [c for c in found if c.get("thumb_img") is not None]
                msg = (T("Found {n} pictures.", n=len(found)) if found else
                       (T("Web search doesn't work right now ({err}). Try Google images.", err=err) if err
                        else T("Nothing found. Try Google images → copy → Ctrl+V.")))
            except Exception as e:
                found, msg = [], f"{T('Error')}: {e}"
            self.results.put(("webdone", (s, token, found, msg)))
        threading.Thread(target=run, daemon=True).start()

    def web_cancel(self):
        s = self.cur()
        if s:
            s.web_token = 0
        self.web_btn_reset()
        self.status.configure(text=T("Search stopped."))

    def google(self):
        if self.cur():
            q = " ".join(x for x in (self.vars["artist"].get(), self.vars["title"].get()) if x) + " album cover"
            webbrowser.open("https://www.google.com/search?tbm=isch&q=" + urllib.parse.quote(q))
            self.status.configure(text=T("On Google: right-click a picture → 'Copy image', then Ctrl+V here."))

    def paste(self):
        if not self.cur():
            return
        try:
            data = ImageGrab.grabclipboard()
        except Exception:
            data = None
        img = None
        if isinstance(data, Image.Image):
            img = data
        elif isinstance(data, list) and data:
            try:
                img = Image.open(data[0])
            except Exception:
                pass
        else:
            try:                                      # a copied link to a picture
                txt = self.clipboard_get().strip()
                if txt.startswith("http"):
                    img = Image.open(io.BytesIO(requests.get(txt, headers=core.BROWSER, timeout=20).content))
            except Exception:
                pass
        if img is None:
            self.status.configure(text=T("There's no picture on the clipboard. On Google: right-click → 'Copy image'."))
            return
        self.add_manual(img, T("Pasted"))

    def load_file(self):
        if self.cur():
            f = filedialog.askopenfilename(filetypes=[(T("Pictures"), "*.jpg *.jpeg *.png *.webp *.bmp")])
            if f:
                self.add_manual(Image.open(f), T("From file"))

    # ------------------------------------------------------------ saving
    def cover_bytes(self, c):
        if c is None or c.get("keep"):
            return None
        if c.get("img") is not None:
            return core.to_jpeg(c["img"])
        try:
            data = core.get_cover(c["full"]) if c.get("full") else None
        except Exception:
            data = None
        if not data and c.get("web") and c.get("thumb"):
            try:
                data = core.get_cover(c["thumb"])
            except Exception:
                data = None
        return data

    def write(self, s, cover, fields):
        tags = s.tags
        core.remove_junk(tags)
        for frame, cls, key in (("TIT2", TIT2, "title"), ("TPE1", TPE1, "artist"), ("TALB", TALB, "album"),
                                ("TDRC", TDRC, "year"), ("TCON", TCON, "genre")):
            tags.delall(frame)
            if fields.get(key):
                tags.add(cls(encoding=1, text=fields[key]))
        if cover:
            tags.delall("APIC")
            tags.add(APIC(encoding=0, mime="image/jpeg", type=3, desc="Cover", data=cover))
        core.save_tags(tags, s.path)
        s.title, s.artist = fields.get("title", ""), fields.get("artist", "")
        s.album = s.tag_album = fields.get("album", "")
        s.year, s.genre, s.year_fix = fields.get("year", ""), fields.get("genre", ""), ""
        if cover:
            s.has_cover, s._has_img, s._current = True, True, None
            s.cover_info = f"JPEG, {len(cover) // 1024} KB"
        new = core.fix_filename(s.path, tags)
        if new != s.path:
            s.path, s.name = new, os.path.basename(new)

    def save_next(self):
        s = self.cur()
        if not s:
            return
        if s.busy:
            self.status.configure(text=T("Automatic mode is saving this song right now, wait a second."))
            return
        c = self.sel
        if c is None and not s.has_cover:
            self.status.configure(text=T("Pick a picture first (or Skip)."))
            return
        fields = {k: v.get().strip() for k, v in self.vars.items()}
        if c and c.get("dz_album") and not fields["year"]:
            info = core.deezer_album(c["dz_album"])
            fields["year"] = core.best_year("", "", info.get("year", ""), s.orig_year or "")
            fields["genre"] = fields["genre"] or info.get("genre", "")
        try:
            cover = self.cover_bytes(c)
            if c and not c.get("keep") and not cover:
                messagebox.showwarning(APP_NAME, T("This picture can't be downloaded. Pick another one."))
                return
            self.write(s, cover, fields)
        except Exception as e:
            messagebox.showerror(APP_NAME, T("Not saved:") + f"\n{e}")
            return
        s.status = ST_MANUAL
        self.row_changed(s)
        n_same = 0
        if cover and fields["album"] and self.same_album.get():
            key = core.norm(fields["album"])
            for o in self.songs:                     # same album AND same artist, only songs still open
                if o is s or o.busy or o.status not in ("", ST_REVIEW, ST_NOTFOUND) or core.norm(o.album) != key:
                    continue
                if o.has_cover and o.status == "":
                    continue
                if not (core.sim(o.artist, s.artist) >= 0.7 or core.is_various(fields["artist"])):
                    continue
                try:
                    self.write(o, cover, {"title": o.title, "artist": o.artist, "album": fields["album"],
                                          "year": o.year or fields["year"], "genre": o.genre or fields["genre"]})
                    o.status = ST_MANUAL
                    self.row_changed(o)
                    n_same += 1
                except Exception:
                    pass
        self.status.configure(text=T("Saved: {name}", name=s.name) +
                              ("  " + T("(+{n} from the same album)", n=n_same) if n_same else ""))
        self.next_open()


# ================================================================== main window

class App(ctk.CTk):
    PAGES = (("covers", "🎨", "Covers & tags", CoversPage), ("batch", "⚡", "Automatic", BatchPage),
             ("loudness", "🔊", "Loudness", LoudnessPage), ("stick", "💾", "USB stick", StickPage),
             ("dups", "👯", "Duplicates", DuplicatesPage), ("suggest", "🎵", "Suggestions", SuggestPage),
             ("restore", "↩", "Restore", RestorePage), ("settings", "⚙", "Settings", SettingsPage))

    def __init__(self):
        self.settings = load_settings()
        i18n.set_lang(self.settings.get("lang") or ("hr" if not PUBLIC else i18n.system_lang()))
        ctk.set_appearance_mode(self.settings.get("theme", "dark"))
        ctk.set_default_color_theme("blue")
        super().__init__()
        self.title(APP_NAME)
        self.geometry(self.settings.get("geometry", "1320x820"))
        self.minsize(1100, 680)
        try:
            ico = os.path.join(core.app_dir(), "mp3alati.ico")
            if not os.path.exists(ico):
                make_icon(ico)
            self.iconbitmap(ico)
        except Exception:
            pass
        self.protocol("WM_DELETE_WINDOW", self.close)
        threading.excepthook = lambda a: core.note_error("thread", "".join(
            traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback))[-1500:])
        self.newer = ""
        self.build()
        if HOMEPAGE.startswith("https://github.com/"):
            threading.Thread(target=self.check_update, daemon=True).start()

    def report_callback_exception(self, exc, val, tb):
        core.note_error("ui", "".join(traceback.format_exception(exc, val, tb))[-1500:])
        messagebox.showerror(APP_NAME, T("Something went wrong: {err}\nDetails are in errors.log next to the program.",
                                         err=f"{exc.__name__}: {val}"))

    def check_update(self):
        try:
            repo = HOMEPAGE.rstrip("/").split("github.com/")[1]
            tag = requests.get(f"https://api.github.com/repos/{repo}/releases/latest", headers=core.UA,
                               timeout=10).json().get("tag_name", "")
            num = lambda v: float(v.lstrip("vV"))     # versions are decimal: 2.1 < 2.11 < 2.2
            if tag and num(tag) > num(VERSION):
                self.newer = tag.lstrip("vV")
                self.after(0, self.show_update)
        except Exception:
            pass

    def show_update(self):
        if self.newer and getattr(self, "upd_btn", None) is not None and self.upd_btn.winfo_exists():
            self.upd_btn.configure(text=T("New version {v} - download", v=self.newer))
            self.upd_btn.pack(fill="x", padx=12, pady=(0, 6), before=self.ver_lbl)

    def build(self):
        for w in self.winfo_children():
            w.destroy()
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        side = ctk.CTkFrame(self, width=220, corner_radius=0)
        side.grid(row=0, column=0, sticky="ns")
        side.grid_propagate(False)
        logo = ctk.CTkFrame(side, fg_color="transparent")
        logo.pack(fill="x", padx=16, pady=(20, 18))
        ctk.CTkLabel(logo, text="♪", width=36, height=36, corner_radius=9, fg_color=ACCENT, text_color="white",
                     font=ctk.CTkFont(size=18, weight="bold")).pack(side="left")
        ctk.CTkLabel(logo, text=APP_NAME, font=ctk.CTkFont(size=19, weight="bold")).pack(side="left", padx=10)
        self.nav = {}
        for key, icon, name, cls in self.PAGES:
            b = ctk.CTkButton(side, text=T(name), anchor="w", height=38, corner_radius=8,
                              fg_color="transparent", text_color=("gray10", "gray90"),
                              hover_color=("gray75", "gray30"), command=lambda k=key: self.show(k))
            b.pack(fill="x", padx=10, pady=2)
            self.nav[key] = b
        ctk.CTkFrame(side, fg_color="transparent").pack(fill="both", expand=True)
        muted(side, "  " + T("Appearance")).pack(fill="x", padx=10)
        modes = [T("Dark"), T("Light"), T("System")]
        seg = ctk.CTkSegmentedButton(side, values=modes, command=lambda v: self.set_theme(("dark", "light", "system")[modes.index(v)]))
        seg.set(modes[("dark", "light", "system").index(self.settings.get("theme", "dark"))])
        seg.pack(fill="x", padx=12, pady=(4, 8))
        names = [n for c, n in i18n.LANGS]
        lang = ctk.CTkOptionMenu(side, values=names, command=lambda n: self.change_lang(i18n.LANGS[names.index(n)][0]))
        lang.set(dict(i18n.LANGS)[i18n.LANG])
        lang.pack(fill="x", padx=12, pady=(0, 6))
        self.upd_btn = ctk.CTkButton(side, text="", fg_color=GREEN, hover_color=GREEN_HOVER, height=30,
                                     command=lambda: webbrowser.open(HOMEPAGE.rstrip("/") + "/releases/latest"))
        self.ver_lbl = muted(side, f"  v{VERSION}" + (f" · {AUTHOR}" if AUTHOR else ""), font=ctk.CTkFont(size=11))
        self.ver_lbl.pack(fill="x", padx=10, pady=(0, 12))
        self.show_update()

        self.host = ctk.CTkFrame(self, fg_color="transparent", corner_radius=0)
        self.host.grid(row=0, column=1, sticky="nsew")
        self.pages = {}
        self.current = None
        self.show(self.settings.get("page", "covers"))

    def show(self, key):
        if key not in dict((k, c) for k, i, n, c in self.PAGES):
            key = "covers"
        if key not in self.pages:
            cls = next(c for k, i, n, c in self.PAGES if k == key)
            self.pages[key] = cls(self, self.host)
        for k, p in self.pages.items():
            if k != key:
                p.pack_forget()
        self.pages[key].pack(fill="both", expand=True)
        for k, b in self.nav.items():
            b.configure(fg_color=ACCENT if k == key else "transparent",
                        text_color="white" if k == key else ("gray10", "gray90"))
        self.current = key
        self.set("page", key)

    def set(self, k, v):
        self.settings[k] = v
        save_settings(self.settings)

    def set_theme(self, mode):
        self.set("theme", mode)
        ctk.set_appearance_mode(mode)
        if "covers" in self.pages:
            self.after(100, self.pages["covers"].style_list)
            self.after(120, self.pages["covers"].show_cands)

    def change_lang(self, code):
        if code == i18n.LANG:
            return
        cov = self.pages.get("covers")
        busy = any(getattr(p, "running", False) for p in self.pages.values()) or (cov and cov.loading_dir)
        if busy and not messagebox.askyesno(APP_NAME, T("A job is still running and will stop if you change the "
                                                        "language now. Change it anyway?")):
            return
        page = self.current
        self.set("lang", code)
        i18n.set_lang(code)
        self.build()
        if cov:
            self.show("covers")
            self.pages["covers"].take_over(cov)
            self.show(page)

    def close(self):
        self.set("geometry", self.geometry())
        cov = self.pages.get("covers")
        if cov:
            cov.auto_on = False
        core.cache_save()
        self.destroy()


def make_icon(path):
    from PIL import ImageDraw
    S = 256
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((8, 8, S - 8, S - 8), radius=52, fill=(31, 106, 165, 255))
    d.ellipse((40, 40, S - 40, S - 40), fill=(20, 22, 28, 255))
    for r in (70, 58, 46):
        d.ellipse((S / 2 - r, S / 2 - r, S / 2 + r, S / 2 + r), outline=(55, 58, 66, 255), width=2)
    d.ellipse((S / 2 - 26, S / 2 - 26, S / 2 + 26, S / 2 + 26), fill=(227, 167, 47, 255))
    d.ellipse((S / 2 - 6, S / 2 - 6, S / 2 + 6, S / 2 + 6), fill=(20, 22, 28, 255))
    d.rectangle((176, 54, 186, 150), fill="white")
    d.ellipse((150, 136, 188, 166), fill="white")
    d.polygon([(186, 54), (222, 72), (222, 92), (186, 76)], fill="white")
    im.save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return path


def main():
    if "--icon" in sys.argv:
        print(make_icon(sys.argv[sys.argv.index("--icon") + 1]))
        return
    App().mainloop()


if __name__ == "__main__":
    main()

