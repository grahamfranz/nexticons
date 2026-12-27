# nexticons

Extract icons from NeXTSTEP and OPENSTEP software as PNGs, straight from the original
archives. Finds loose TIFFs and icons embedded in NeXT programs, including the old 2-bit
formats that other tools get wrong.

Needs Python 3.8+, [Pillow](https://python-pillow.org/), and `gzip` for old `.Z` files.

```
python3 nexticons.py Opener.3.4b.I.b.tar.gz -o icons
```

Inputs can be archives, NeXT CD images (`.iso`), programs, TIFFs or folders. Icons are
sorted into `apps/`, `docs/`
and `other/`, with grayscale ones under `gray/`. `index.tsv` lists where each came from.

- `--size 0` keeps every image size, not just 48×48
- `--flat` puts everything in one folder

## Get everything

`fetch.py` downloads the [ftp.nice.ch](https://ftp.nice.ch/pub/next/) NeXT archive
(2,452 files, 1.3 GB), which gives about 3,200 unique icons. It can be interrupted and
run again. Please keep your copy instead of downloading it repeatedly.

```
python3 fetch.py
python3 nexticons.py archive -o icons-all
```

## Notes

- NeXT's JPEG-in-TIFF compression (32865) isn't supported.
- Run the tests with `python3 -m unittest`.
- The MIT license covers these scripts only. The icons belong to their original authors,
  so none are included here.
