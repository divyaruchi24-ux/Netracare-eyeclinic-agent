"""Phase 7 #1: accessibility options (larger text, read aloud) and the contrast-checked themes."""

from __future__ import annotations

import tomllib
from collections.abc import Callable
from pathlib import Path

from streamlit.testing.v1 import AppTest

from netracare.ui.accessibility import READ_ALOUD_HTML
from tests.fixtures_api import patient_email

ROOT = Path(__file__).resolve().parents[2]


def _contrast(a: str, b: str) -> float:
    def lum(h: str) -> float:
        c = [int(h.lstrip("#")[i : i + 2], 16) / 255 for i in (0, 2, 4)]
        c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]

    hi, lo = sorted([lum(a), lum(b)], reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_both_themes_meet_wcag_aaa_for_text() -> None:
    theme = tomllib.loads((ROOT / ".streamlit/config.toml").read_text(encoding="utf-8"))["theme"]
    for mode in ("light", "dark"):
        t = theme[mode]
        assert _contrast(t["textColor"], t["backgroundColor"]) >= 7.0, mode
        assert _contrast(t["textColor"], t["secondaryBackgroundColor"]) >= 7.0, mode
        assert _contrast(t["primaryColor"], t["backgroundColor"]) >= 4.5, mode


def test_read_aloud_script_never_embeds_reply_text() -> None:
    # A constant: it reads text already on the page, so no reply text reaches JavaScript.
    assert "st-key-reply-" in READ_ALOUD_HTML and "speechSynthesis" in READ_ALOUD_HTML
    assert "{" not in READ_ALOUD_HTML.split("<script>")[0]  # no template placeholders


def test_toggles_render_and_apply(ui: Callable[[str | None], AppTest]) -> None:
    at = ui(patient_email("P010"))
    assert not at.exception
    labels = {t.label for t in at.toggle}
    assert {"Larger text", "Read replies aloud"} <= labels
    next(t for t in at.toggle if t.label == "Larger text").set_value(True).run()
    next(t for t in at.toggle if t.label == "Read replies aloud").set_value(True).run()
    assert not at.exception
    at.switch_page("app_pages/chat.py").run()
    assert not at.exception, at.exception
