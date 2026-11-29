"""Hook text, caption and hashtags per clip.

Hooks are generic templates (the tool doesn't understand what is *said* in a clip),
so treat them as a starting point and swap in something specific when you can.
"""

from __future__ import annotations

HOOKS = {
    "de": {
        "high": [
            "{s} flippt komplett aus",
            "Das hat keiner kommen sehen",
            "Das war ZU viel für {s}",
            "{s} hat damit NIE gerechnet",
            "Absolutes Chaos bei {s}",
            "Der Moment, der alles verändert",
        ],
        "mid": [
            "Wartet auf das Ende",
            "{s} live und ungefiltert",
            "Das musst du gesehen haben",
            "Wie kann das passieren?",
            "Nur {s} schafft sowas",
            "Moment für die Ewigkeit",
        ],
        "tags": ["twitch", "twitchclips", "streamer", "fyp", "fürdich", "viral"],
    },
    "en": {
        "high": [
            "{s} completely loses it",
            "Nobody saw this coming",
            "This was TOO much for {s}",
            "{s} did NOT expect this",
            "Absolute chaos on {s}'s stream",
            "The moment that changed everything",
        ],
        "mid": [
            "Wait for the end",
            "{s} live and unfiltered",
            "You have to see this",
            "How is this even possible?",
            "Only {s} can pull this off",
            "A moment for the ages",
        ],
        "tags": ["twitch", "twitchclips", "streamer", "fyp", "foryou", "viral"],
    },
}


def make_caption(
    streamer: str,
    hype: int,
    index: int,
    lang: str = "de",
    extra_tags: list[str] | None = None,
    max_tags: int = 7,
    title: str | None = None,
) -> dict:
    """Caption text for the post (never burned into the video). ``title`` - e.g. what viewers
    called their clip of this moment - wins over the generic templates."""
    pack = HOOKS.get(lang, HOOKS["de"])
    pool = pack["high"] if hype >= 75 else pack["mid"]
    hook = title.strip() if title and title.strip() else pool[index % len(pool)].format(s=streamer)

    tags = [streamer] + (extra_tags or []) + pack["tags"]
    seen: set[str] = set()
    hashtags = []
    for t in tags:
        t = t.lstrip("#").replace(" ", "")
        if t and t.lower() not in seen:
            seen.add(t.lower())
            hashtags.append("#" + t)
    hashtags = hashtags[:max_tags]

    emoji = "🔥😱" if hype >= 75 else "👀"
    return {
        "hook": hook,
        "hashtags": hashtags,
        "caption": f"{hook} {emoji} {' '.join(hashtags)}",
    }
