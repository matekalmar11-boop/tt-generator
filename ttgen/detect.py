"""Highlight detection.

Signals (no ML models, no network):

* **Audio excitement** - how far the loudness rises above the *local* baseline
  (rolling median), in robust z-score units. Screaming, laughing and sudden
  reactions stand out; a generally loud game does not.
* **Chat activity** (optional) - message-rate spikes from a downloaded chat log.

The result is a ranked list of non-overlapping clip windows. "Hype" is a
heuristic *relative* to the analysed VOD - it can't promise virality.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

SR = 16_000  # analysis sample rate
HOP = 0.5  # seconds per analysis step
BASELINE_WIN = 120  # hops (= 60 s) for the rolling baseline
SILENCE_DB = -55.0  # below this a hop is treated as silence


@dataclass
class Candidate:
    start: float  # seconds, relative to the analysed media
    end: float
    peak: float  # time of the loudest moment
    raw_score: float
    hype: int = 0  # 0-100, relative to the best clip of this run

    @property
    def duration(self) -> float:
        return self.end - self.start


# --------------------------------------------------------------------------- audio


def audio_levels(path: str | Path, start: float | None = None, end: float | None = None) -> np.ndarray:
    """Loudness in dBFS per HOP, streamed through ffmpeg (constant memory)."""
    cmd = ["ffmpeg", "-v", "error", "-nostdin"]
    if start:
        cmd += ["-ss", str(start)]
    cmd += ["-i", str(path)]
    if end is not None:
        cmd += ["-t", str(end - (start or 0))]
    cmd += ["-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]

    hop_samples = int(SR * HOP)
    chunk_bytes = hop_samples * 2 * 120
    levels: list[np.ndarray] = []
    leftover = b""
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        assert proc.stdout is not None
        while True:
            buf = proc.stdout.read(chunk_bytes)
            if not buf:
                break
            buf = leftover + buf
            usable = (len(buf) // (hop_samples * 2)) * hop_samples * 2
            leftover = buf[usable:]
            if usable:
                levels.append(_rms_db(np.frombuffer(buf[:usable], dtype="<i2"), hop_samples))
        err = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
    if proc.returncode:
        raise RuntimeError(f"ffmpeg audio decode failed: {err.strip()[-400:]}")
    if not levels:
        raise RuntimeError("no audio decoded - does the file have an audio track?")
    return np.concatenate(levels)


def _rms_db(samples: np.ndarray, hop_samples: int) -> np.ndarray:
    frames = samples.reshape(-1, hop_samples).astype(np.float32) / 32768.0
    rms = np.sqrt(np.mean(frames**2, axis=1) + 1e-12)
    return 20.0 * np.log10(rms)


# --------------------------------------------------------------------------- scoring


def _rolling_median(x: np.ndarray, win: int) -> np.ndarray:
    win = min(win, len(x)) | 1  # odd, bounded by length
    pad = win // 2
    padded = np.pad(x, pad, mode="edge")
    view = np.lib.stride_tricks.sliding_window_view(padded, win)
    return np.median(view, axis=1)


def _smooth(x: np.ndarray, hops: int) -> np.ndarray:
    if hops <= 1:
        return x
    return np.convolve(x, np.ones(hops) / hops, mode="same")


def _robust_z(x: np.ndarray, win: int = BASELINE_WIN) -> np.ndarray:
    base = _rolling_median(x, win)
    mad = _rolling_median(np.abs(x - base), win) * 1.4826
    return np.clip((x - base) / np.maximum(mad, 1.5), 0.0, None)


def audio_score(levels_db: np.ndarray) -> np.ndarray:
    z = _robust_z(levels_db)
    z[levels_db < SILENCE_DB] = 0.0  # noise-floor wobble is not excitement
    return _smooth(z, 4)  # ~2 s: sustained reactions beat single clicks


def load_chat_times(path: str | Path) -> np.ndarray:
    """Message timestamps (seconds) from a TwitchDownloader JSON export
    (``{"comments": [{"content_offset_seconds": ..}]}``) or a plain JSON list of numbers."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("comments", [])
    times = [c["content_offset_seconds"] if isinstance(c, dict) else c for c in data]
    return np.asarray(sorted(float(t) for t in times))


