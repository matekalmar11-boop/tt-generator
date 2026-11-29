"""Find clip-worthy moments from what viewers clipped themselves.

Every Twitch clip a viewer creates during a stream is a vote that *something happened*.
We locate each viewer clip exactly in the VOD (audio cross-correlation), group overlapping
clips into moments, rank moments by how many people clipped them, and then cut a short clip
that starts right when the action starts.
"""

from __future__ import annotations

import json
import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from . import fetch
from .align import ALIGN_SR, decode, locate

FINE_HOP = 0.1  # seconds, for finding the onset of the action
JUNK_TITLES = {"twitchtok", "clip", "lol", "haha"}


@dataclass
class ViewerClip:
    id: str
    url: str
    title: str
    duration: float
    views: int
    created: int  # unix time
    vod_start: float | None = None  # exact position in the VOD, from alignment
    match: float = 0.0  # normalised correlation of the alignment

    @property
    def vod_end(self) -> float:
        return (self.vod_start or 0.0) + self.duration


@dataclass
class Moment:
    start: float  # our cut, VOD seconds
    end: float
    window: tuple[float, float]  # where the viewers' clips agree the moment is
    clips: list[ViewerClip] = field(default_factory=list)
    rise_db: float = 0.0  # how sharply the audio jumps at our start
    score: float = 0.0
    hype: int = 0

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def clippers(self) -> int:
        """Distinct clip titles ~ distinct people (the same person often clips twice)."""
        return len({c.title.strip().lower() for c in self.clips})

    @property
    def views(self) -> int:
        return sum(c.views for c in self.clips)

    def best_title(self, generic: set[str] | frozenset = frozenset()) -> str | None:
        """Most common meaningful viewer title - good caption material.
        ``generic``: lower-cased titles to ignore (see :func:`generic_titles`)."""
        counts: dict[str, int] = {}
        for c in self.clips:
            t = c.title.strip()
            if (len(t) >= 4 and t.lower() not in JUNK_TITLES and t.lower() not in generic
                    and any(v in t.lower() for v in "aeiouäöüy")):  # 'jfkf' = keyboard mash
                counts[t] = counts.get(t, 0) + c.views + 1
        return max(counts, key=counts.get) if counts else None


def generic_titles(moments: list[Moment], min_moments: int = 3) -> set[str]:
    """Titles used for many different moments (a clipper's standard title) say nothing about any of them."""
    seen: dict[str, int] = {}
    for m in moments:
        for t in {c.title.strip().lower() for c in m.clips}:
            seen[t] = seen.get(t, 0) + 1
    return {t for t, n in seen.items() if n >= min_moments}


# --------------------------------------------------------------------------- viewer clips


def clips_for_vod(info: dict, cache: Path | None = None, passes: int = 4, refresh: bool = False) -> list[ViewerClip]:
    """All viewer clips created while this VOD was live.

    Twitch's clip listing often stops paging early (same request: 578, 120, 80 entries), so it is
    fetched several times and merged - and merged with earlier runs via ``cache`` - until a pass
    brings nothing new. With a cache and no ``refresh`` the cached list is used as is, so re-runs
    pick the same moments.
    """
    t0, dur = int(info["timestamp"]), float(info["duration"])
    in_vod = lambda e: e.get("timestamp") and t0 <= e["timestamp"] <= t0 + dur + 300  # noqa: E731
    found: dict[str, dict] = {}
    if cache and cache.exists():
        found = {str(e["id"]): e for e in json.loads(cache.read_text()) if in_vod(e)}
        if found and not refresh:
            passes = 0
    for i in range(passes):
        try:
            entries = fetch.list_clips(info["channel"], fetch.clip_range_for(t0))
        except Exception as exc:  # a failed pass is no reason to give up on the others
            print(f"  clip list pass {i + 1} failed: {exc}")
            continue
        new = {str(e["id"]): e for e in entries if in_vod(e) and str(e["id"]) not in found}
        found.update(new)
        if i and not new:
            break
    if cache:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(list(found.values())))
    clips = [
        ViewerClip(str(e["id"]), e["url"], e.get("title") or "", float(e.get("duration") or 0),
                   int(e.get("view_count") or 0), int(e["timestamp"]))
        for e in found.values()
    ]
    return sorted(clips, key=lambda c: c.created)


def align_clips(clips: list[ViewerClip], vod_audio: Path, vod_t0: int, workdir: Path,
                min_match: float = 0.35, workers: int = 4) -> list[ViewerClip]:
    """Download each clip small, find its exact VOD position. Results are cached in workdir."""
    workdir.mkdir(parents=True, exist_ok=True)
    cache_file = workdir / "aligned.json"
    cache = json.loads(cache_file.read_text()) if cache_file.exists() else {}

    def one(c: ViewerClip) -> ViewerClip:
        if c.id in cache:
            c.vod_start, c.match = cache[c.id]
            return c
        path = fetch.download_clip(c.url, workdir / f"{c.id}_360.mp4", fmt="360/worst")
        needle = decode(path)
        guess = c.created - vod_t0 - c.duration  # creation time ~ just after the clip ends
        lo = max(guess - 240, 0)
        hay = decode(vod_audio, start=lo, duration=c.duration + 330)
        off, match = locate(needle, hay, ALIGN_SR)
        c.vod_start, c.match = lo + off, match
        path.unlink(missing_ok=True)  # only needed the audio
        return c

    with ThreadPoolExecutor(workers) as pool:
        done = list(pool.map(one, clips))
    cache.update({c.id: [c.vod_start, c.match] for c in done})
    cache_file.write_text(json.dumps(cache))
    return [c for c in done if c.match >= min_match]


