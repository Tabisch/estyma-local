"""Shared parts of the web UI pages: theme, navigation bar, language helpers.

Pages in ``pages/`` carry three markers that ``render`` fills in when the
page is served, so the navigation bar and the theme live in one place:

* ``<!--#common.css-->`` -> ``<style>`` with ``pages/common.css`` (theme
  colours, header, navigation bar, language switch),
* ``<!--#nav-->`` -> the navigation bar and the EN/DE switch, with the
  current page highlighted,
* ``<!--#common.js-->`` -> ``<script>`` with ``pages/common.js`` (navigation
  labels, ``withNav``, ``initialLang``, ``saveLang``).

A new page gets an entry in ``NAV`` here and its labels in ``common.js``.
"""

from __future__ import annotations

import html
import os

PAGES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pages")

# (path, translation key, English label), in the order shown.
NAV = (
    ("/", "nav.monitor", "Monitor"),
    ("/heating", "nav.heating", "Heating settings"),
    ("/batches", "nav.batches", "Pellet batches"),
    ("/events", "nav.events", "Events"),
    ("/registers", "nav.registers", "Registers"),
    ("/logs", "nav.logs", "Logs"),
    ("/settings", "nav.app", "Settings"),
)

LANG_SWITCH = ('<span class="range" id="lang" role="group" aria-label="Language">'
               '<button data-l="en" lang="en">EN</button><button data-l="de" lang="de">DE</button></span>')


def read_page(name: str) -> str:
    with open(os.path.join(PAGES, name), encoding="utf-8") as fh:
        return fh.read()


def nav_html(current: str) -> str:
    on = ' class="on"'
    links = "".join(
        f'<a{on if path == current else ""} href="{path}" data-i18n="{key}">{html.escape(label)}</a>'
        for path, key, label in NAV)
    return f"<nav>{links}</nav>\n  {LANG_SWITCH}"


def common_css() -> str:
    return "<style>\n" + read_page("common.css") + "</style>"


def common_js() -> str:
    return "<script>\n" + read_page("common.js") + "</script>"


def render(page: str, current: str) -> str:
    """Fill in the markers of a page served at ``current``."""
    return (page.replace("<!--#common.css-->", common_css())
                .replace("<!--#nav-->", nav_html(current))
                .replace("<!--#common.js-->", common_js()))


def render_file(name: str, current: str) -> bytes:
    return render(read_page(name), current).encode()
