# -*- coding: utf-8 -*-
# Build flavour. The public release turns off sources whose terms don't allow this kind of use.
PUBLIC = True

FEATURES = {
    "spotify": not PUBLIC,      # Spotify Web API (own key)
    "web_search": not PUBLIC,   # unofficial DuckDuckGo image search
}

APP_NAME = "MP3 Tools"
VERSION = "2.12"

# version history, newest first
HISTORY = [
    ("2.12", "Changing the language keeps the loaded folder"),
    ("2.11", "Genres are always saved in English, status label colours"),
    ("2.1", "Cleaner screens (no cut-off text, no tiny icons), errors are written to errors.log, "
            "update check, faster song list, version history"),
    ("2.0", "New look, languages (HR / EN / DE), USB stick, duplicates, suggestions, restore original"),
]
AUTHOR = "Marko Horvat"
HOMEPAGE = "https://github.com/marcovz1309/mp3-tools"

