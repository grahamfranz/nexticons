"""Run with: python3 -m unittest

Every image here is generated, so no NeXT artwork is needed.
"""
import io
import os
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest

from PIL import Image

import nexticons as nx

W = H = 48


def lzw(data):
    """Minimal valid TIFF LZW: clear often enough that codes stay 9 bits wide."""
    codes = []
    for i, byte in enumerate(data):
        if i % 200 == 0:
            codes.append(256)
        codes.append(byte)
    bits = "".join(f"{c:09b}" for c in codes + [257])
    bits += "0" * (-len(bits) % 8)
    return int(bits, 2).to_bytes(len(bits) // 8, "big")


def packbits(data):
    return b"".join(bytes([len(c) - 1]) + c
                    for c in (data[i:i + 128] for i in range(0, len(data), 128)))


def pack(values, bps):
    """Pack one row of samples."""
    bits = "".join(f"{v:0{bps}b}" for v in values)
    bits += "0" * (-len(bits) % 8)
    return int(bits, 2).to_bytes(len(bits) // 8, "big")


def tiff(pixel, spp, bps, photometric, compression=1, planar=False, predictor=1,
         palette=None, e=">"):
    """Build a TIFF; pixel(x, y) returns raw sample values."""
    rows = [[pixel(x, y) for x in range(W)] for y in range(H)]
    if planar:
        strips = [b"".join(pack([p[i] for p in row], bps) for row in rows) for i in range(spp)]
    else:
        flat = [[v for p in row for v in p] for row in rows]
        if predictor == 2:
            flat = [[(v - (r[i - spp] if i >= spp else 0)) & 255 for i, v in enumerate(r)]
                    for r in flat]
        strips = [b"".join(pack(r, bps) for r in flat)]
    strips = [{1: bytes, 5: lzw, 32773: packbits}[compression](s) for s in strips]
    body, offsets = b"", []
    for s in strips:
        offsets.append(8 + len(body))
        body += s + b"\0" * (len(s) % 2)
    tags = {256: (4, [W]), 257: (4, [H]), 258: (3, [bps] * spp), 259: (3, [compression]),
            262: (3, [photometric]), 273: (4, offsets), 277: (3, [spp]), 278: (4, [H]),
            279: (4, [len(s) for s in strips]), 284: (3, [2 if planar else 1]),
            317: (3, [predictor])}
    if palette:
        tags[320] = (3, palette)
    entries = b""
    for number, (kind, values) in sorted(tags.items()):
        raw = struct.pack(f"{e}{len(values)}{'H' if kind == 3 else 'I'}", *values)
        if len(raw) > 4:
            at, body = 8 + len(body), body + raw
            raw = struct.pack(e + "I", at)
        entries += struct.pack(e + "HHI", number, kind, len(values)) + raw.ljust(4, b"\0")
    magic = b"MM\0*" if e == ">" else b"II*\0"
    return (magic + struct.pack(e + "I", 8 + len(body)) + body
            + struct.pack(e + "H", len(tags)) + entries + bytes(4))


def macho(sections, e=">"):
    """Build a Mach-O image with an __ICON segment holding {name: bytes}."""
    size = 56 + 68 * len(sections)
    at = 28 + size
    head = struct.pack(e + "7I", 0xFEEDFACE, 6, 1, 2, 1, size, 0)
    head += struct.pack(e + "2I16s8I", 1, size, b"__ICON", 0, 0, at, 0, 0, 0, len(sections), 0)
    body = b""
    for name, data in sections.items():
        head += struct.pack(e + "16s16s9I", name.encode(), b"__ICON", 0, len(data),
                            at + len(body), 0, 0, 0, 0, 0, 0)
        body += data
    return head + body


def fat(*images):
    head, at = struct.pack(">2I", 0xCAFEBABE, len(images)), 8 + 20 * len(images)
    body = b""
    for image in images:
        head += struct.pack(">5I", 6, 1, at + len(body), len(image), 0)
        body += image
    return head + body


def decode(data):
    return nx.decode(data, nx.tiff_directories(data)[0])


def rgb4(x, y):
    return x % 16, y % 16, (x + y) % 16


def app_icon(shift=0):
    return tiff(lambda x, y: rgb4(x + shift, y), 3, 4, 2)


class Decode(unittest.TestCase):
    def check(self, data, expected):
        image = decode(data)
        for y in range(H):
            for x in range(W):
                self.assertEqual(image.getpixel((x, y)), expected(x, y), (x, y))

    def test_rgb_in_each_compression_and_byte_order(self):
        def expected(x, y):
            return (*(v * 17 for v in rgb4(x, y)), 255)
        for compression in (1, 5, 32773):
            for e in "<>":
                with self.subTest(compression=compression, e=e):
                    self.check(tiff(rgb4, 3, 4, 2, compression, e=e), expected)

    def test_gray_alpha_both_photometric_values(self):
        # Gray never exceeds alpha because it is premultiplied.
        def pixel(x, y):
            return min(x % 4, y % 4), y % 4

        def expected(x, y):
            g, a = pixel(x, y)
            return (*[round(g * 255 / a) if a else 0] * 3, a * 85)
        for photometric in (1, 5):
            for compression in (1, 5, 32773):
                with self.subTest(photometric=photometric, compression=compression):
                    self.check(tiff(pixel, 2, 2, photometric, compression, planar=True), expected)

    def test_premultiplied_rgb(self):
        self.check(tiff(lambda x, y: (100, 50, 0, 200), 4, 8, 2),
                   lambda x, y: (128, 64, 0, 200))

    def test_predictor(self):
        def pixel(x, y):
            return x * 5, y * 5, 7
        self.check(tiff(pixel, 3, 8, 2, 5, predictor=2), lambda x, y: (*pixel(x, y), 255))

    def test_palette(self):
        palette = [0, 65535, 0, 0] + [0, 0, 65535, 0] + [0, 0, 0, 65535]
        colors = [(0, 0, 0, 255), (255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255)]
        self.check(tiff(lambda x, y: (x % 4,), 1, 2, 3, palette=palette),
                   lambda x, y: colors[x % 4])

    def test_lzw_with_growing_codes(self):
        # Pillow's libtiff encoder uses the full 9-12 bit range.
        source = Image.effect_noise((W, H), 90).convert("RGB")
        f = io.BytesIO()
        source.save(f, "TIFF", compression="tiff_lzw")
        self.assertEqual(decode(f.getvalue()).convert("RGB").tobytes(), source.tobytes())

    def test_unsupported_is_reported(self):
        data = tiff(rgb4, 3, 4, 2)
        tags = nx.tiff_directories(data)[0]
        with self.assertRaises(nx.Unsupported):
            nx.decode(data, {**tags, 259: (32865,)})


class Binaries(unittest.TestCase):
    def test_sections_from_fat_binary(self):
        icon = app_icon()
        found = [s for m in nx.macho_slices(fat(macho({"app": icon}), macho({"app": icon}, "<")))
                 for s in nx.macho_sections(m)]
        self.assertEqual(found, [("__ICON", "app", icon)] * 2)

    def test_java_class_is_not_a_binary(self):
        java = b"\xca\xfe\xba\xbe\x00\x03\x00\x2d" + bytes(100)
        self.assertEqual(list(nx.macho_slices(java)), [])


def disc(tree):
    """Build a small NeXT CD image from nested {name: dict or bytes}."""
    start, bsize, fsize, inodes, blocks = 80 * 2048, 8192, 2048, {}, []
    first = 64  # fragment where file data begins

    def store(data):
        """Append 8K blocks and return their fragment numbers."""
        at = [first + 4 * (len(blocks) + i) for i in range(-(-len(data) // bsize))]
        blocks.extend(data[i:i + bsize].ljust(bsize, b"\0") for i in range(0, len(data), bsize))
        return at

    def add(node, number, parent):
        data = node
        if isinstance(node, dict):
            data = b""
            children = {".": number, "..": parent}
            for name, child in node.items():
                children[name] = len(inodes) + 3
                inodes[children[name]] = None
                add(child, children[name], number)
            for name, child in children.items():
                raw = name.encode() + b"\0" * (4 - len(name) % 4)
                data += struct.pack(">IHH", child, 8 + len(raw), len(name)) + raw
        at = store(data)
        direct, rest = at[:12], at[12:]
        single = store(struct.pack(">2048I", *rest, *[0] * (2048 - len(rest)))) if rest else [0]
        mode = 0o040755 if isinstance(node, dict) else 0o100644
        inodes[number] = (struct.pack(">HHIQ24x", mode, 1, 0, len(data))
                          + struct.pack(">15I", *direct, *[0] * (12 - len(direct)), *single, 0, 0)
                          ).ljust(128, b"\0")

    add(tree, 2, 2)
    sb = bytearray(8192)
    for offset, value in {16: 16, 24: 0, 28: -1, 48: bsize, 52: fsize, 184: 512, 188: 4096,
                          1372: 0x11954}.items():
        struct.pack_into(">i", sb, offset, value)
    label = bytearray(start)
    label[:4] = b"dlV3"
    struct.pack_into(">I", label, 92, 2048)
    struct.pack_into(">H", label, 112, 80)
    table = b"".join(inodes.get(i, bytes(128)) for i in range(512))
    body = (bytes(8192) + sb).ljust(16 * fsize, b"\0") + table
    return bytes(label) + body.ljust(first * fsize, b"\0") + b"".join(blocks)


class Discs(unittest.TestCase):
    def test_files_including_large_ones(self):
        big = bytes(range(256)) * 600  # needs an indirect block
        image = disc({"NextApps": {"Mail.app": {"Mail": big}}, "readme": b"hi"})
        problems = []
        self.assertEqual(dict(nx.Disc(image).files(problems)),
                         {"NextApps/Mail.app/Mail": big, "readme": b"hi"})
        self.assertEqual(problems, [])

    def test_incomplete_image_is_reported(self):
        image, problems = disc({"a": b"x" * 9000, "b": b"y"}), []
        list(nx.Disc(image[:-20000]).files(problems))
        self.assertTrue(problems)

    def test_bundle_name(self):
        self.assertEqual(nx.bundle_name("NextApps/Mail.app/English.lproj/x.tiff"), "Mail")
        self.assertEqual(nx.bundle_name("usr/lib/icons/x.tiff"), "icons")


class CommandLine(unittest.TestCase):
    def test_nested_archive_to_png(self):
        def tar(files, mode):
            f = io.BytesIO()
            with tarfile.open(fileobj=f, mode=mode) as t:
                for name, data in files.items():
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    t.addfile(info, io.BytesIO(data))
            return f.getvalue()
        gray = tiff(lambda x, y: (x % 4,), 1, 2, 1)
        inner = tar({"Demo.app/Demo": macho({"app": app_icon(), "doc": gray}),
                     "Demo.app/copy.tiff": app_icon(), "../../evil.tiff": app_icon(3)}, "w")
        with tempfile.TemporaryDirectory() as tmp:
            src, out = os.path.join(tmp, "Demo.1.0.N.b.tar.gz"), os.path.join(tmp, "a", "out")
            with open(src, "wb") as f:
                f.write(tar({"Demo.tar": inner}, "w:gz"))
            script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nexticons.py")
            subprocess.run([sys.executable, script, src, "-o", out], check=True,
                           capture_output=True)
            pngs = sorted(os.path.relpath(os.path.join(d, f), tmp)
                          for d, _, fs in os.walk(tmp) for f in fs if f.endswith(".png"))
            self.assertEqual(pngs, ["a/out/apps/Demo.png", "a/out/gray/docs/Demo-doc.png",
                                    "a/out/other/Demo-evil.png"])
            again = subprocess.run([sys.executable, script, src, "-o", out], capture_output=True)
            self.assertNotEqual(again.returncode, 0, "must not write into a non-empty folder")


if __name__ == "__main__":
    unittest.main()
