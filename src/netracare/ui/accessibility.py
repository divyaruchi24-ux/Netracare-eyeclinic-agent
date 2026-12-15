"""Accessibility options (Phase 7, improvement #1): an eye clinic's patients often see poorly.

* **Contrast:** native light and dark themes in `.streamlit/config.toml`, both contrast-checked
  (body text well above WCAG AA). Viewers switch in the app menu (Settings → Theme).
* **Larger text:** a toggle that scales the page text (a static stylesheet, no user content).
* **Read aloud:** the browser's own speech synthesis reads the latest assistant reply. The script
  is a fixed constant: it reads the text already shown on the page (from the reply's keyed
  container), so no reply text is ever embedded in JavaScript.
"""

from __future__ import annotations

import streamlit as st

LARGE_TEXT_CSS = """
<style>
.stApp, .stApp p, .stApp li, .stApp label, .stApp input, .stApp textarea,
.stApp [data-baseweb="select"] { font-size: 1.2rem !important; line-height: 1.6 !important; }
.stApp h1 { font-size: 2.4rem !important; }
.stApp h2, .stApp h3 { font-size: 1.7rem !important; }
.stApp button p { font-size: 1.15rem !important; }
</style>
"""

# A constant script: speaks the text of the latest element whose class starts with
# `st-key-reply-` (each assistant reply is wrapped in `st.container(key="reply-<id>")`).
READ_ALOUD_HTML = """
<button type="button" id="netracare-read-aloud"
  aria-label="Read the latest reply aloud"
  style="padding:0.4rem 0.9rem;border-radius:0.5rem;border:1px solid currentColor;
         background:transparent;color:inherit;font:inherit;cursor:pointer">
  Read the latest reply aloud
</button>
<script>
(function () {
  const btn = document.getElementById("netracare-read-aloud");
  if (!btn || !("speechSynthesis" in window)) { if (btn) btn.disabled = true; return; }
  btn.onclick = function () {
    const replies = document.querySelectorAll('[class*="st-key-reply-"]');
    if (!replies.length) return;
    const text = replies[replies.length - 1].innerText;
    window.speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text);
    u.rate = 0.95;
    window.speechSynthesis.speak(u);
  };
})();
</script>
"""

LARGE_KEY = "a11y_large_text"
TTS_KEY = "a11y_read_aloud"


def settings_panel() -> None:
    """Sidebar controls; kept for the browser session."""
    with st.expander("Accessibility", icon=":material/accessibility_new:"):
        st.toggle("Larger text", key=LARGE_KEY)
        st.toggle("Read replies aloud", key=TTS_KEY, help="Adds a button to the chat.")
        st.caption("High contrast: open the app menu (⋮) → Settings → Theme → Light or Dark.")


def apply() -> None:
    if st.session_state.get(LARGE_KEY):
        st.html(LARGE_TEXT_CSS)


def read_aloud_button() -> None:
    if st.session_state.get(TTS_KEY):
        st.html(READ_ALOUD_HTML, unsafe_allow_javascript=True)
