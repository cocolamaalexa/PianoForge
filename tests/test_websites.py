"""The free-MIDI-sites list: both the sidebar disclosure and Setup Check."""

from PySide6.QtWidgets import QLabel

from pianoforge.app import setup_check, websites


EXPECTED = [
    ("BitMidi", "https://bitmidi.com"),
    ("MuseScore", "https://musescore.com"),
    ("VGMusic", "https://vgmusic.com"),
    ("Kunstderfuge", "https://kunstderfuge.com"),
    ("FreeMidi", "https://freemidi.org"),
]


def test_five_sites_with_urls_and_descriptions():
    assert [(s.name, s.url) for s in websites.MIDI_SITES] == EXPECTED
    assert all(site.blurb.strip() for site in websites.MIDI_SITES)
    # The descriptions are the promised one-liners.
    blurbs = " ".join(site.blurb for site in websites.MIDI_SITES)
    assert "no-signup" in blurbs
    assert "video game" in blurbs
    assert "Classical" in blurbs


def test_links_widget_has_five_wrapped_links(qapp):
    widget = websites.site_links_widget()
    labels = widget.findChildren(QLabel)
    assert len(labels) == 5
    texts = [label.text() for label in labels]
    for name, url in EXPECTED:
        assert any(url in text for text in texts), url
    for label in labels:
        assert label.wordWrap()
        assert not label.openExternalLinks()  # routed through open_site()


def test_clicking_a_link_opens_the_system_browser(qapp, monkeypatch):
    seen = []

    class _Stub:
        @staticmethod
        def openUrl(url):  # noqa: N802 - Qt name
            seen.append(url.toString())
            return True

    monkeypatch.setattr(websites, "QDesktopServices", _Stub)
    label = websites.site_label(websites.MIDI_SITES[0])
    label.linkActivated.emit(websites.MIDI_SITES[0].url)
    assert seen == ["https://bitmidi.com"]


def test_open_site_returns_qdesktopservices_result(qapp, monkeypatch):
    class _Stub:
        @staticmethod
        def openUrl(url):  # noqa: N802 - Qt name
            return url.scheme() == "https"

    monkeypatch.setattr(websites, "QDesktopServices", _Stub)
    assert websites.open_site("https://vgmusic.com") is True


def test_main_window_websites_disclosure_starts_collapsed(qapp, monkeypatch):
    from pianoforge.app import main_window
    from pianoforge.app.settings import AppSettings

    monkeypatch.setattr(main_window, "load_settings", lambda: AppSettings())
    window = main_window.MainWindow()
    try:
        section = window.websites_section
        assert section._button.text() == "Websites"
        assert section.is_expanded() is False
        section.set_expanded(True)
        assert section.is_expanded() is True
        labels = section.findChildren(QLabel)
        assert len(labels) == 5
        for _name, url in EXPECTED:
            assert any(url in label.text() for label in labels)
    finally:
        window.close()


def test_setup_check_lists_the_same_sites(qapp):
    dialog = setup_check.SetupCheckDialog(report=[])
    try:
        assert dialog.sites_section.is_expanded() is False
        dialog.sites_section.set_expanded(True)
        labels = dialog.sites_section.findChildren(QLabel)
        assert len(labels) == 5
        for _name, url in EXPECTED:
            assert any(url in label.text() for label in labels)
    finally:
        dialog.close()