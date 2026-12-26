#!/usr/bin/env python3
"""Download the NeXT software archive at ftp.nice.ch (about 2,450 files, 1.3 GB).

Files go in archive/. Run it again after an interruption: finished files are skipped.
Please keep your copy, so the site only has to serve it once.
"""
import argparse
import html
import os
import re
import shutil
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = "https://ftp.nice.ch/pub/next/"
HERE = os.path.dirname(os.path.abspath(__file__))
LIST = os.path.join(HERE, "archives.txt")
ARCHIVE = re.compile(r"\.(tar\.gz|tgz|tar|tar\.Z|zip|tar\.bz2|gz|Z|compressed)$")
CONNECTIONS = 4


def request(url):
    return urllib.request.urlopen(
        urllib.request.Request(url, headers={"User-Agent": "nexticons-fetch/1.0"}), timeout=30)


def retry(action, url):
    for attempt in range(4):
        try:
            return action(url)
        except OSError as e:
            error = e
            time.sleep(2 * (attempt + 1))
    print("FAILED", url, error, flush=True)
    return None


def read_page(url):
    with request(url) as r:
        return r.read().decode("utf-8", "replace")


def list_archives():
    """Walk the category folders, skipping the site's unpacked copies (named _*)."""
    done, todo, files = set(), {ROOT}, set()
    with ThreadPoolExecutor(CONNECTIONS) as pool:
        while todo:
            pages = pool.map(lambda u: retry(read_page, u), sorted(todo))
            links = set()
            for base, page in zip(sorted(todo), pages):
                for href in re.findall(r'href="([^"]+)"', page or ""):
                    url = urllib.parse.urljoin(base, html.unescape(href))
                    if url.startswith(ROOT) and "/_" not in url and "/00INFO" not in url:
                        links.add(url)
            done |= todo
            files |= {u for u in links if ARCHIVE.search(u)}
            todo = {u for u in links if u.endswith("/")} - done
    return sorted(files)


def download(url):
    """Save one file; return bytes downloaded (0 if already there)."""
    root = os.path.join(HERE, "archive")
    path = os.path.normpath(os.path.join(root, urllib.parse.unquote(url[len(ROOT):])))
    if not path.startswith(root + os.sep):
        raise ValueError(f"unsafe path: {url}")
    if os.path.exists(path):
        return 0
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with request(url) as r, open(path + ".part", "wb") as f:
        shutil.copyfileobj(r, f)
        size = f.tell()
        if size != int(r.headers.get("content-length") or size):
            raise OSError("incomplete download")
    os.replace(path + ".part", path)
    return size


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--update-list", action="store_true",
                    help="rebuild archives.txt from the site and exit")
    if ap.parse_args().update_list:
        urls = list_archives()
        with open(LIST, "w") as f:
            f.write("\n".join(urls) + "\n")
        print(len(urls), "archives listed")
        return
    with open(LIST) as f:
        urls = f.read().split()
    total = failed = 0
    with ThreadPoolExecutor(CONNECTIONS) as pool:
        for i, size in enumerate(pool.map(lambda u: retry(download, u), urls), 1):
            total += size or 0
            failed += size is None
            if i % 100 == 0 or i == len(urls):
                print(f"{i}/{len(urls)} files, {total / 1e6:.0f} MB downloaded, "
                      f"{failed} failed", flush=True)


if __name__ == "__main__":
    main()
