# Third-party notices

MP3 Tools is licensed under GPL-3.0. It uses the following libraries; the exe build bundles them.

| Library | License | Source |
|---|---|---|
| Python | PSF License | https://www.python.org |
| mutagen | GPL-2.0-or-later | https://github.com/quodlibet/mutagen |
| CustomTkinter | MIT | https://github.com/TomSchimansky/CustomTkinter |
| Pillow | MIT-CMU (HPND) | https://github.com/python-pillow/Pillow |
| requests | Apache-2.0 | https://github.com/psf/requests |
| numpy (optional) | BSD-3-Clause | https://github.com/numpy/numpy |
| soundfile (optional) | BSD-3-Clause | https://github.com/bastibe/python-soundfile |
| libsndfile (bundled with soundfile) | LGPL-2.1-or-later | https://github.com/libsndfile/libsndfile |
| PyInstaller (build only) | GPL-2.0 with bootloader exception | https://github.com/pyinstaller/pyinstaller |

The full license texts are included with each package (in the exe build: inside the `_internal` folder,
`*.dist-info/` directories). libsndfile is used as a separate shared library and can be replaced by the user.

## Online services

Cover pictures and metadata are looked up from Deezer, Apple iTunes Search API, MusicBrainz,
Cover Art Archive, Wikipedia / Wikimedia and Last.fm. This project is not affiliated with or
endorsed by any of them. Pictures remain the property of their respective owners.

