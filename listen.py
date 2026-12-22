"""Listen through microphones, follow what is playing by its fingerprint, and show its synced lyrics in page.html.

The page is served over HTTPS on port 8765 to this machine and to others on the home network, and opened in a tab of
the default browser. Each page picks the microphone it follows: one on this machine, or the one of the device it is
open on, which then sends its sound here. Each song it locks onto is added to hits.csv with how far into the song it
was, and so is each song it loses, with how far into the song reached the last window that still matched it: the
song was last heard within WINDOW seconds before that. It has no window: it lives in the notification area, whose
menu opens the page, copies the address for other devices, and stops it.

    python listen.py

Browsers only lend a page the microphone over HTTPS. The certificate in cert/ is made here and signed by nobody else,
so each device warns about it once.
"""
import base64
import collections
import ctypes
import csv
import datetime
import functools
import http.server
import ipaddress
import json
import os
import pathlib
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser

import mutagen
import numpy as np
import pystray
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from PIL import Image
from mutagen.flac import FLAC
from mutagen.mp3 import MP3

import fingerprint as fp

WINDOW = 4.0                 # seconds of audio in each match
STEP = 0.5                   # seconds between matches
TOL = 0.3                    # two matches agree when they put the song's 0:00 within this many seconds of each other
LOST = 6.0                   # seconds without an agreeing match before the song is let go (stopped, paused, skipped)
HOLD = 8                     # votes at the followed song's expected place that keep it, however faint it has become;
                             # at 4, room noise alone kept one song held after the music stopped
HISTORY = 15.0               # seconds of past matches kept to confirm a new one against
EARLY_VOTES = 30             # a match with this many votes that is also EARLY_RATIO times every rival is taken at once;
EARLY_RATIO = 2              # on 20 webcam-mic recordings with their songs taken out, 1.5 locked onto another song in 8 of them
QUIET = 10.0                 # seconds without sound from a device before its microphone leaves the list

STAMP = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
STAMPED = re.compile(r"^((?:\[\d{1,3}:\d{2}(?:[.:]\d{1,3})?\]\s*)+)(.*)$")

# The visualizer's levels, worked out as Sonora's analyzer works them on what it plays: per channel, 32 bands from
# 100 Hz to 6 kHz, each the loudest bin of a Hann window, eased up fast and down slow from one window to the next.
# Sonora's window is 2048 samples of a CD; decoded at half that rate, 1024 samples give the very same bins below
# 6 kHz, and the same levels, from half the samples.
SPECTRUM_RATE, SPECTRUM_WINDOW = 22050, 1024
BANDS, BAND_LOW, BAND_HIGH = 32, 100, 6000
GAIN, KNEE, ATTACK, DECAY = 8, 0.6, 0.9, 0.12
SPECTRUM_CHUNK = 1000        # windows transformed at a time, so an hour-long file does not take gigabytes at once

COVER_NAMES = ("cover", "folder", "front")
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}

HERE = pathlib.Path(__file__).parent
PAGE = HERE / "page.html"
ICON = HERE / "icon.svg"
TRAY_ICON = HERE / "icon.ico"
CERT, KEY = fp.DATA / "cert" / "cert.pem", fp.DATA / "cert" / "key.pem"
HITS = fp.DATA / "hits.csv"
LOG = fp.DATA / "log.txt"     # what the exe, having no console, would have printed since it was last started
CERT_YEARS = 10
HOST = "0.0.0.0"             # every interface; requests from outside private networks are refused
PORT = 8765                  # fixed, so a bookmarked or left-open tab finds listen.py again after a restart


