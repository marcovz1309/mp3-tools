# MP3 Tools

**Made by Marko Horvat** · free software, GPL-3.0

A small Windows tool for MP3 collections that are meant to be played **in the car** (USB stick).
Car head units are picky: they want ID3v2.3, one small baseline JPEG cover, clean tags and
sensible file names. MP3 Tools fixes that for a whole folder, and asks you only when it isn't sure.

![MP3 Tools: picking a cover](docs/screenshot.png)

**Languages:** English · Hrvatski · Deutsch

| Hrvatski | Deutsch |
|---|---|
| ![Hrvatski](docs/screenshot-hr.png) | ![Deutsch](docs/screenshot-de.png) |

*[Hrvatski niže / Croatian below](#hrvatski)*

## Features

- **Covers & tags**: finds covers and album / year / genre on Deezer, iTunes, MusicBrainz + Cover Art Archive
  and Wikipedia. Sure matches are saved automatically, everything else is shown as a grid of pictures
  to pick from (or paste your own with Ctrl+V).
- **Whole albums**: folders like `01.mp3, 02.mp3…` or `Track 03.mp3` are recognised by track lengths
  and get proper titles, numbers and names (`Artist - 03 - Title.mp3`).
- **Car friendly**: converts tags to ID3v2.3 (+ v1), shrinks covers to a baseline JPEG, removes old
  APE / Lyrics3 tags and ad junk (`www.…`).
- **Even loudness**: lossless MP3 gain change (like MP3Gain), measured in LUFS. Can be undone exactly.
- **USB stick sync**: copies only new / changed songs in sorted order, FAT32-safe names,
  optional playlists per genre and "New (last 30 days)".
- **Duplicates**: same artist + title + length; remix / live versions are kept apart. Nothing is deleted,
  duplicates are moved to a folder.
- **Song suggestions**: similar songs from Last.fm, with 30 s previews and 👍 / 👎 that the next run learns from.
- **Restore original**: before the first change, every file's original tags are backed up;
  one song or a whole folder can be put back exactly.
- English, Croatian and German interface; dark / light theme.

## Install

**Option A, ready program:** download the release zip, unzip, run `MP3 Tools.exe`.
The exe is not code-signed, so Windows SmartScreen may say "Windows protected your PC" →
*More info* → *Run anyway*.

**Option B, from source** (Python 3.10+):

```
pip install -r requirements.txt
python app.py
```

or just double-click `start.bat` (it installs what's missing the first time).
`numpy` and `soundfile` are only needed for the Loudness page.

**Option C, Mac** (from source, not tested much yet):

1. Install Python 3.12 from <https://www.python.org/downloads/macos/>. It includes Tk, which the window needs.
   With Homebrew Python, also run `brew install python-tk@3.12`.
2. Download this code (**Code** → **Download ZIP**) and unzip it.
3. In Terminal, in that folder:
   ```
   python3 -m pip install -r requirements.txt
   python3 app.py
   ```

On a Mac, paste a picture with the **Paste** button (Ctrl+V works, Cmd+V not yet).

Build your own exe: `build_exe.bat` (or `build_exe.bat lite` without the Loudness page).

Command line (no window): `python core.py "D:\Music" [--dry] [--no-rename] [--loudness] [--restore]`

## API keys

No keys are included. **Song suggestions** need your own free Last.fm API key:
log in at <https://www.last.fm/api/account/create>, any application name, leave the rest empty,
then paste the *API key* in **Settings**. Covers and tags work without any key.

Keys, settings, cache and backups are stored only on your computer, next to the program.

## Good to know

- Always try a copy of a few folders first. Backups are kept in `backup\` next to the program.
- Data comes from public services (Deezer, iTunes, MusicBrainz, Cover Art Archive, Wikipedia, Last.fm).
  Please respect their terms; the program waits between requests on purpose.
- Covers are copyrighted by their owners and are only embedded into your own files for personal use.

## License

GPL-3.0, see [LICENSE](LICENSE). Want to add something? Start with [AGENTS.md](AGENTS.md). Third-party libraries: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

## Hrvatski

**Napravio Marko Horvat** · slobodan softver, GPL-3.0

Mali Windows program za MP3 kolekcije koje se slušaju **u autu** (USB stick). Auto radio traži
ID3v2.3, jedan mali JPEG omot, čiste tagove i normalna imena datoteka. MP3 Tools to sredi za cijelu
mapu, a pita te samo kad nije siguran.

**Što radi:** omoti i tagovi (Deezer, iTunes, MusicBrainz, Wikipedia) s automatskim spremanjem sigurnih
pogodaka i ekranom za odabir slike · prepoznavanje cijelih albuma po trajanju pjesama · prilagodba za auto ·
ujednačena glasnoća bez gubitka kvalitete · kopiranje na stick s playlistama · duplikati · prijedlozi novih
pjesama (Last.fm) · vraćanje originala.

**Pokretanje:** `MP3 Tools.exe` iz zipa (SmartScreen: *Više informacija* → *Ipak pokreni*) ili
`start.bat` ako imaš Python.

**Ključevi:** u programu nema nikakvih ključeva. Za prijedloge pjesama upiši svoj besplatni Last.fm
ključ u **Postavkama**. Omoti i tagovi rade bez ključa. Sve (ključevi, postavke, backup) ostaje na tvom računalu.
