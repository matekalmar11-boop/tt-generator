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

    def best_title(self) -> str | None:
        """Most common meaningful viewer title - good caption material."""
        counts: dict[str, int] = {}
        for c in self.clips:
            t = c.title.strip()
            if len(t) >= 4 and t.lower() not in JUNK_TITLES:
                counts[t] = counts.get(t, 0) + c.views + 1
        return max(counts, key=counts.get) if counts else None


# --------------------------------------------------------------------------- viewer clips


def clips_for_vod(info: dict, cache: Path | None = None, passes: int = 4) -> list[ViewerClip]:
    """All viewer clips created while this VOD was live.

    Twitch's clip listing often stops paging early (same request: 578, 120, 80 entries), so it is
    fetched several times and merged - and merged with earlier runs via ``cache`` - until a pass
    brings nothing new.
    """
    t0, dur = int(info["timestamp"]), float(info["duration"])
    in_vod = lambda e: e.get("timestamp") and t0 <= e["timestamp"] <= t0 + dur + 300  # noqa: E731
    found: dict[str, dict] = {}
    if cache and cache.exists():
        found = {e["id"]: e for e in json.loads(cache.read_text()) if in_vod(e)}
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


def cut_action(m: Moment, vod_audio: Path, min_len: float = 8.0, max_len: float = 15.0,
               lead: float = 0.8) -> Moment:
    """Start ``lead`` s before the sharpest audio jump in the moment window, end when it calms down."""
    lo, hi = m.window
    ctx = 4.0
    a0 = max(lo - ctx, 0)
    lv = _levels(decode(vod_audio, start=a0, duration=(hi - a0) + max_len + ctx), ALIGN_SR, FINE_HOP)
    k = lambda s: int(round(s / FINE_HOP))  # noqa: E731
    pre, post = k(3.0), k(1.5)

    best_t, best_rise = None, -np.inf
    for i in range(max(k(lo - a0), pre), min(k(hi - a0), len(lv) - post)):
        rise = lv[i : i + post].mean() - lv[i - pre : i].mean()
        if rise > best_rise:
            best_t, best_rise = i, rise
    if best_t is None:
        m.start, m.end, m.rise_db = hi - 12, hi, 0.0
        return m

    onset = a0 + best_t * FINE_HOP
    base = lv[best_t - pre : best_t].mean()
    peak = lv[best_t : best_t + k(max_len)].max()
    start = max(onset - lead, 0)
    end = start + max_len
    calm = base + 0.35 * (peak - base)
    for i in range(best_t + k(min_len - lead), min(best_t + k(max_len), len(lv) - post)):
        if lv[i : i + post].mean() < calm:  # reaction is over
            end = a0 + i * FINE_HOP + 0.6
            break
    m.start, m.end, m.rise_db = start, min(max(end, start + min_len), start + max_len), float(best_rise)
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
