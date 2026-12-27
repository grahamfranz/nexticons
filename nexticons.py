#!/usr/bin/env python3
"""Extract icons from NeXTSTEP / OPENSTEP software as PNGs.

Reads .tar.gz, .tar.Z, .tar.bz2, .zip and similar archives, NeXT CD images, and
plain files and folders. Finds loose TIFFs and the icons embedded in NeXT Mach-O programs.
Archives are read in memory: nothing is unpacked to disk and nothing is run.
"""
import argparse
import bz2
import gzip
import io
import os
import re
import struct
import subprocess
import sys
import tarfile
import zipfile
import zlib
from collections import Counter, namedtuple
from multiprocessing import Pool

from PIL import Image

TIFF_MAGIC = (b"MM\0*", b"II*\0")
MACHO_MAGIC = (b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe")
MAX_SIZE = 200 * 2**20  # ignore anything that unpacks to more than this
NESTED = re.compile(r"\.(tar|tgz|tar\.(gz|Z|bz2)|gnutar\.gz|compressed|zip)$")
ARCHIVE_EXT = re.compile(r"(\.(tar|gz|Z|tgz|zip|gnutar|compressed|bz2))+$")

Icon = namedtuple("Icon", "is_app embedded gray program section size pixels member")


class Unsupported(ValueError):
    """The image uses a TIFF feature this decoder does not handle."""


# ---- Mach-O ---------------------------------------------------------------

def macho_slices(data):
    """Yield each CPU's Mach-O image from a fat or thin binary."""
    if data[:4] == b"\xca\xfe\xba\xbe":
        count = struct.unpack(">I", data[4:8])[0]
        if count > 16:  # Java .class files share this magic number
            return
        for i in range(count):
            _, _, offset, size, _ = struct.unpack(">5I", data[8 + 20 * i:28 + 20 * i])
            if data[offset:offset + 4] in MACHO_MAGIC:  # not a fat library or header
                yield data[offset:offset + size]
    elif data[:4] in MACHO_MAGIC:
        yield data


def macho_sections(image):
    """Yield (segment, section, bytes) for each section of a 32-bit Mach-O image."""
    e = ">" if image[:4] == b"\xfe\xed\xfa\xce" else "<"
    ncmds = struct.unpack(e + "I", image[16:20])[0]
    pos = 28
    for _ in range(ncmds):
        cmd, cmdsize = struct.unpack(e + "2I", image[pos:pos + 8])
        if cmd == 1:  # LC_SEGMENT
            nsects = struct.unpack(e + "I", image[pos + 48:pos + 52])[0]
            for i in range(nsects):
                q = pos + 56 + 68 * i
                sect, seg = (image[q + k:q + k + 16].split(b"\0")[0].decode("latin1")
                             for k in (0, 16))
                _, size, offset = struct.unpack(e + "3I", image[q + 32:q + 44])
                yield seg, sect, image[offset:offset + size]
        if cmdsize < 8:
            break
        pos += cmdsize


# ---- TIFF -----------------------------------------------------------------

def tiff_directories(data):
    """Return one {tag: values} dict per image in a TIFF."""
    e = {b"MM": ">", b"II": "<"}[data[:2]]
    offset = struct.unpack(e + "I", data[4:8])[0]
    dirs = []
    while offset and offset + 2 <= len(data) and len(dirs) < 20:
        count = struct.unpack(e + "H", data[offset:offset + 2])[0]
        tags = {}
        for i in range(count):
            q = offset + 2 + 12 * i
            tag, kind, n = struct.unpack(e + "HHI", data[q:q + 8])
            fmt = {1: "B", 3: "H", 4: "I"}.get(kind)
            if not fmt:
                continue
            size = struct.calcsize(fmt) * n
            at = q + 8 if size <= 4 else struct.unpack(e + "I", data[q + 8:q + 12])[0]
            if at + size <= len(data):
                tags[tag] = struct.unpack(f"{e}{n}{fmt}", data[at:at + size])
        dirs.append(tags)
        end = offset + 2 + 12 * count
        offset = struct.unpack(e + "I", data[end:end + 4])[0]
    return dirs


def unlzw(data):
    """Decompress TIFF LZW (MSB first, early code-width change)."""
    out = bytearray()
    table, width, prev = None, 9, None
    acc = bits = 0
    for byte in data:
        acc = (acc << 8 | byte) & 0xFFFFFFFF
        bits += 8
        if bits < width:
            continue
        bits -= width
        code = acc >> bits & ((1 << width) - 1)
        if code == 257:
            break
        if code == 256 or table is None:
            table = [bytes([i]) for i in range(256)] + [b"", b""]
            width, prev = 9, None
            if code == 256:
                continue
        if prev is None:
            entry = table[code]
        else:
            entry = table[code] if code < len(table) else prev + prev[:1]
            table.append(prev + entry[:1])
        out += entry
        prev = entry
        n = len(table)
        width = 9 if n < 511 else 10 if n < 1023 else 11 if n < 2047 else 12
    return bytes(out)


def unpackbits(data):
    """Decompress PackBits run-length encoding."""
    out, i = bytearray(), 0
    while i + 1 < len(data):
        n = data[i]
        if n < 128:
            out += data[i + 1:i + 2 + n]
            i += n + 2
        else:
            if n > 128:
                out += data[i + 1:i + 2] * (257 - n)
            i += 1 if n == 128 else 2
    return bytes(out)


def is_gray(tags):
    return tags[262][0] in (1, 5)


def decode(data, tags):
    """Decode one TIFF image to an RGBA PIL image.

    Handles NeXT's gray, RGB and palette layouts with optional alpha. Photometric 5
    is CMYK in modern TIFF, but NeXTSTEP 1.x/2.x used it for gray + alpha.
    """
    def tag(number, default):
        return tags.get(number, (default,))[0]

    width, height = tags[256][0], tags[257][0]
    spp, bps = tag(277, 1), tag(258, 1)
    compression, photometric, predictor = tag(259, 1), tags[262][0], tag(317, 1)
    if (compression not in (1, 5, 32773) or photometric not in (1, 2, 3, 5)
            or bps not in (1, 2, 4, 8) or (photometric == 5 and spp != 2)
            or (photometric == 3 and (spp != 1 or len(tags.get(320, ())) != 3 << bps))
            or predictor not in (1, 2) or (predictor == 2 and bps != 8)):
        raise Unsupported(f"compression={compression} photometric={photometric} "
                          f"bits={bps} samples={spp} predictor={predictor}")

    planar = tag(284, 1) == 2 and spp > 1
    rows = min(tag(278, height), height)
    stride = (width * (1 if planar else spp) * bps + 7) // 8
    strips = (height + rows - 1) // rows
    planes = []
    for p in range(spp if planar else 1):
        plane = b""
        for s in range(strips):
            want = stride * min(rows, height - s * rows)
            i = p * strips + s
            start = tags[273][i]
            chunk = data[start:start + (tags[279][i] if 279 in tags else want)]
            if compression == 5:
                chunk = unlzw(chunk)
            elif compression == 32773:
                chunk = unpackbits(chunk)
            if len(chunk) < want:
                raise Unsupported("truncated image data")
            if predictor == 2:  # each sample is stored as the difference from its left neighbor
                chunk, step = bytearray(chunk[:want]), 1 if planar else spp
                for j in range(want):
                    if j % stride >= step:
                        chunk[j] = (chunk[j] + chunk[j - step]) & 255
            plane += chunk[:want]
        planes.append(plane)

    top = (1 << bps) - 1
    palette = tags.get(320) if photometric == 3 else None

    def sample(x, y, i):
        bit = (x if planar else x * spp + i) * bps
        value = planes[i if planar else 0][y * stride + bit // 8]
        return (value >> (8 - bps - bit % 8) & top) * 255 // top

    colors = 3 if photometric == 2 else 1
    out = bytearray()
    for y in range(height):
        for x in range(width):
            s = [sample(x, y, i) for i in range(spp)]
            if palette:
                i = s[0] * top // 255
                out += bytes((*(palette[i + (c << bps)] >> 8 for c in range(3)), 255))
                continue
            alpha = s[colors] if spp > colors else 255
            rgb = s[:3] if colors == 3 else s[:1] * 3
            # NeXT stores color premultiplied by alpha; PNG does not.
            rgb = [min(255, (v * 255 + alpha // 2) // alpha) for v in rgb] if alpha else [0] * 3
            out += bytes((*rgb, alpha))
    return Image.frombytes("RGBA", (width, height), bytes(out))


# ---- NeXT discs -----------------------------------------------------------

class Disc:
    """Read-only access to the big-endian BSD filesystem on a NeXT CD image."""

    def __init__(self, data):
        self.data = data
        sector = struct.unpack(">I", data[92:96])[0]
        front = struct.unpack(">H", data[112:114])[0]
        self.start = front * sector + struct.unpack(">I", data[172:176])[0] * sector
        sb = self.start + 8192
        if data[sb + 1372:sb + 1376] != b"\x00\x01\x19\x54":
            raise ValueError("no NeXT filesystem found")

        def field(offset):
            return struct.unpack(">i", data[sb + offset:sb + offset + 4])[0]
        self.iblkno, self.cgoffset, self.cgmask = field(16), field(24), field(28)
        self.bsize, self.fsize = field(48), field(52)
        self.ipg, self.fpg = field(184), field(188)

    def at(self, fragment, size):
        start = self.start + fragment * self.fsize
        return self.data[start:start + size]

    def inode(self, number):
        """Return (mode, size, block pointers)."""
        group, index = divmod(number, self.ipg)
        base = self.fpg * group + self.cgoffset * (group & ~self.cgmask) + self.iblkno
        start = self.start + base * self.fsize + index * 128
        raw = self.data[start:start + 128]
        return (struct.unpack(">H", raw[:2])[0], struct.unpack(">Q", raw[8:16])[0],
                struct.unpack(">15I", raw[40:100]))

    def blocks(self, pointers):
        yield from pointers[:12]
        for level, pointer in enumerate(pointers[12:], 1):
            yield from self.indirect(pointer, level)

    def indirect(self, pointer, level):
        count = self.bsize // 4
        table = struct.unpack(f">{count}I", self.at(pointer, self.bsize)) if pointer \
            else (0,) * count
        for entry in table:
            if level == 1:
                yield entry
            else:
                yield from self.indirect(entry, level - 1)

    def read(self, size, pointers):
        out = bytearray()
        for block in self.blocks(pointers):
            if len(out) >= size:
                break
            want = min(self.bsize, size - len(out))
            chunk = self.at(block, want) if block else bytes(want)
            if len(chunk) < want:
                raise ValueError("disc image is incomplete")
            out += chunk
        return bytes(out)

    def files(self, problems):
        """Yield (path, bytes) for every regular file; add unreadable ones to problems."""
        todo, seen = [(2, "")], {2}  # inode 2 is the root folder
        while todo:
            number, path = todo.pop()
            try:
                mode, size, pointers = self.inode(number)
                kind = mode & 0o170000
                if kind not in (0o040000, 0o100000) or size > MAX_SIZE:
                    continue
                data = self.read(size, pointers)
                if kind == 0o100000:
                    yield path, data
                    continue
                pos, entries = 0, []
                while pos + 8 <= len(data):
                    child, length, n = struct.unpack(">IHH", data[pos:pos + 8])
                    name = data[pos + 8:pos + 8 + n].decode("latin1")
                    if child and child not in seen and name not in (".", ".."):
                        seen.add(child)
                        entries.append((child, f"{path}/{name}" if path else name))
                    if length < 8:
                        break
                    pos += length
                todo += sorted(entries, key=lambda e: e[1], reverse=True)
            except (struct.error, ValueError) as e:
                problems.append((path or "(disc)", repr(e)))


def bundle_name(path):
    """'NextApps/Mail.app/English.lproj/x.tiff' -> 'Mail'; otherwise the parent folder."""
    folders = path.split("/")[:-1]
    for folder in reversed(folders):
        stem, ext = os.path.splitext(folder)
        if stem and ext and ext not in (".lproj", ".nib"):
            return stem
    return folders[-1] if folders else "disc"


# ---- Archives -------------------------------------------------------------

def decompress(data):
    if data[:2] == b"\x1f\x8b":
        out = bytearray()
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
                while len(out) < MAX_SIZE and (chunk := f.read(1 << 20)):
                    out += chunk
        except (EOFError, OSError, zlib.error):
            pass  # damaged: use whatever came out
        return bytes(out)
    if data[:3] == b"BZh":
        return bz2.BZ2Decompressor().decompress(data, MAX_SIZE)
    if data[:2] == b"\x1f\x9d":  # Unix compress; Python has no decoder
        return subprocess.run(["gzip", "-dc"], input=data, capture_output=True).stdout
    return data


def members(data, name, depth=0):
    """Yield (path, bytes) for every file in an archive, including nested archives."""
    data = decompress(data)
    if data[:4] == b"PK\3\4":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in z.infolist():
                if not info.is_dir() and info.file_size < MAX_SIZE:
                    yield from _nested(info.filename, z.read(info), depth)
        return
    try:
        tar = tarfile.open(fileobj=io.BytesIO(data), mode="r:")
    except tarfile.TarError:
        yield name, data
        return
    try:
        for m in tar:
            if m.isreg() and m.size < MAX_SIZE:
                yield from _nested(m.name, tar.extractfile(m).read(), depth)
    except (tarfile.TarError, EOFError, OSError):
        pass  # damaged: use the members read so far


def _nested(name, data, depth):
    if depth < 2 and NESTED.search(name):
        try:
            for inner, content in members(data, name, depth + 1):
                yield f"{name}/{inner}", content
        except Exception:
            pass
    else:
        yield name, data


# ---- Extraction -----------------------------------------------------------

def package_name(path):
    """'Opener.3.4b.I.b.tar.gz' -> 'Opener'"""
    base = ARCHIVE_EXT.sub("", os.path.basename(path))
    return re.split(r"\.(?=\d|[NIHSbsdam]+(\.|$))", base)[0]


def scan(job):
    """Return (path, icons, problems) for one input file. Runs in a worker process."""
    path, label, size = job
    icons, problems, count = [], [], 0
    # For a loose file inside an unpacked folder, the top folder is the package.
    package = label.split(os.sep)[0] if os.sep in label and not ARCHIVE_EXT.search(label) \
        else package_name(path)
    try:
        with open(path, "rb") as f:
            data = f.read()
        disc = data[:4] == b"dlV3"
        unread = []
        if disc:
            files = (m for name, content in Disc(data).files(unread)
                     for m in _nested(name, content, 0))
        else:
            files = members(data, os.path.basename(path))
        for name, content in files:
            count += 1
            found = []
            if content[:4] in TIFF_MAGIC:
                found = [("", os.path.splitext(os.path.basename(name))[0], content)]
            else:
                try:
                    for image in macho_slices(content):
                        found += [s for s in macho_sections(image) if s[2][:4] in TIFF_MAGIC]
                except (struct.error, IndexError) as e:
                    problems.append((label, name, repr(e)))
            for segment, section, tiff in found:
                try:
                    dirs = tiff_directories(tiff)
                except (struct.error, KeyError) as e:
                    problems.append((label, name, f"{section} {e!r}"))
                    continue
                for tags in dirs:
                    dims = (tags.get(256, (0,))[0], tags.get(257, (0,))[0])
                    if (size and dims != (size, size)) or not 0 < dims[0] * dims[1] <= 2**22:
                        continue
                    try:
                        pixels = decode(tiff, tags).tobytes()
                    except (Unsupported, LookupError) as e:
                        problems.append((label, name, f"{section} {e!r}"))
                        continue
                    embedded = segment == "__ICON"
                    icons.append(Icon(embedded and section == "app", embedded, is_gray(tags),
                                      os.path.basename(name) if segment
                                      else bundle_name(name) if disc else package,
                                      section, dims, pixels, name))
        problems += [(label, *u) for u in unread]
    except Exception as e:  # one bad archive must not stop the batch
        problems.append((label, "(archive)", repr(e)))
    if not count and not problems:
        problems.append((label, "(archive)", "no files found"))
    return label, icons, problems


def input_files(paths):
    for path in paths:
        if os.path.isdir(path):
            for folder, dirs, files in os.walk(path):
                dirs.sort()
                for f in sorted(files):
                    full = os.path.join(folder, f)
                    if os.path.isfile(full) and not os.path.islink(full) \
                            and not f.endswith(".part"):
                        yield full, os.path.relpath(full, path)
        else:
            yield path, os.path.basename(path)


def is_blank(pixels):
    return pixels == pixels[:4] * (len(pixels) // 4)


def write(found, out, flat):
    """Save unique icons and index.tsv; return the number written per folder."""
    # App icons first, then document icons, so they win over loose copies.
    found.sort(key=lambda f: (not f[1].is_app, not f[1].embedded))
    seen, used, index, counts = set(), set(), [], Counter()
    for label, icon in found:
        key = icon.size, icon.pixels
        if key in seen or is_blank(icon.pixels):
            continue
        seen.add(key)
        base = icon.program if icon.is_app else f"{icon.program}-{icon.section}"
        base = re.sub(r"[^A-Za-z0-9._+-]+", "_", base).strip("._")[:80] or "icon"
        kind = "apps" if icon.is_app else "docs" if icon.embedded else "other"
        if flat:
            folder, base = "", base + ("-gray" if icon.gray else "")
        else:
            folder = f"gray/{kind}" if icon.gray else kind
        name, n = base, 2
        while (folder, name.lower()) in used:
            name, n = f"{base}-{n}", n + 1
        used.add((folder, name.lower()))
        rel = os.path.join(folder, name + ".png")
        os.makedirs(os.path.join(out, folder), exist_ok=True)
        Image.frombytes("RGBA", icon.size, icon.pixels).save(os.path.join(out, rel))
        index.append((rel, label, icon.member))
        counts[f"gray/{kind}" if icon.gray else kind] += 1
    write_tsv(os.path.join(out, "index.tsv"), ("icon", "archive", "file"), index)
    return counts


def write_tsv(path, header, rows):
    with open(path, "w", encoding="utf-8", errors="backslashreplace") as f:
        for row in (header, *rows):
            f.write("\t".join(re.sub(r"[\t\r\n]", " ", c) for c in row) + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+", help="archives, NeXT CD images, files or folders")
    ap.add_argument("-o", "--out", required=True, help="output folder (new or empty)")
    ap.add_argument("-s", "--size", type=int, default=48,
                    help="keep only SIZE x SIZE images; 0 keeps every size (default: 48)")
    ap.add_argument("--flat", action="store_true",
                    help="one folder, gray icons named *-gray (for Window Maker)")
    ap.add_argument("-j", "--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    args = ap.parse_args()
    for p in args.inputs:
        if not os.path.exists(p):
            ap.error(f"no such file or folder: {p}")
    if os.path.isdir(args.out) and os.listdir(args.out):
        ap.error(f"output folder is not empty: {args.out}")
    os.makedirs(args.out, exist_ok=True)

    jobs = [(path, label, args.size) for path, label in input_files(args.inputs)]
    found, problems = [], []
    with Pool(args.jobs) as pool:
        for label, icons, bad in pool.imap(scan, jobs, chunksize=4):
            found += [(label, icon) for icon in icons]
            problems += bad
    counts = write(found, args.out, args.flat)
    write_tsv(os.path.join(args.out, "problems.tsv"), ("archive", "file", "problem"), problems)
    print(f"{len(jobs)} files scanned, {len(found)} images found, "
          f"{sum(counts.values())} unique icons written to {args.out}")
    for kind, n in sorted(counts.items()):
        print(f"  {kind:11} {n}")
    if problems:
        print(f"  {len(problems)} problems, see problems.tsv")


if __name__ == "__main__":
    sys.exit(main())