def group_moments(clips: list[ViewerClip]) -> list[Moment]:
    """Overlapping viewer clips -> one moment; the window is where they agree."""
    groups: list[list[ViewerClip]] = []
    for c in sorted(clips, key=lambda c: c.vod_start):
        if groups and c.vod_start < max(x.vod_end for x in groups[-1]) - 5:
            groups[-1].append(c)
        else:
            groups.append([c])
    moments = []
    for g in groups:
        lo, hi = max(c.vod_start for c in g), min(c.vod_end for c in g)
        if hi - lo < 6:  # clips don't really agree -> the action is late in the first-ending clip
            hi = min(c.vod_end for c in g)
            lo = hi - 25
        moments.append(Moment(start=lo, end=hi, window=(lo, hi), clips=g))
    return moments


# --------------------------------------------------------------------------- cutting


def _levels(wave: np.ndarray, sr: int, hop: float) -> np.ndarray:
    n = int(sr * hop)
    frames = wave[: len(wave) // n * n].reshape(-1, n)
    return 20 * np.log10(np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1)) + 1e-9)


FLOOR_DB = -60.0  # noise gates produce exact digital silence (-inf dB); clamp it
PAUSE_DB = -45.0  # below this: nobody is talking


def _forward_power_db(lv: np.ndarray, n: int) -> np.ndarray:
    """Energy-average level of lv[i:i+n] for every i (len(lv) - n + 1 values)."""
    p = np.concatenate([[0.0], np.cumsum(10 ** (lv / 10))])
    return 10 * np.log10((p[n:] - p[:-n]) / n + 1e-12)


def cut_action(m: Moment, vod_audio: Path, min_len: float = 8.0, max_len: float = 15.0,
               lead: float = 0.8) -> Moment:
    """Cut so the clip opens on the climax of the moment.

    * climax = the loudest 2 s inside the moment window (laughing, shouting, reacting)
    * start  = where the phrase leading into it begins - right after the last speech pause, so
      there is no dead air - or ``lead`` s before the climax when there is no pause
    * end    = first speech pause after ``min_len`` (clean cut), at the latest ``max_len``
    """
    lo, hi = m.window
    a0 = max(lo - 5.0, 0)
    lv = _levels(decode(vod_audio, start=a0, duration=(hi - a0) + max_len + 3), ALIGN_SR, FINE_HOP)
    lv = np.maximum(lv, FLOOR_DB)
    k = lambda s: int(round(s / FINE_HOP))  # noqa: E731
    fwd = _forward_power_db(lv, k(2.0))
    i_lo, i_hi = k(lo - a0), min(k(hi - a0), len(fwd) - 1)
    if i_hi <= i_lo:
        m.start, m.end, m.rise_db = max(hi - 12, 0), hi, 0.0
        return m

    peak = i_lo + int(np.argmax(fwd[i_lo : i_hi + 1]))
    quiet = lv < PAUSE_DB
    onset, after_pause = peak, False
    for j in range(peak, max(peak - k(4.0), k(0.3)), -1):  # pause that ends right before the climax
        if not quiet[j] and quiet[j - k(0.3) : j].all():
            onset, after_pause = j, True
            break
    start_i = max(onset - (k(0.15) if after_pause else k(lead)), 0)

    end_i = start_i + k(max_len)
    for j in range(start_i + k(min_len), min(start_i + k(max_len), len(lv) - k(0.4))):
        if quiet[j : j + k(0.4)].all():
            end_i = j + k(0.2)
            break
    m.start = a0 + start_i * FINE_HOP
    m.end = a0 + min(max(end_i, start_i + k(min_len)), start_i + k(max_len)) * FINE_HOP
    m.rise_db = float(fwd[peak] - np.median(lv[i_lo : i_hi + 1]))  # climax vs. typical level here
    return m


def rank(moments: list[Moment], count: int) -> list[Moment]:
    for m in moments:
        if m.clips:  # audio-only moments arrive with their own score
            m.score = m.clippers + 0.3 * len(m.clips) + 0.5 * math.log1p(m.views)
    ordered = sorted(moments, key=lambda m: -m.score)
    picked: list[Moment] = []
    for m in ordered:
        if all(m.end <= p.start or m.start >= p.end for p in picked):
            picked.append(m)
        if len(picked) == count:
            break
    top = picked[0].score if picked else 0
    for m in picked:
        m.hype = int(round(100 * m.score / top)) if top > 0 else 0
    return picked


def best_source_clip(m: Moment) -> ViewerClip | None:
    """A viewer clip that fully covers our cut (to render from its 1440p file), most viewed first."""
    covering = [c for c in m.clips if c.vod_start <= m.start - 0.2 and c.vod_end >= m.end + 0.2]
    return max(covering, key=lambda c: (c.views, c.match)) if covering else None


def moment_dict(m: Moment) -> dict:
    d = asdict(m)
    d["clips"] = [{k: v for k, v in asdict(c).items() if k in ("id", "title", "views", "vod_start", "match")} for c in m.clips]
    d.update(duration=m.duration, clippers=m.clippers, views=m.views)
    return d
