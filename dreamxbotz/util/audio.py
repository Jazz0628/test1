"""
Audio extraction, language-aware search filters and delivery caption helpers.

Pure stdlib module (no bot/database imports) so it can be safely imported from
database/ia_filterdb.py, plugins and the Mini WebApp without circular imports.
"""

import html
import re
from functools import lru_cache

# Canonical language names and their lowercase release aliases (full names + abbreviations)
LANGUAGE_ALIASES = {
    "English": ("english", "eng"),
    "Hindi": ("hindi", "hin"),
    "Tamil": ("tamil", "tam"),
    "Telugu": ("telugu", "tel"),
    "Malayalam": ("malayalam", "mal"),
    "Kannada": ("kannada", "kan"),
    "Korean": ("korean", "kor"),
    "Japanese": ("japanese", "jpn"),
    "Bengali": ("bengali", "bangla", "ben"),
    "Marathi": ("marathi", "mar"),
    "Gujarati": ("gujarati", "guj"),
    "Punjabi": ("punjabi", "panjabi", "pun"),
    "Urdu": ("urdu", "urd"),
    "Arabic": ("arabic", "ara"),
    "French": ("french", "fre", "fra"),
    "German": ("german", "ger", "deu"),
    "Spanish": ("spanish", "spa"),
    "Russian": ("russian", "rus"),
    "Chinese": ("chinese", "chi"),
    "Portuguese": ("portuguese", "por"),
    "Italian": ("italian", "ita"),
    "Thai": ("thai",),
}

_ALIAS_TO_CANON = {
    alias: canon
    for canon, aliases in LANGUAGE_ALIASES.items()
    for alias in aliases
}

# Longest aliases first so full names match before abbreviations
_ALL_ALIASES_SORTED = sorted(_ALIAS_TO_CANON.keys(), key=len, reverse=True)
_LANG_TOKEN_RE = re.compile(
    r"\b(?:" + "|".join(_ALL_ALIASES_SORTED) + r")\b", re.IGNORECASE
)

# alias (lowercase) -> (field_pattern, caption_audio_line_patterns)
# Caption matching is restricted to the audio line (🔊 ... or Audio: ...) so 💬 subtitle
# languages in legacy documents do not get mistaken for audio languages.
_LANG_QUERY_PATTERNS = {}
for _canon, _aliases in LANGUAGE_ALIASES.items():
    _body = r"(?:" + "|".join(sorted(_aliases, key=len, reverse=True)) + r")"
    _field_pat = rf"\b{_body}\b"
    _cap_pats = [
        rf"🔊[^\n\r]*\b{_body}\b",
        rf"Audio\s*[:\-][^\n\r]*\b{_body}\b",
    ]
    for _alias in _aliases:
        _LANG_QUERY_PATTERNS[_alias] = (_field_pat, _cap_pats)

_TAG_RE = re.compile(r"<[^>]+>")
_AUDIO_EMOJI_LINE_RE = re.compile(r"🔊[^\n\r]*")
_AUDIO_LABEL_LINE_RE = re.compile(
    r"(?:^|\n)\s*(?:🎧\s*)?Audio\s*[:\-]\s*([^\n\r]+)", re.IGNORECASE
)
_NON_TITLE_LINE_PREFIXES = ("💬", "🎬", "⏳", "🔊", "🎞", "📺", "🔗", "📥")


def _canonical_languages_in(text: str) -> list:
    found = []
    for token in _LANG_TOKEN_RE.findall(text or ""):
        canon = _ALIAS_TO_CANON.get(token.lower())
        if canon and canon not in found:
            found.append(canon)
    return found


def _first_title_line(clean_caption: str) -> str:
    for line in (clean_caption or "").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith(_NON_TITLE_LINE_PREFIXES):
            return stripped
    return ""


def extract_audio_from_caption(caption: str, file_name: str = "") -> str:
    """
    Extract the audio language list from caption (preferring the 🔊 line so 💬 subtitle
    languages are not mixed in), falling back to Audio: lines and filename tags.
    Returns a canonical string like 'Tamil, Hindi, English' or '' if unknown.
    """
    clean_caption = html.unescape(_TAG_RE.sub(" ", str(caption or "")))

    # 1) Speaker emoji line: 🔊 English, Hindi, Korean
    m = _AUDIO_EMOJI_LINE_RE.search(clean_caption)
    if m:
        line = m.group(0).lstrip("🔊").strip()
        line = re.sub(
            r"^(?:audio|languages?)\s*[:\-]?\s*", "", line, flags=re.IGNORECASE
        ).strip()
        langs = _canonical_languages_in(line)
        if langs:
            return ", ".join(langs)
        if re.search(r"\bdual\b", line, re.IGNORECASE):
            return "Dual Audio"
        if re.search(r"\bmulti\b", line, re.IGNORECASE):
            return "Multi Audio"

    # 2) Explicit 'Audio: ...' line
    m2 = _AUDIO_LABEL_LINE_RE.search(clean_caption)
    if m2:
        langs = _canonical_languages_in(m2.group(1))
        if langs:
            return ", ".join(langs)

    # 3) Filename language tags (e.g. 'Tamil + Hindi + Eng' or '.English.Hindi.')
    sources = [str(file_name or "")]
    first_line = _first_title_line(clean_caption)
    if first_line:
        sources.append(first_line)
    for src in sources:
        if not src.strip():
            continue
        langs = _canonical_languages_in(src)
        if langs:
            return ", ".join(langs)
        if re.search(r"\bdual\b", src, re.IGNORECASE):
            return "Dual Audio"
        if re.search(r"\bmulti\b", src, re.IGNORECASE):
            return "Multi Audio"

    return ""


