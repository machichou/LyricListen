"""Landmark audio fingerprints: spectral peaks are paired into hashes, and a recording is matched by voting on
the time difference between where a hash sits in the recording and where it sits in a song. The winning difference
is the playback position, which is what lets lyrics line up.

The parameters (8 kHz mono, 512-point FFT, 32-bit integers) are chosen so an ESP32 can compute the same hashes and
search the same database file from an SD card."""
import os
import pathlib
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

SR = 8000
N_FFT = 512
HOP = 256                    # 32 ms per frame
F_LO, F_HI = 6, 256          # about 94 Hz to 4 kHz: small speakers and cheap mics lose the deep bass, and bins must fit in 8 bits
PEAK_T, PEAK_F = 7, 7        # a peak is the loudest point within ±7 frames and ±7 bins: with FANOUT, dense enough that a
                             # webcam mic locks a median 2.9 s into the music instead of 5.3 (at three times the size)
FLOOR_DB = 60                # nothing this far below the loudest point counts, so digital silence yields no peaks
EPS = 1e-3                   # added to magnitudes before the log, so silence is a finite floor
FANOUT = 5                   # each peak pairs with the next 5 peaks in later frames
DT_MAX = 63                  # frame distance of a pair fits in 6 bits (about 2 s)
T_BITS = 18                  # a database value is song << 18 | frame: 2^18 frames is 2.3 hours, leaving 14 bits (16384 songs)
BUILD_WORKERS = 4            # ffmpeg decodes a file on one core and decoding is most of the build time, so files go side by side
QUERY_SHIFTS = 4             # a recording's frames fall anywhere between the database's, which moves peaks by a frame and breaks hashes
TOP = 5                      # candidates a match returns: the same recording is often kept in more than one file
SAME_PLACE = 9               # frames (~0.3 s): a song's votes this close together are one placement that rounding split

AUDIO = {".flac", ".mp3", ".m4a", ".wav", ".aiff", ".aif", ".ogg", ".opus", ".wma", ".ape", ".dsf"}
# Packed as LyricListen.exe, the program brings its own ffmpeg and keeps what it writes in a data folder beside the
# exe, so it lives on whichever drive it was unpacked to; run from source, it uses the system's ffmpeg and this folder.
FROZEN = getattr(sys, "frozen", False)
FFMPEG = str(pathlib.Path(sys._MEIPASS) / "ffmpeg.exe") if FROZEN else "ffmpeg"
DATA = pathlib.Path(sys.executable).parent / "data" if FROZEN else pathlib.Path(__file__).parent
DB_DIR = DATA / "db"
HASHES, SONGS, FOLDER = DB_DIR / "hashes.bin", DB_DIR / "songs.txt", DB_DIR / "folder.txt"


def decode(path, rate=SR, channels=1):
    """Any file ffmpeg can read, as samples at `rate`, the channels of each instant side by side."""
    out = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-ac", str(channels), "-ar", str(rate), "-f", "s16le", "-"],
                         creationflags=subprocess.CREATE_NO_WINDOW,
                         capture_output=True, check=True).stdout
    return np.frombuffer(out, "<i2").astype(np.float32)


def peaks(x):
    """Frame and bin of each spectral peak, in time order."""
    frames = sliding_window_view(x, N_FFT)[::HOP] * np.hanning(N_FFT).astype(np.float32)
    s = 20 * np.log10(np.abs(np.fft.rfft(frames))[:, F_LO:F_HI] + EPS)
    p = np.pad(s, ((PEAK_T, PEAK_T), (PEAK_F, PEAK_F)), constant_values=-np.inf)
    m = sliding_window_view(sliding_window_view(p, 2 * PEAK_F + 1, axis=1).max(-1), 2 * PEAK_T + 1, axis=0).max(-1)
    floor = max(s.max() - FLOOR_DB, 20 * np.log10(EPS))  # the second term keeps all-silent audio (a muted mic) from making every bin a peak
    t, f = np.nonzero((s == m) & (s > floor))
    return t, f + F_LO


def fingerprint(x):
    """Hashes (f1 << 14 | f2 << 6 | dt) and the frame of each one's first peak."""
    t, f = peaks(x)
    first_later = np.searchsorted(t, t + 1)
    hs, ts = [], []
    for k in range(FANOUT):
        j = first_later + k
        ok = j < len(t)
        dt = t[j[ok]] - t[ok]
        ok[ok] = dt <= DT_MAX
        j = j[ok]
        hs.append(f[ok] << 14 | f[j] << 6 | (t[j] - t[ok]))
        ts.append(t[ok])
    return np.concatenate(hs).astype(np.uint32), np.concatenate(ts)


def query(x):
    """Hashes of a recording taken at QUERY_SHIFTS sub-frame offsets, with times in (fractional) frames from its start."""
    hs, ts = [], []
    for k in range(QUERY_SHIFTS):
        shift = k * HOP // QUERY_SHIFTS
        h, t = fingerprint(x[shift:])
        hs.append(h)
        ts.append(t + shift / HOP)
    return np.concatenate(hs), np.concatenate(ts)


def _fingerprint_file(path):
    try:
        return fingerprint(decode(path))
    except subprocess.CalledProcessError as e:
        print(f"skipped {path}: {e.stderr.decode(errors='replace').strip()}", file=sys.stderr)
        return None


def scan(folder):
    """Every audio file under `folder`, in a fixed order."""
    return sorted(str(p) for p in pathlib.Path(folder).rglob("*") if p.suffix.lower() in AUDIO and p.is_file())


