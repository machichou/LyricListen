"""Build the fingerprint database from every audio file under a folder, from scratch. The settings in page.html
update an existing one instead, fingerprinting only what is new.

    python build.py "D:\\Music"
"""
import sys
import time

import numpy as np

import fingerprint as fp


def main(folder):
    start = time.time()
    present = fp.scan(folder)
    empty = np.zeros(0, np.uint32)
    paths, h, v = fp.update(present, [], empty, empty,
                            lambda n, total: n % 200 == 0 and print(f"{n}/{total}", file=sys.stderr, flush=True))
    fp.save(folder, paths, h, v)
    print(f"{len(paths)}/{len(present)} songs, {len(h):,} hashes, {time.time() - start:.0f} s")


if __name__ == "__main__":
    main(sys.argv[1])
