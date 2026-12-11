"""Where to find free MIDI files, and the little widget that links to them.

One list is shared by the Library sidebar and the Setup Check dialog so the
links never drift apart. Opening goes through ``QDesktopServices`` (the
system browser), never an embedded web view.
"""

from __future__ import annotations

from dataclasses import dataclass
from html import escape


from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget


@dataclass(frozen=True)
class MidiSite:
    """A free MIDI site: display name, link and a one-line description."""

    name: str
    url: str
    blurb: str


#: Free MIDI libraries, in the order they are shown.
MIDI_SITES: tuple[MidiSite, ...] = (
    MidiSite(
        "BitMidi",
        "https://bitmidi.com",
        "Fast, no-signup pop & meme MIDIs",
    ),
    MidiSite(
        "MuseScore",
        "https://musescore.com",
        "Community solo piano arrangements (free account to download MIDI)",
    ),
    MidiSite(
        "VGMusic",
        "https://vgmusic.com",
        "30,000+ free video game MIDIs",
    ),
    MidiSite(
        "Kunstderfuge",
        "https://kunstderfuge.com",
        "Classical solo piano MIDI archive",
    ),
    MidiSite(
        "FreeMidi",
        "https://freemidi.org",
        "Pop, rock & holiday MIDIs",
    ),
)


def open_site(url: str) -> bool:
    """Open a site in the user's browser."""
    return QDesktopServices.openUrl(QUrl(url))


#: Link colour, styled inline so it matches the theme without relying on the
#: platform palette (which paints links on the wrong background).
LINK_COLOR = "#0a84ff"
TEXT_COLOR = "#ececf2"


def site_label(site: MidiSite, parent=None) -> QLabel:
    """A wrapped rich-text link: the site name, then its one-liner."""
    href = escape(site.url, quote=True)
    label = QLabel(
        f'<a href="{href}" style="color:{LINK_COLOR};'
        f' text-decoration:none;">{escape(site.name)}</a>'
        f'<span style="color:{TEXT_COLOR};"> - {escape(site.blurb)}</span>',
        parent,
    )
    label.setTextFormat(Qt.RichText)
    label.setWordWrap(True)
    label.setOpenExternalLinks(False)  # route through open_site(), testable
    label.setCursor(Qt.PointingHandCursor)
    label.setToolTip(f"{site.name} - {site.blurb}\n{site.url}")
    label.linkActivated.connect(open_site)
    return label


def site_links_widget(parent=None) -> QWidget:
    """A plain vertical stack of :data:`MIDI_SITES` links."""
    box = QWidget(parent)
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(3)
    for site in MIDI_SITES:
        layout.addWidget(site_label(site, box))
    return box