# -*- coding: utf-8 -*-
"""Tiny translation helper. Source strings are English; see translations.py."""
import locale

LANGS = [("hr", "Hrvatski"), ("en", "English"), ("de", "Deutsch")]
LANG = "en"


def set_lang(code):
    global LANG
    LANG = code if code in dict(LANGS) else "en"


def system_lang():
    try:
        code = (locale.getlocale()[0] or "").lower()
    except Exception:
        code = ""
    if code.startswith(("hr", "croatian", "bs", "bosnian", "sr", "serbian")):
        return "hr"
    if code.startswith(("de", "german")):
        return "de"
    return "en"


def T(s, **kw):
    from translations import TR
    t = TR.get(LANG, {}).get(s, s)
    return t.format(**kw) if kw else t

