# AGENTS.md

Notes for anyone (person or coding agent) who wants to change MP3 Tools.

## What it is

A Windows desktop tool that gets an MP3 collection ready for a car head unit:
covers, tags, file names, loudness, copying to a USB stick. It does as much as it can
on its own and asks the user only when it isn't sure.

Python 3.10+ (3.12 recommended for the exe), CustomTkinter for the window, mutagen for tags.

## Run and build

```
pip install -r requirements.txt
python app.py                  # window
python core.py "D:\Music"      # no window: --dry --force --no-rename --restore --loudness
build_exe.bat                  # PyInstaller onedir build + dist\MP3-Tools-<version>-windows.zip
```

`numpy` and `soundfile` are optional and only needed for loudness (`core.loudness_available()`).

There are no automated tests. Before a pull request, at least run `python -m py_compile *.py`
and open every page of the app in all three languages.

## Files

| File | What it holds |
|---|---|
| `core.py` | Everything without a window: text cleanup and matching, online sources (Deezer, iTunes, MusicBrainz, Spotify), cache, covers, album folders, tag writing, loudness, backup / restore, change log, batch mode and the CLI. |
| `finder.py` | Cover candidates for the review screen: scores hits from all sources, Wikipedia and web pictures, thumbnails. |
| `suggest.py` | "Suggestions" page: similar songs from Last.fm, skips what you already have, writes an HTML page with previews and ratings. |
| `tools.py` | USB stick sync (FAT32-safe names, playlists) and duplicates. |
| `app.py` | The window. `App` holds the sidebar and pages; `CoversPage` is the review screen; the other pages extend `TaskPage` (folder fields, Start/Stop, progress, log). |
| `i18n.py`, `translations.py` | `T("English text", **kw)` returns the text in the current language. Croatian and German are in `translations.py`. |
| `edition.py` | Name, version, version history, and the `PUBLIC` switch. |

## Rules that keep it safe

- **Every write goes through `core.save_tags()`** (or `shift_gain` / `strip_extra_tags`, which do the
  same). They call `backup_original()` first, so the user can always get the original file back.
  Never write tags with mutagen directly.
- Tags are saved as **ID3v2.3 + ID3v1**, covers as **one baseline JPEG, max 500 px, < 200 KB**
  (`fix_cover`, `to_jpeg`). Many cars can't read anything else.
- Files are never deleted. Duplicates are moved to a folder; renames go through `core.rename_file()`
  so restore knows the old name.
- Loudness changes only the MP3 frames' global gain (lossless, like MP3Gain). The number of steps
  is stored in `TXXX:MP3OMOTI_GAIN` (old name, kept for compatibility) and must survive `remove_junk`.
- Automatic saving only happens above `finder.SURE`, and only when the artist matches.
  When in doubt, leave the song for the user.

## Online sources

- All requests go through `core.get_json()`: disk cache (`cache.json`), a minimum gap per source
  (`core.wait`), and a 1-minute pause for MusicBrainz on HTTP 503. Please keep the gaps; they are
  what these free services ask for.
- Tags are always written in English (see `core.dz_genre`).
- `edition.FEATURES` switches sources off in the public build (Spotify, DuckDuckGo).
  A new source must work without a key or ask the user for their own; never commit keys.

## Threads and the window

Searching and saving run in background threads. **Background threads never touch widgets.**
They put messages on a queue (`results`, `q`) that the page reads in `poll()` on the UI thread.
Errors in callbacks and threads end up in `errors.log` next to the program.

## Text and languages

- Write UI text in English inside `T("...")`, with `{name}` placeholders for values.
- Add the Croatian and German line to `_ROWS` in `translations.py`, with the same placeholders.
- A missing translation just shows English, so nothing breaks, but please add it.

## Versions

`VERSION` and `HISTORY` are in `edition.py`. A bigger change raises the version by 0.1,
a small one by 0.01 (2.1 → 2.11 → 2.12 → 2.2). Add a line to `HISTORY` and use the version
as the release tag (`v2.12`). The app compares versions as decimal numbers to show "new version".

## Data next to the program

`settings.json`, `cache.json`, `errors.log`, `spotify_key.txt`, `lastfm_key.txt` and `backup\`
are the user's own files. They are in `.gitignore`; never add them to the repository or a release zip.
