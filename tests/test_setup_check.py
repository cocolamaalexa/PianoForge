"""Setup Check: accessibility + optional tool status, with one-click fixes."""

from pianoforge.platform import macos


def test_accessibility_status_grants_plainly():
    granted, label = macos.accessibility_status(trusted=True)

    assert granted is True
    assert label == "Granted"


def test_accessibility_status_explains_what_breaks():
    granted, label = macos.accessibility_status(trusted=False)

    assert granted is False
    assert label == "Required for Roblox & Global Hotkeys"


def test_accessibility_status_uses_the_platform_probe(monkeypatch):
    seen = []

    def fake_probe(prompt=False):
        seen.append(prompt)
        return True

    monkeypatch.setattr(macos, "is_accessibility_trusted", fake_probe)

    assert macos.accessibility_status()[0] is True
    assert seen == [False]


def test_tools_status_is_installed_when_both_resolve():
    status = macos.youtube_tools_status(
        found={"yt-dlp": "/opt/homebrew/bin/yt-dlp", "ffmpeg": "/opt/homebrew/bin/ffmpeg"}
    )

    assert status["ok"] is True
    assert status["missing"] == []
    assert "Installed" in status["label"]
    assert status["command"] == ""


def test_tools_status_names_the_missing_tool_and_the_brew_fix():
    status = macos.youtube_tools_status(
        found={"yt-dlp": None, "ffmpeg": "/opt/homebrew/bin/ffmpeg"}
    )

    assert status["ok"] is False
    assert status["missing"] == ["yt-dlp"]
    assert status["label"] == "Missing: yt-dlp"
    assert status["command"] == "brew install yt-dlp ffmpeg"


def test_tools_status_lists_every_missing_tool():
    status = macos.youtube_tools_status(found={})

    assert status["missing"] == ["yt-dlp", "ffmpeg"]
    assert status["label"] == "Missing: yt-dlp, ffmpeg"


def test_tools_status_uses_the_audio_pipeline_resolution(monkeypatch):
    from pianoforge.core import audio_io

    monkeypatch.setattr(
        audio_io, "_resolve_tool",
        lambda name: "/usr/local/bin/" + name if name == "ffmpeg" else None,
    )

    status = macos.youtube_tools_status()

    assert status["tools"] == {"yt-dlp": None, "ffmpeg": "/usr/local/bin/ffmpeg"}
    assert status["missing"] == ["yt-dlp"]


def test_setup_report_has_both_rows_with_their_fixes(monkeypatch):
    monkeypatch.setattr(macos, "accessibility_status", lambda: (False, "Required"))

    rows = macos.setup_report(found={"yt-dlp": "/x", "ffmpeg": "/y"})

    assert [row["key"] for row in rows] == ["accessibility", "youtube"]
    assert rows[0]["ok"] is False
    assert rows[0]["action"] == "open_accessibility"
    assert rows[0]["action_label"] == "Open Accessibility Settings"
    assert rows[1]["ok"] is True
    assert rows[1]["action"] == ""


def test_setup_report_offers_the_brew_command_when_tools_are_missing(monkeypatch):
    monkeypatch.setattr(macos, "accessibility_status", lambda: (True, "Granted"))

    rows = macos.setup_report(found={})

    youtube = rows[1]
    assert youtube["command"] == "brew install yt-dlp ffmpeg"
    assert youtube["action"] == "copy_command"
    assert youtube["action_label"] == "Copy Command"


def test_accessibility_settings_url_targets_the_privacy_pane():
    assert macos.ACCESSIBILITY_PANE_URL.startswith("x-apple.systempreferences:")
    assert "Privacy_Accessibility" in macos.ACCESSIBILITY_PANE_URL


def test_open_accessibility_settings_opens_the_pane(monkeypatch):
    monkeypatch.setattr(macos, "is_macos", lambda: True)
    calls = []

    opened = macos.open_accessibility_settings(
        opener=lambda argv, check=False: calls.append(argv)
    )

    assert opened is True
    assert calls == [["open", macos.ACCESSIBILITY_PANE_URL]]


def test_open_accessibility_settings_is_a_no_op_off_mac(monkeypatch):
    monkeypatch.setattr(macos, "is_macos", lambda: False)

    assert macos.open_accessibility_settings(opener=lambda *a, **k: None) is False


# -------------------------------------------------------------------- dialog
def test_dialog_shows_each_status_and_its_button(qapp):
    from pianoforge.app.setup_check import SetupCheckDialog

    rows = [
        {
            "key": "accessibility",
            "title": "Accessibility permission",
            "label": "Required for Roblox & Global Hotkeys",
            "ok": False,
            "action": "open_accessibility",
            "action_label": "Open Accessibility Settings",
        },
        {
            "key": "youtube",
            "title": "YouTube download tools (yt-dlp & ffmpeg)",
            "label": "Missing: yt-dlp",
            "ok": False,
            "command": "brew install yt-dlp ffmpeg",
            "action": "copy_command",
            "action_label": "Copy Command",
        },
    ]
    dialog = SetupCheckDialog(report=rows)
    try:
        assert dialog.button_for("open_accessibility") is not None
        copy = dialog.button_for("copy_command")
        assert copy is not None

        copy.click()
        assert qapp.clipboard().text() == "brew install yt-dlp ffmpeg"
        assert copy.text() == "Copied"
    finally:
        dialog.close()


def test_dialog_opens_accessibility_settings(qapp, monkeypatch):
    from pianoforge.app import setup_check

    seen = []
    monkeypatch.setattr(
        setup_check.macos, "open_accessibility_settings",
        lambda **kw: seen.append(True),
    )
    dialog = setup_check.SetupCheckDialog(report=[
        {
            "key": "accessibility",
            "title": "Accessibility permission",
            "label": "Required",
            "ok": False,
            "action": "open_accessibility",
            "action_label": "Open Accessibility Settings",
        },
    ])
    try:
        dialog.button_for("open_accessibility").click()
        assert seen == [True]
    finally:
        dialog.close()


def test_dialog_recheck_refreshes_statuses(qapp, monkeypatch):
    from pianoforge.app import setup_check

    state = {"trusted": False}
    monkeypatch.setattr(
        setup_check.macos, "setup_report",
        lambda: [
            {
                "key": "accessibility",
                "title": "Accessibility permission",
                "label": "Granted" if state["trusted"] else "Required",
                "ok": state["trusted"],
                "action": "open_accessibility",
                "action_label": "Open Accessibility Settings",
            }
        ],
    )
    dialog = setup_check.SetupCheckDialog(report=[{
        "key": "accessibility",
        "title": "Accessibility permission",
        "label": "Required",
        "ok": False,
    }])
    try:
        state["trusted"] = True
        dialog.recheck()
        assert dialog._labels["accessibility"].text() == "Granted"
        assert dialog._markers["accessibility"].text() == "\u2713"
    finally:
        dialog.close()


def test_main_window_has_a_setup_check_button_and_menu_entry(qapp):
    from pianoforge.app.main_window import MainWindow

    window = MainWindow()
    try:
        assert window.setup_btn.text() == "Setup Check"
        texts = [
            action.text()
            for entry in window.menuBar().actions()
            for action in (entry.menu().actions() if entry.menu() else [])
        ]
        assert any("Setup Check" in text for text in texts)
    finally:
        window.close()