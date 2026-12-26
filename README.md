# nexticons

Extract icons from NeXTSTEP and OPENSTEP software as PNGs.

NeXT programs keep their icons as TIFFs inside the executable, or as loose files
in the app folder. Common icon tools can't read these programs, and image tools can get the old
2-bit TIFFs wrong. `nexticons.py` handles both, and works directly on archives:

```
python3 nexticons.py Opener.3.4b.I.b.tar.gz -o icons
```

It needs Python 3.8 or later and [Pillow](https://python-pillow.org/), plus the
`gzip` command for old `.Z` files. Archives are read in memory. Nothing is unpacked
to disk, and none of the old software is run.

## Usage

```
python3 nexticons.py INPUT... -o OUT [--size N] [--flat] [--jobs N]
```

Inputs can be archives, programs, TIFFs or whole folders of them. The output folder
must be new or empty.

| Output | Contents |
|---|---|
| `apps/` | application icons |
| `docs/` | document icons embedded in programs |
| `other/` | loose TIFFs and images from other parts of a program |
| `gray/` | the same three folders, for grayscale images |
| `index.tsv` | which archive and file each icon came from |
| `problems.tsv` | anything that couldn't be read |

Exact duplicates and blank images are skipped. Only 48×48 images, the standard NeXT
icon size, are kept by default. Use `--size 0` to keep every size.

## The whole ftp.nice.ch archive

[ftp.nice.ch](https://ftp.nice.ch/pub/next/) hosts the former NiCE NeXT User Group
software archive.

```
python3 fetch.py                          # 2,452 files, 1.3 GB, into archive/
python3 nexticons.py archive -o icons-all
```

`fetch.py` uses four connections and skips files you already have, so it can be
interrupted and run again. Please keep your copy instead of downloading it repeatedly.
In December 2026 this gave 3,228 unique icons, 913 of them application icons.

## Window Maker

Window Maker doesn't search icon folders recursively, so use `--flat`:

```
mkdir -p ~/GNUstep/Library/Icons
python3 nexticons.py archive -o ~/GNUstep/Library/Icons/openstep --flat
```

Add that folder to the icon search paths in WPrefs, save, and restart Window Maker.
Grayscale icons have names ending in `-gray`.

## Format notes

- **Programs** are 32-bit Mach-O, often "fat" with one copy per CPU. Icons are in the
  `__ICON` segment, with the application icon in the section named `app`.
- **Gray + alpha TIFFs** store two bits per sample, with gray and alpha in separate planes.
- **Photometric 5** means CMYK in modern TIFF. NeXTSTEP 1.x/2.x used it for gray + alpha.
- **Color is premultiplied by alpha**, so it has to be divided out for PNG.

NeXT's own JPEG-in-TIFF compression (32865) isn't supported. It accounts for all 22
unreadable images in the ftp.nice.ch archive.

## Tests

```
python3 -m unittest
```

The tests generate their own images. During development, the decoder was also compared
with ImageMagick on samples of real icons from the archive. ImageMagick misread or rejected most
two-plane gray + alpha images, so those were checked one plane at a time.

## Copyright

The license covers these scripts only. The icons belong to their original authors, and
being downloadable doesn't make them free to republish. That is why this repository
contains no icons. Check a package's own license before sharing its artwork.