def chat_score(times: np.ndarray, n_hops: int, offset: float = 0.0) -> np.ndarray:
    counts, _ = np.histogram(times - offset, bins=n_hops, range=(0, n_hops * HOP))
    return _smooth(_robust_z(counts.astype(np.float32)), 20)  # ~10 s


def combined_score(levels_db: np.ndarray, chat_times: np.ndarray | None = None, offset: float = 0.0) -> np.ndarray:
    score = audio_score(levels_db)
    if chat_times is not None and len(chat_times):
        score = score + 0.8 * chat_score(chat_times, len(levels_db), offset)
    return score


# --------------------------------------------------------------------------- selection


def pick_clips(
    score: np.ndarray,
    levels_db: np.ndarray,
    count: int = 8,
    min_len: float = 20.0,
    max_len: float = 45.0,
    min_score: float = 3.0,
    min_hype: int = 15,
) -> list[Candidate]:
    """Greedy, non-overlapping window selection around the highest score peaks.

    ``min_score`` is in robust-z units (1 ~ 1.5 dB above the local baseline): real screams and
    laughter land far above 3, a blip in the noise floor doesn't. Clips under ``min_hype`` %
    of the best one are dropped - better fewer clips than filler.
    """
    total = len(score) * HOP
    work = score.copy()
    taken: list[tuple[float, float]] = []
    picks: list[Candidate] = []
    pre_pad, post_pad = 4.0, 5.0  # setup before the reaction / afterglow after it

    while len(picks) < count:
        i = int(np.argmax(work))
        if work[i] < min_score:
            break
        peak_score = float(score[i])
        thr = peak_score * 0.35
        pre_max, post_max = max_len * 0.65, max_len * 0.35

        lo = i
        while lo > 0 and (i - lo) * HOP < pre_max and score[lo - 1] >= thr:
            lo -= 1
        hi = i
        while hi < len(score) - 1 and (hi - i) * HOP < post_max and score[hi + 1] >= thr:
            hi += 1
        start, end = lo * HOP - pre_pad, (hi + 1) * HOP + post_pad

        # length bounds, keeping the peak ~2/3 into the clip
        if end - start < min_len:
            missing = min_len - (end - start)
            start -= missing * 0.65
            end += missing * 0.35
        if end - start > max_len:
            start = max(start, i * HOP - max_len * 0.65)
            end = start + max_len
        # don't cut mid-word: shift the whole window so it starts on the quietest hop nearby
        a, b = max(int(start / HOP) - 4, 0), min(int(start / HOP) + 3, len(levels_db) - 1)
        if b > a:
            shift = (a + int(np.argmin(levels_db[a : b + 1]))) * HOP - start
            start, end = start + shift, end + shift
        # stay inside the media by shifting (not shrinking) the window
        if start < 0:
            start, end = 0.0, end - start
        if end > total:
            start, end = max(start - (end - total), 0.0), total

        for ts, te in taken:  # never overlap earlier picks
            if start < te and end > ts:
                if ts <= i * HOP:
                    start = max(start, te)
                else:
                    end = min(end, ts)

        lo_i, hi_i = max(int(start / HOP) - 4, 0), min(int(end / HOP) + 4, len(work))
        work[lo_i:hi_i] = -np.inf  # whatever happens, don't re-pick this region
        if end - start < min_len or not (start <= i * HOP <= end):
            continue
        taken.append((start, end))
        picks.append(Candidate(start=start, end=end, peak=i * HOP, raw_score=peak_score))

    if picks:
        top = max(p.raw_score for p in picks)
        for p in picks:
            p.hype = int(round(100 * p.raw_score / top))
        picks = [p for p in picks if p.hype >= min_hype]
    return picks