def build(paths, progress):
    """The paths that made it in, and database arrays sorted by hash; each value is song index << T_BITS | frame.
    A file that cannot be used is reported and left out, so one damaged file does not stop a whole library.
    progress(n, len(paths)) is told as each file is done."""
    kept, hs, vs = [], [np.zeros(0, np.uint32)], [np.zeros(0, np.uint32)]  # no file at all makes an empty database
    with ThreadPoolExecutor(BUILD_WORKERS) as pool:
        for n, (path, r) in enumerate(zip(paths, pool.map(_fingerprint_file, paths)), 1):
            progress(n, len(paths))
            if r is None:
                continue
            h, t = r
            if len(t) and t.max() >= 1 << T_BITS:
                print(f"skipped {path}: longer than the database format holds", file=sys.stderr)
                continue
            hs.append(h)
            vs.append(np.uint32(len(kept)) << T_BITS | t.astype(np.uint32))
            kept.append(path)
    h, v = np.concatenate(hs), np.concatenate(vs)
    order = np.argsort(h, kind="stable")
    return kept, h[order], v[order]


def update(present, paths, h, v, progress):
    """The database for the audio files `present` now, from the one built before (`paths`, `h`, `v`): a file still
    there keeps its hashes, a file gone loses them, and only a new file is fingerprinted. A file seen before is not
    looked at again, since retagging it (lyrics, names) leaves its sound alone. progress follows the new files."""
    if len(present) >= 1 << (32 - T_BITS):
        raise ValueError(f"{len(present)} 首超過資料庫格式能放的 {1 << (32 - T_BITS)} 首")
    there = set(present)
    stays = np.array([p in there for p in paths], dtype=bool)
    renumber = np.cumsum(stays) - 1  # a staying song's index among the ones that stay
    song = (v >> T_BITS).astype(np.int64)
    keep = stays[song]
    h, v = h[keep], renumber[song[keep]].astype(np.uint32) << T_BITS | v[keep] & ((1 << T_BITS) - 1)
    kept = [p for p, s in zip(paths, stays) if s]
    seen = set(paths)
    added, new_h, new_v = build([p for p in present if p not in seen], progress)
    new_v = new_v + np.uint32(len(kept) << T_BITS)
    at = np.searchsorted(h, new_h, "right")
    return kept + added, np.insert(h, at, new_h), np.insert(v, at, new_v)


def save(folder, paths, h, v):
    """Writes the database built from the audio files under `folder`. Each file is written beside the old one and only
    then put in its place, so a build stopped halfway leaves the previous database whole."""
    DB_DIR.mkdir(parents=True, exist_ok=True)
    staged = {path: path.with_name(path.name + ".new") for path in (HASHES, SONGS, FOLDER)}
    np.stack([h, v], axis=1).astype("<u4").tofile(staged[HASHES])
    staged[SONGS].write_text("\n".join(map(str, paths)), encoding="utf-8")
    staged[FOLDER].write_text(str(folder), encoding="utf-8")
    for path, new in staged.items():
        os.replace(new, path)


def load():
    """The folder the database was built from, its song paths, and the hash and value arrays."""
    a = np.fromfile(HASHES, "<u4").reshape(-1, 2)
    return (FOLDER.read_text(encoding="utf-8").strip(), SONGS.read_text(encoding="utf-8").splitlines(),
            np.ascontiguousarray(a[:, 0]), np.ascontiguousarray(a[:, 1]))


def hits(db_h, db_v, h, t):
    """For every database hash a recording's hashes hit: the song index, and the (fractional) frame of that song at
    which the recording would start."""
    lo = np.searchsorted(db_h, h, "left")
    n = np.searchsorted(db_h, h, "right") - lo
    q = np.repeat(np.arange(len(h)), n)
    v = db_v[np.repeat(lo - np.cumsum(n) + n, n) + np.arange(n.sum())]
    return (v >> T_BITS).astype(np.int64), (v & ((1 << T_BITS) - 1)) - t[q]


def support(song, diff, which, frame):
    """Votes among hits() for song `which` starting at `frame`, give or take SAME_PLACE. Keeping hold of a song already
    found needs only a few: chance rarely lands on one given song at one given place, while finding a song among
    all of them has to outvote every lookalike."""
    return int(np.count_nonzero((song == which) & (np.abs(diff - frame) <= SAME_PLACE)))


def match(song, diff):
    """The TOP best placements among hits() as (song index, frame in that song where the recording starts, votes),
    most votes first. A song shows up again at another place it matches, such as a repeated chorus, so a match can
    be weighed against its rivals. The frame is fractional: the average over the placement's votes."""
    if not len(song):  # silence, or a muted microphone, gives no hashes and so no hits
        return []
    key = song << 20 | (np.rint(diff).astype(np.int64) + (1 << 19))
    s = np.sort(key)  # runs of a sorted copy, rather than np.unique's inverse, which costs a third more on a million hits
    starts = np.concatenate([[0], np.flatnonzero(np.diff(s)) + 1])
    keys, votes = s[starts], np.diff(np.append(starts, len(s)))
    songs, places = keys >> 20, (keys & 0xFFFFF) - (1 << 19)
    picked = []
    for b in np.argsort(-votes, kind="stable"):
        if not any(songs[b] == songs[p] and abs(places[b] - places[p]) <= SAME_PLACE for p in picked):
            picked.append(b)
            if len(picked) == TOP:
                break
    return [(int(songs[b]), float(diff[key == keys[b]].mean()), int(votes[b])) for b in picked]
