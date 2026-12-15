"""Build the fingerprint database from every audio file under a folder.

    python build.py "D:\\Music"
"""
import pathlib
import sys
import time

import fingerprint as fp

AUDIO = {".flac", ".mp3", ".m4a", ".wav", ".aiff", ".aif", ".ogg", ".opus", ".wma", ".ape", ".dsf"}


def main(folder):
    paths = sorted(str(p) for p in pathlib.Path(folder).rglob("*") if p.suffix.lower() in AUDIO and p.is_file())
    start = time.time()
    kept, h, v = fp.build(paths)
    fp.save(kept, h, v)
    print(f"{len(kept)}/{len(paths)} songs, {len(h):,} hashes, {time.time() - start:.0f} s")


if __name__ == "__main__":
    main(sys.argv[1])
