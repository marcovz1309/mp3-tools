# -*- coding: utf-8 -*-
# Build flavour. The public release turns off sources whose terms don't allow this kind of use.
PUBLIC = True

FEATURES = {
    "spotify": not PUBLIC,      # Spotify Web API (own key)
    "web_search": not PUBLIC,   # unofficial DuckDuckGo image search
}

APP_NAME = "MP3 Alati"
VERSION = "2.0"
AUTHOR = "Marko Horvat"
HOMEPAGE = "https://github.com/marcovz1309/mp3-tools"