def microphones():
    """Names of the microphones on this machine, as ffmpeg's DirectShow input knows them."""
    listing = subprocess.run([fp.FFMPEG, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
                             creationflags=subprocess.CREATE_NO_WINDOW,
                             capture_output=True, encoding="utf-8", errors="replace").stderr
    return re.findall(r'"([^"]+)" \(audio\)', listing)


class Source:
    """A microphone a page can follow: the last WINDOW seconds it heard with the time of its newest sample, and what
    is playing where it is. A microphone on this machine keeps time.monotonic(); a device's keeps its page's clock, so
    that page places lyrics without the network's delay."""

    def __init__(self, label):
        self.label = label
        self.latest = (np.zeros(0, np.float32), 0.0)
        self.matched = None      # time of the newest sample last matched, so a source gone silent is not matched again
        self.offset = 0.0        # its clock minus time.monotonic(), for pages on other devices
        self.heard = time.monotonic()
        self.error = None
        self.tracker = Tracker()
        self.playing = None      # (database index, song_info(), 0:00 in its clock)

    def hear(self, samples, end):
        self.latest = (np.concatenate([self.latest[0], samples])[-int(WINDOW * fp.SR):], end)
        self.heard = time.monotonic()
        self.offset = end - self.heard

    def follow(self, paths, db_h, db_v):
        buf, end = self.latest
        if len(buf) < WINDOW * fp.SR or end == self.matched:
            return
        self.matched = end
        tracker, before = self.tracker, self.tracker.song
        tracker.update(end, *fp.hits(db_h, db_v, *fp.query(buf)))
        if tracker.song != before:
            if tracker.song is None:  # letting go leaves start and confirmed as they were
                record(self.label, "跟丟", self.playing[1], tracker.confirmed - tracker.start)
            copies = [(i, song_info(paths[i])) for i in tracker.copies] if tracker.song is not None else []
            self.playing = (*next((c for c in copies if c[1]["lines"]), copies[0]), tracker.start) if copies else None
            if self.playing:
                record(self.label, "鎖定", self.playing[1], end - tracker.start)
        elif tracker.song is not None:
            self.playing = (*self.playing[:2], tracker.start)


def record(label, event, info, second):
    """Add a lock or a loss to HITS, so how soon songs are recognised in real use, and how often and where they are
    lost while still playing, can be looked at afterwards."""
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"{now}  {label}：{event} {info['artist']} – {info['title']}，在第 {second:.1f} 秒")
    try:
        with open(HITS, "a", newline="", encoding="utf-8-sig") as f:  # the BOM lets Excel read it as UTF-8
            writer = csv.writer(f)
            if f.tell() == 0:
                writer.writerow(["時間", "麥克風", "事件", "藝人", "歌名", "在歌曲第幾秒"])
            writer.writerow([now, label, event, info["artist"], info["title"], f"{second:.1f}"])
    except OSError as e:  # Excel holds a file it has open, which must not stop the listening
        print(f"沒寫進 {HITS.name}：{e}")


