"""Find where a short clip sits inside a long recording by audio cross-correlation."""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

ALIGN_SR = 8_000


def decode(path: str | Path, sr: int = ALIGN_SR, start: float | None = None, duration: float | None = None) -> np.ndarray:
    """Mono float32 PCM of (a part of) a media file."""
    cmd = ["ffmpeg", "-v", "error", "-nostdin"]
    if start:
        cmd += ["-ss", f"{max(start, 0):.3f}"]
    cmd += ["-i", str(path)]
    if duration:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    res = subprocess.run(cmd, capture_output=True)
    if res.returncode:
        raise RuntimeError(f"ffmpeg decode failed for {path}: {res.stderr.decode(errors='replace')[-300:]}")
    return np.frombuffer(res.stdout, dtype="<f4").copy()


def locate(needle: np.ndarray, haystack: np.ndarray, sr: int = ALIGN_SR) -> tuple[float, float]:
    """Best offset (seconds) of ``needle`` inside ``haystack`` and its normalised correlation (0..1).

    The same broadcast audio re-encoded twice still correlates at ~0.6-0.95; unrelated audio stays < 0.2.
    """
    if len(needle) == 0 or len(haystack) < len(needle):
        return 0.0, 0.0
    a = needle - needle.mean()
    b = haystack - haystack.mean()
    n = 1 << int(np.ceil(np.log2(len(a) + len(b))))
    corr = np.fft.irfft(np.fft.rfft(b, n) * np.conj(np.fft.rfft(a, n)), n)[: len(b) - len(a) + 1]
    # normalise by the energy of each haystack window -> true NCC
    csum = np.concatenate([[0.0], np.cumsum(b.astype(np.float64) ** 2)])
    win_energy = csum[len(a):] - csum[: len(b) - len(a) + 1]
    ncc = corr / (np.sqrt(np.maximum(win_energy, 1e-12)) * np.sqrt(np.sum(a.astype(np.float64) ** 2)) + 1e-12)
    i = int(np.argmax(ncc))
    return i / sr, float(ncc[i])