@lru_cache(maxsize=2048)
def _compile_ci(pattern: str):
    return re.compile(pattern, re.IGNORECASE)


def _audio_word_or(body_pattern: str) -> dict:
    field_regex = _compile_ci(rf"\b{body_pattern}\b")
    cap_regexes = [
        _compile_ci(rf"🔊[^\n\r]*\b{body_pattern}\b"),
        _compile_ci(rf"Audio\s*[:\-][^\n\r]*\b{body_pattern}\b"),
    ]
    return {
        "$or": [
            {"file_name": field_regex},
            {"audio": field_regex},
            *({"caption": cr} for cr in cap_regexes),
        ]
    }


def _word_to_mongo_or(word: str, use_caption_filter: bool) -> dict:
    """Build a single word's $or condition across filename, stored audio and caption."""
    cleaned = word.lower().strip(".,:;!()[]{}\"'")
    if cleaned in _LANG_QUERY_PATTERNS:
        # Language searches match stored audio field + filename + caption audio lines only.
        # Caption audio lines are included so pre-existing documents (indexed before
        # 'audio' field existed) match immediately without false-matching 💬 subtitles.
        field_pat, _ = _LANG_QUERY_PATTERNS[cleaned]
        inner_body = field_pat[2:-2]  # strip leading '\b' and trailing '\b'
        return _audio_word_or(inner_body)
    if cleaned in ("dual", "multi"):
        return _audio_word_or(cleaned)

    pattern = rf"(\b|[\.\+\-_]){re.escape(word)}(\b|[\.\+\-_])"
    w_regex = _compile_ci(pattern)
    fields = ["file_name"]
    if use_caption_filter:
        fields.append("caption")
    return {"$or": [{f: w_regex} for f in fields]}


def build_search_filter(query, use_caption_filter: bool = False, file_type=None):
    """
    Build a MongoDB filter where each query word can match independently across
    file_name, stored audio (and caption), in any order and across newlines.

    Accepts either a string query or a list of alternative query strings
    (used by season filter variations). Returns None for an empty query.
    """
    if isinstance(query, list):
        sub_filters = [
            build_search_filter(q, use_caption_filter=use_caption_filter)
            for q in query
            if q and str(q).strip()
        ]
        sub_filters = [f for f in sub_filters if f]
        if not sub_filters:
            return None
        mongo_filter = sub_filters[0] if len(sub_filters) == 1 else {"$or": sub_filters}
    else:
        q = str(query or "").strip()
        if not q:
            return None
        words = [w for w in q.split() if w]
        if not words:
            return None
        clauses = [_word_to_mongo_or(w, use_caption_filter) for w in words]
        mongo_filter = clauses[0] if len(clauses) == 1 else {"$and": clauses}

    if file_type:
        mongo_filter["file_type"] = file_type
    return mongo_filter


def get_doc_audio(doc) -> str:
    """Return stored audio for a document (umongo Document or dict), with caption fallback."""
    if isinstance(doc, dict):
        audio = doc.get("audio")
        caption = doc.get("caption")
        file_name = doc.get("file_name")
    else:
        audio = getattr(doc, "audio", None)
        caption = getattr(doc, "caption", None)
        file_name = getattr(doc, "file_name", None)
    if audio and str(audio).strip():
        return str(audio).strip()
    return extract_audio_from_caption(caption or "", file_name or "")


def build_delivery_caption(template, file_name="", file_size="", file_caption="", audio="") -> str:
    """
    Format CUSTOM_FILE_CAPTION (or group caption setting) for a delivered file.
    Supports {file_name}, {file_size}, {file_caption} and {audio} placeholders.
    When {audio} is not in the template (and caption doesn't already show 🔊),
    automatically appends a 🔊 audio line so audio info is always visible.
    """
    file_name = "" if file_name is None else str(file_name)
    file_size = "" if file_size is None else str(file_size)
    file_caption = "" if file_caption is None else str(file_caption)
    audio = (audio or "").strip()
    tpl = template or ""
    has_audio_placeholder = "{audio}" in tpl

    caption = ""
    if tpl:
        try:
            caption = tpl.format(
                file_name=file_name,
                file_size=file_size,
                file_caption=file_caption,
                audio=html.escape(audio) if audio else "",
            )
        except Exception:
            caption = ""

    if not caption:
        caption = f"<b>{html.escape(file_name)}</b>" if file_name else ""

    if audio and not has_audio_placeholder and "🔊" not in caption:
        audio_line = f"🔊 <b>{html.escape(audio)}</b>"
        caption = f"{caption.rstrip()}\n\n{audio_line}" if caption.strip() else audio_line

    if not caption and audio:
        caption = f"🔊 <b>{html.escape(audio)}</b>"
    return caption