def capture(source, name):
    """Feed `source` from the microphone `name` on this machine until ffmpeg stops, and say why it stopped."""
    proc = subprocess.Popen([fp.FFMPEG, "-v", "error", "-f", "dshow", "-audio_buffer_size", "50", "-i", f"audio={name}",
                             "-ac", "1", "-ar", str(fp.SR), "-f", "s16le", "-"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    while chunk := proc.stdout.read(800):  # 50 ms
        source.hear(np.frombuffer(chunk, "<i2").astype(np.float32), time.monotonic())
    source.error = f"麥克風中斷：{proc.stderr.read().decode(errors='replace').strip()}"


def _start_of(cands, song, start):
    """The 0:00 clock time the candidates give `song`, if it agrees with `start`."""
    return next((b for s, b, _ in cands if s == song and abs(b - start) < TOL), None)


def _clear(cands):
    """Whether the best candidate is strong and far ahead of every rival: any song, or other place in its own song,
    that puts 0:00 elsewhere. Files that agree on 0:00 are the same recording kept twice, not rivals."""
    _, start, votes = cands[0]
    rival = max((v for _, b, v in cands[1:] if abs(b - start) >= TOL), default=0)
    return votes >= EARLY_VOTES and votes >= EARLY_RATIO * rival


class Tracker:
    """Decides what is playing from successive matches. A clear match is taken at once. Any other is taken only when
    a match is repeated by one from audio that does not overlap it: a lookalike almost never lands on the same song
    and 0:00 twice, while overlapping windows share most of their audio and would repeat a lookalike. A song once
    taken is kept while a few votes still put it where it should be by now, so a quiet stretch does not lose it. A
    match on any of its copies counts as one on it: faint, the copies take turns at the top, and would take turns
    being followed."""

    def __init__(self):
        self.song = None        # database index of the song being followed
        self.copies = []        # it and the files that matched at the same 0:00: the same recording kept more than once
        self.start = 0.0        # clock time at which the song was at 0:00
        self.confirmed = 0.0
        self.history = collections.deque()

    def update(self, end, songs, frames):
        """end: clock time of the newest sample of the window whose fingerprint.hits() are `songs` and `frames`."""
        cands = [(s, end - WINDOW - frame * fp.HOP / fp.SR, v) for s, frame, v in fp.match(songs, frames)]
        again = next((b for s, b, _ in cands if s in self.copies and abs(b - self.start) < TOL), None)
        expected = (end - WINDOW - self.start) * fp.SR / fp.HOP
        if again is not None:
            self.start, self.confirmed = again, end
        elif cands and (_clear(cands) or any(e <= end - WINDOW and _start_of(c, *cands[0][:2]) is not None
                                             for e, c in self.history)):
            self.song, self.start, _ = cands[0]
            self.confirmed = end
            self.copies = [s for s, b, _ in cands if abs(b - self.start) < TOL]
        elif self.song is not None and fp.support(songs, frames, self.song, expected) >= HOLD:
            self.confirmed = end  # only once nothing better has turned up, so a song held at a wrong place still gives way
        elif self.song is not None and end - self.confirmed > LOST:
            self.song, self.copies = None, []
        self.history.append((end, cands))
        while self.history[0][0] < end - HISTORY:
            self.history.popleft()


def song_info(path):
    """Title, artist, album, length in seconds, and the synced lyrics as sorted [seconds, text] pairs (none when
    the file has none). Only FLAC and MP3 tags are read; other files show their name."""
    stem = pathlib.Path(path).stem
    try:
        f = mutagen.File(path)
    except mutagen.MutagenError as e:
        return {"title": f"{stem}（讀不到：{e}）", "artist": "", "album": "", "duration": 0, "lines": []}
    tags = (f.tags if f else None) or {}
    if isinstance(f, FLAC):
        title, artist, album, text = ((tags.get(k) or [""])[0] for k in ("TITLE", "ARTIST", "ALBUM", "LYRICS"))
    elif isinstance(f, MP3):
        title, artist, album = (str(tags[k].text[0]) if k in tags else "" for k in ("TIT2", "TPE1", "TALB"))
        uslt = tags.getall("USLT") if tags else []
        text = uslt[0].text if uslt else ""
    else:
        title = artist = album = text = ""
    lines = sorted([int(mm) * 60 + int(ss) + (int(ff) / 10 ** len(ff) if ff else 0), m[2].strip()]
                   for line in text.splitlines() if (m := STAMPED.match(line.strip())) for mm, ss, ff in STAMP.findall(m[1]))
    return {"title": title or stem, "artist": artist, "album": album, "duration": f.info.length if f else 0, "lines": lines}


def cover(path):
    """(image bytes, MIME type) of the front cover embedded in the file, else of an image named like a cover beside
    it, or None."""
    f = mutagen.File(path)
    pictures = f.pictures if isinstance(f, FLAC) else f.tags.getall("APIC") if isinstance(f, MP3) and f.tags else []
    if pictures:
        picture = next((p for p in pictures if p.type == 3), pictures[0])
        return picture.data, picture.mime
    for image in sorted(pathlib.Path(path).parent.iterdir()):
        if image.stem.lower() in COVER_NAMES and image.suffix.lower() in IMAGE_TYPES:
            return image.read_bytes(), IMAGE_TYPES[image.suffix.lower()]
    return None


@functools.lru_cache(maxsize=8)  # pages on several devices, and a page reloaded, ask for the same song
def spectrum(path):
    """The levels page.html's visualizer draws for the song at `path`: a frame per SPECTRUM_WINDOW samples, each the
    left channel's BANDS then the right's, from 0 to 255, as base64."""
    x = fp.decode(path, SPECTRUM_RATE, 2).reshape(-1, 2).T / 32768
    frames = x.shape[1] // SPECTRUM_WINDOW
    hz = BAND_LOW * (BAND_HIGH / BAND_LOW) ** (np.arange(BANDS + 1) / BANDS)
    edges = (hz / (SPECTRUM_RATE / SPECTRUM_WINDOW)).astype(int).clip(1, SPECTRUM_WINDOW // 2 - 1)
    peaks = []
    for at in range(0, frames, SPECTRUM_CHUNK):
        n = min(SPECTRUM_CHUNK, frames - at)
        windows = x[:, at * SPECTRUM_WINDOW:(at + n) * SPECTRUM_WINDOW].reshape(2, n, SPECTRUM_WINDOW)
        magnitude = np.abs(np.fft.rfft(windows * np.hanning(SPECTRUM_WINDOW)))
        peaks.append(np.stack([magnitude[..., lo:max(hi, lo + 1)].max(-1) for lo, hi in zip(edges, edges[1:])], -1))
    level = np.sqrt(np.concatenate(peaks, 1) * GAIN / (SPECTRUM_WINDOW / 2)) if peaks else np.zeros((2, 0, BANDS))
    # Linear up to the knee and easing towards 1 past it, so two loud bands still stand at different heights.
    level = np.where(level <= KNEE, level, KNEE + (1 - KNEE) * np.tanh((level - KNEE) / (1 - KNEE)))
    shown, now = np.empty_like(level), np.zeros((2, BANDS))
    for k in range(frames):
        now += (level[:, k] - now) * np.where(level[:, k] > now, ATTACK, DECAY)
        shown[:, k] = now
    return base64.b64encode(np.rint(shown.transpose(1, 0, 2) * 255).astype(np.uint8).tobytes()).decode()


class App:
    def __init__(self):
        self.status = "載入資料庫…"
        self.folder = None       # the music folder the database was built from
        self.db = None           # (song paths, hashes, values), replaced whole when the library is updated
        self.updating = None     # while it is: {"folder", "phase", "done", "total"}
        self.library_error = None
        self.skipped = 0         # audio files the last update could not use
        self.busy = threading.Lock()  # held by the one update that may run at a time
        self.sources = {}        # "mic:<name>" for this machine's microphones, "device:<id>" for a device's own
        self.starting = threading.Lock()

    def source(self, key):
        """The source a page follows, starting a microphone of this machine the first time one is asked for."""
        with self.starting:
            if key not in self.sources and key.startswith("mic:") and key[4:] in microphones():
                self.sources[key] = Source(key[4:])
                threading.Thread(target=capture, args=(self.sources[key], key[4:]), daemon=True).start()
        return self.sources.get(key)

    def state(self, key):
        """What page.html shows for a source: the status, and the song with its 0:00 in the source's clock and how far
        it has played right now."""
        source = self.source(key)
        if source is None:
            return {"status": "等待這個麥克風的聲音…", "song": None}
        status, playing = source.error or self.status, source.playing
        if playing is None:
            return {"status": status, "song": None}
        index, info, start = playing
        return {"status": status, "song": {"id": index, **info}, "start": start,
                "position": time.monotonic() + source.offset - start}

    def listing(self):
        devices = [{"id": key, "label": s.label} for key, s in list(self.sources.items()) if key.startswith("device:")]
        mics = [{"id": f"mic:{n}", "label": n} for n in microphones()]
        # A page follows the first microphone here until it picks another; with none, it waits for its own.
        return {"default": mics[0]["id"] if mics else None, "mics": mics, "devices": devices}

    def hear(self, key, label, samples, end):
        """Sound a device sent from its own microphone, `end` being its newest sample's time in the device's clock."""
        self.sources.setdefault(key, Source(label)).hear(samples, end)

    def library(self, local):
        """What the settings show of the music library, and whether the page asking may change it."""
        return {"folder": self.folder, "songs": len(self.db[0]) if self.db else 0,
                "built": fp.HASHES.stat().st_mtime if self.db else None,
                "updating": self.updating, "error": self.library_error, "local": local,
                "skipped": self.skipped, "log": str(LOG) if fp.FROZEN else "終端機"}

    def update_library(self, folder):
        """Brings the database in line with the audio files under `folder` in the background, matching on the old one
        until the new one is saved. Another request while one runs is ignored."""
        if not self.busy.acquire(blocking=False):
            return
        self.library_error = None
        self.updating = {"folder": folder, "phase": "scan", "done": 0, "total": 0}
        threading.Thread(target=self._update, args=(folder,), daemon=True).start()

    def _update(self, folder):
        try:
            if not pathlib.Path(folder).is_dir():
                raise ValueError(f"找不到資料夾：{folder}")
            present = fp.scan(folder)
            if not present:  # a folder chosen by mistake would otherwise empty the database
                raise ValueError(f"這個資料夾裡沒有音樂檔：{folder}")
            paths, h, v = self.db or ([], np.zeros(0, np.uint32), np.zeros(0, np.uint32))
            paths, h, v = fp.update(present, paths, h, v, self._progress)
            self.updating = {**self.updating, "phase": "save"}
            fp.save(folder, paths, h, v)
            self.folder, self.db, self.status = folder, (paths, h, v), "聆聽中…"
            self.skipped = len(present) - len(paths)
        except Exception as e:  # the update's own boundary: what stopped it shows in the settings, and in the log
            self.library_error = str(e)
            raise
        finally:
            self.updating = None
            self.busy.release()

    def _progress(self, done, total):
        self.updating = {**self.updating, "phase": "fingerprint", "done": done, "total": total}

    def run(self):
        try:
            if fp.HASHES.exists():
                folder, paths, h, v = fp.load()
                self.folder, self.db, self.status = folder, (paths, h, v), "聆聽中…"
            else:
                self.status = "還沒有音樂庫：到右下角的設定選擇音樂資料夾"
            due, last = time.monotonic(), self.db
            while True:
                now = time.monotonic()
                due = max(due + STEP, now)  # counted from the last start: matching itself takes a good part of STEP
                time.sleep(due - now)
                db = self.db
                if db is not last:  # songs are numbered anew with each database, so every source starts over
                    for source in list(self.sources.values()):
                        source.tracker, source.playing = Tracker(), None
                    last = db
                for key, source in list(self.sources.items()):
                    if key.startswith("device:") and time.monotonic() - source.heard > QUIET:
                        del self.sources[key]
                    elif db:
                        source.follow(*db)
        except Exception as e:
            self.status = f"出錯了：{e}"
            raise


class Server(http.server.ThreadingHTTPServer):
    allow_reuse_address = False  # on Windows it would let a second listen.py bind the same port, and the page answer from either
    tls = None

    def finish_request(self, request, client_address):
        """The TLS handshake waits on the client, so it runs here in the request's own thread: done when accepting, a
        browser's idle preconnection held up every request behind it until the queue filled and connections were refused."""
        request.settimeout(10)
        try:
            request = self.tls.wrap_socket(request, server_side=True)
        except OSError:  # a client that spoke plain HTTP, or left before the handshake: the failure is the client's to see
            return
        with request:
            super().finish_request(request, client_address)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        app, url, query = self._parse()
        if url is None:
            return
        if url.path == "/":
            self._send(PAGE.read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/icon.svg":
            self._send(ICON.read_bytes(), "image/svg+xml")
        elif url.path == "/state":
            self._json(app.state(query["source"]))
        elif url.path == "/sources":
            self._json(app.listing())
        elif url.path == "/library":
            self._json(app.library(self._local()))
        elif url.path.startswith("/cover/") and (path := self._path(app, int(url.path[7:]))) and (found := cover(path)):
            self._send(*found)
        elif url.path.startswith("/spectrum/") and (path := self._path(app, int(url.path[10:]))):
            self._json({"step": SPECTRUM_WINDOW / SPECTRUM_RATE, "bands": BANDS, "levels": spectrum(path)})
        else:
            self.send_error(404)

    def do_POST(self):
        app, url, query = self._parse()
        if url is None:
            return
        if url.path == "/hear" and query["source"].startswith("device:"):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            app.hear(query["source"], f"{query['label']}（{self.client_address[0]}）",
                     np.frombuffer(body, "<i2").astype(np.float32), float(query["end"]))
            self._send(b"", "text/plain")
        elif url.path == "/library" and self._local() and self.headers["Content-Type"] == "application/json":
            # Only this computer's own page changes the library: a page of another site cannot send JSON here without
            # the browser asking first, which listen.py never answers.
            app.update_library(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["folder"])
            self._send(b"", "text/plain")
        else:
            self.send_error(404)

    def _local(self):
        return ipaddress.ip_address(self.client_address[0]).is_loopback

    @staticmethod
    def _path(app, index):
        """The file of song `index`, or None once the database it was numbered in has been replaced."""
        paths = app.db[0] if app.db else []
        return paths[index] if index < len(paths) else None

    def _parse(self):
        """The app, the URL and its query; the URL is None for a client outside private networks, which is refused.
        Listening on every interface also reaches VPNs such as Radmin's, whose peers are strangers."""
        if not ipaddress.ip_address(self.client_address[0]).is_private:
            self.send_error(403)
            return self.server.app, None, {}
        url = urllib.parse.urlsplit(self.path)
        return self.server.app, url, dict(urllib.parse.parse_qsl(url.query))

    def _json(self, value):
        self._send(json.dumps(value, ensure_ascii=False).encode(), "application/json")

    def _send(self, body, kind):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # the page asks for /state twice a second
        pass


def certificate(lan):
    """Makes CERT and KEY for this machine, unless the ones there already name `lan`, its address on the home network:
    devices check the certificate against the address they opened. A new one has each device warn once more."""
    if CERT.exists():
        names = x509.load_pem_x509_certificate(CERT.read_bytes()).extensions.get_extension_for_class(x509.SubjectAlternativeName)
        if ipaddress.ip_address(lan) in names.value.get_values_for_type(x509.IPAddress):
            return
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "LyricListen")])
    now = datetime.datetime.now(datetime.timezone.utc)
    where = [x509.IPAddress(ipaddress.ip_address(lan)), x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.DNSName("localhost")]
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now)
            .not_valid_after(now + datetime.timedelta(days=365 * CERT_YEARS))
            .add_extension(x509.SubjectAlternativeName(where), critical=False).sign(key, hashes.SHA256()))
    CERT.parent.mkdir(parents=True, exist_ok=True)
    KEY.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                      serialization.NoEncryption()))
    CERT.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def main():
    app = App()
    try:
        server = Server((HOST, PORT), Handler)
    except OSError as e:
        # Without a console, a box is the only place this can be said.
        ctypes.windll.user32.MessageBoxW(None, f"{PORT} 埠已被占用，可能已經有一個 LyricListen 在執行：{e}", "LyricListen", 0x10)
        sys.exit(1)
    if fp.FROZEN:  # only once the port is won, so a second start does not wipe the log of the one running
        LOG.parent.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(LOG, "w", buffering=1, encoding="utf-8", errors="backslashreplace")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("192.0.2.1", 9))  # connecting UDP only picks the route out, so the address is the home network's; nothing is sent
        lan = probe.getsockname()[0]
    certificate(lan)
    server.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.tls.load_cert_chain(CERT, KEY)
    server.app = app
    threading.Thread(target=app.run, daemon=True).start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    page, shared = f"https://127.0.0.1:{PORT}/", f"https://{lan}:{PORT}/"
    print(f"歌詞在 {page}，同一個網路的其他裝置用 {shared}，從右下角的小圖示結束")
    webbrowser.open(page)
    pystray.Icon("LyricListen", Image.open(TRAY_ICON), "LyricListen", pystray.Menu(
        pystray.MenuItem("開啟歌詞頁", lambda: webbrowser.open(page), default=True),
        pystray.MenuItem(f"複製其他裝置用的網址：{shared}",
                         lambda: subprocess.run("clip", input=shared.encode(), creationflags=subprocess.CREATE_NO_WINDOW)),
        pystray.MenuItem("結束", lambda icon: icon.stop()),
    )).run()
    # Returning would wait for a library update to fingerprint every song it has queued, out of sight and holding the
    # port. ffmpeg follows once its output pipe breaks.
    os._exit(0)


if __name__ == "__main__":
    main()
