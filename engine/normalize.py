import re
import unicodedata

TRACK_NOISE_PATTERNS = [
    r"\s*\((?:[^)]*?\b(?:remaster(?:ed)?|anniversary|deluxe|bonus\s*track|radio\s*edit|single\s*version|album\s*version|explicit|clean|official\s*(?:music\s*)?(?:video|audio|lyric\s*video)|lyric\s*video|lyrics|audio|hd|hq|4k)\b[^)]*)\)",
    r"\s*\[(?:[^\]]*?\b(?:remaster(?:ed)?|anniversary|deluxe|bonus\s*track|radio\s*edit|official\s*(?:music\s*)?(?:video|audio|lyric\s*video)|lyric\s*video|lyrics|audio|hd|hq|4k)\b[^\]]*)\]",
    r"\s*-\s*(?:\d{4}\s*)?remaster(?:ed)?(?:\s*\d{4})?.*$",
    r"\s*-\s*(?:bonus\s*track|radio\s*edit|single\s*version|album\s*version).*$",
]

NON_MUSIC_APPLE_GENRES = {
    "audiobook",
    "audiobooks",
    "podcast",
    "podcasts",
    "spoken word",
    "books & spoken",
    "voice memo",
    "voice memos",
}

NON_MUSIC_GENRE_KEYWORDS = (
    "audiobook",
    "podcast",
    "lecture",
    "self-development",
)

HOMOGLYPH_MAP = str.maketrans({
    "я": "r", "Я": "r",
    "ø": "o", "Ø": "o",
    "ß": "ss",
    "ð": "d", "Ð": "d",
    "þ": "th", "Þ": "th",
    "ł": "l", "Ł": "l",
})


def strip_accents(text: str) -> str:
    text = text.translate(HOMOGLYPH_MAP).replace("æ", "ae").replace("Æ", "ae").replace("œ", "oe").replace("Œ", "oe")
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def normalize_artist_key(name: str) -> str:
    """Return canonical artist key for cross-platform deduplication."""
    if not name:
        return ""
    s = name.strip()
    s = re.sub(r"\s*-\s*Topic$", "", s, flags=re.IGNORECASE)
    s = strip_accents(s).lower()
    s = s.replace("&", " and ")
    s = re.sub(r"^the\s+", "", s)
    s = re.sub(r"[^\w\s]", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def clean_artist_display(name: str) -> str:
    if not name:
        return ""
    s = re.sub(r"\s*-\s*Topic$", "", name.strip(), flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", s).strip()


def normalize_track_key(title: str) -> str:
    """Return canonical track key (paired with artist_key) across Spotify, Apple Music, and YouTube."""
    if not title:
        return ""
    s = title.strip()
    for pat in TRACK_NOISE_PATTERNS:
        s = re.sub(pat, "", s, flags=re.IGNORECASE)
    s = strip_accents(s).lower()
    s = s.replace("&", " and ")
    s = re.sub(r"[^\w\s]", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def is_non_music_apple_item(item: dict) -> bool:
    genre = (item.get("genre") or "").strip().lower()
    if genre in NON_MUSIC_APPLE_GENRES:
        return True
    if any(kw in genre for kw in NON_MUSIC_GENRE_KEYWORDS):
        return True
    if (item.get("total_time_ms") or 0) > 38 * 60 * 1000:
        return True
    title = (item.get("title") or "").strip().lower()
    artist = (item.get("artist") or "").strip()
    if not artist and ("voice memo" in title or title.endswith(".m4a")):
        return True
    return False


TALKING_OR_FILLER_RE = re.compile(
    r"\b("
    r"interview|commentary|track[- ]by[- ]track|spoken\s*word|dialogue|monologue|"
    r"skit|outtake|outtakes|studio\s*chat|making\s*of|band\s*discussion|"
    r"intro|introduction|outro|interlude|prelude|prologue|epilogue|"
    r"in\s+the\s+style\s+of|"
    r"christmas|xmas|santa\s+claus|santa\s+claws|jingle\s+bells|silent\s+night"
    r")\b",
    re.IGNORECASE,
)

NON_STUDIO_PENALTY_RE = re.compile(
    r"\b(live\s+at|live\s+in|live\s+from|\(live\)|\[live\]|demo|demos|rehearsal|tribute\s+to|karaoke|instrumental\s+version)\b",
    re.IGNORECASE,
)


def is_talking_or_filler_track(title: str, album: str = "", duration_sec: int = 0) -> bool:
    """Detect deluxe-edition interviews, track-by-track commentary, <45s album skits/intros, and holiday novelty tracks."""
    t = (title or "").strip()
    a = (album or "").strip()
    if not t:
        return True
    if 0 < duration_sec < 45:
        return True
    if TALKING_OR_FILLER_RE.search(t):
        return True
    if re.search(r"\b(commentary|interview|christmas|xmas|tribute\s+to)\b", a, flags=re.IGNORECASE):
        return True
    return False


def representative_studio_bonus(title: str, album: str = "") -> int:
    """Prefer clean original studio tracks over live bootlegs, demos, or karaoke covers."""
    penalty = 0
    combined = f"{title or ''} {album or ''}"
    if NON_STUDIO_PENALTY_RE.search(combined):
        penalty -= 35000
    if "re-recorded" in combined.lower():
        penalty -= 15000
    return penalty
