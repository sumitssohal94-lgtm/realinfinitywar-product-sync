"""Photo fingerprints: recognise the same product photo after it was resized, re-saved or re-padded.

A fingerprint is 256 bits describing the broad light-and-dark pattern of a photo. Two
copies of one photo differ in a few bits; photos of different things differ in about half.
"""
import io
import math
import re

import requests
from PIL import Image, ImageChops

BITS = 256
_N, _K = 32, 16     # shrink to 32x32 grey, keep the 16x16 broadest patterns
_COS = [[math.cos((2 * x + 1) * u * math.pi / (2 * _N)) for x in range(_N)] for u in range(_K)]
_HEADERS = {"User-Agent": "Mozilla/5.0 (realinfinitywar-product-sync)"}
_EXT = re.compile(r"\.(jpe?g|png|webp)$", re.I)


def _not_square(w, h):
    """Even 1% off square matters: the store's small copy of such a photo is its centre square."""
    return min(w, h) > 0 and abs(w - h) >= max(2, 0.01 * max(w, h))


def _pixels(img):
    """The image's pixels as a list (Pillow renamed the call; work with old and new versions)."""
    return list((getattr(img, "get_flattened_data", None) or img.getdata)())


def _focus(img):
    """The part of the photo where the product is, as a crop box, or None to keep it all.

    Everything that differs from the background colour (taken from a corner) counts as
    "product". The box spans the middle 80% of that mass in each direction, widened by
    30%. Using the bulk of the mass, not its outer edge, means a seller's watermark, a
    corner logo or more white space barely moves the box, so two copies of one photo
    are cut the same way."""
    grid = 128
    small = img.resize((grid, grid), Image.BOX)
    diff = ImageChops.difference(small, Image.new("RGB", small.size, small.getpixel((0, 0)))).convert("L")
    px = _pixels(diff.point(lambda p: 1 if p > 40 else 0))
    cols = [sum(px[y * grid + x] for y in range(grid)) for x in range(grid)]
    rows = [sum(px[y * grid:(y + 1) * grid]) for y in range(grid)]
    total = sum(cols)
    if total < grid * grid * 0.01:
        return None                                   # nothing stands out from the background

    def span(counts):
        marks, running, out = [total * 0.10, total * 0.90], 0.0, []
        for i, n in enumerate(counts):
            while marks and n and running + n >= marks[0]:
                out.append(i + (marks.pop(0) - running) / n)      # position inside this cell
            running += n
        return out[0], out[1]

    (x0, x1), (y0, y1) = span(cols), span(rows)
    pad_x, pad_y = (x1 - x0) * 0.3 + 1, (y1 - y0) * 0.3 + 1
    sx, sy = img.width / grid, img.height / grid
    box = (max(x0 - pad_x, 0) * sx, max(y0 - pad_y, 0) * sy, min(x1 + pad_x, grid) * sx, min(y1 + pad_y, grid) * sy)
    box = tuple(int(round(v)) for v in box)
    return box if box[2] - box[0] >= 8 and box[3] - box[1] >= 8 else None


def _hash(img, keep):
    """Fingerprint from the keep x keep broadest light-and-dark patterns of the image."""
    px = _pixels(img.convert("L").resize((_N, _N), Image.LANCZOS))
    rows = [px[r * _N:(r + 1) * _N] for r in range(_N)]
    half = [[sum(v * c for v, c in zip(row, cos)) for cos in _COS[:keep]] for row in rows]
    coef = [sum(half[y][u] * _COS[v][y] for y in range(_N)) for v in range(keep) for u in range(keep)]
    middle = sorted(coef[1:])[len(coef) // 2]
    value = 0
    for c in coef:
        value = (value << 1) | (c > middle)
    return f"{value:0{keep * keep // 4}x}"


def _print(img):
    """whole-photo fingerprint (256 bits) + product-only fingerprint (64 bits), as 80 hex characters."""
    box = _focus(img)
    return _hash(img, 16) + _hash(img.crop(box) if box else img, 8)


def fingerprints(img):
    """One or two fingerprints of a photo; two photos match when any pair matches.

    Each fingerprint has two parts. The first describes the whole photo in detail: it
    survives resizing, re-saving and a seller's small watermark. The second describes only
    the product, without the empty space around it: it tells apart two different small
    items that were both photographed on a white background, which the first part alone
    could confuse. A photo that isn't square also gets the fingerprint of its centre
    square, because a store thumbnail is sometimes exactly that."""
    img = img.convert("RGB")
    out = [_print(img)]
    w, h = img.size
    if _not_square(w, h):
        side = min(w, h)
        left, top = (w - side) // 2, (h - side) // 2
        square = _print(img.crop((left, top, left + side, top + side)))
        if square != out[0]:
            out.append(square)
    return out


def distance(a, b):
    """(whole-photo bits that differ out of 256, product-only bits that differ out of 64)."""
    return (int(a[:64], 16) ^ int(b[:64], 16)).bit_count(), (int(a[64:], 16) ^ int(b[64:], 16)).bit_count()


def open_image(data):
    img = Image.open(io.BytesIO(data))
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        white = Image.new("RGB", img.size, (255, 255, 255))
        white.paste(img, mask=img.split()[-1])
        return white
    return img.convert("RGB")


def download(url, timeout=20):
    """The photo at this address as an image, or None."""
    try:
        r = requests.get(url, timeout=timeout, headers=_HEADERS)
        if r.status_code != 200:
            return None
        return open_image(r.content)
    except Exception:
        return None


def thumbnail_url(url, size=300):
    """Address of the small copy WordPress keeps of an uploaded photo."""
    return _EXT.sub(lambda m: f"-{size}x{size}.{m.group(1)}", url) if _EXT.search(url) else None


def store_photo(url):
    """A store photo, taking the small copy when there is one (a tenth of the download)."""
    small = thumbnail_url(url)
    return (download(small) if small else None) or download(url)


class PhotoIndex:
    """A set of fingerprints, each pointing at the product it belongs to."""

    def __init__(self):
        self.entries = []            # (whole-photo part, product-only part, product reference)

    def __len__(self):
        return len(self.entries)

    def add(self, prints, ref):
        self.entries += [(int(p[:64], 16), int(p[64:], 16), ref) for p in prints if len(p) == 80]

    def near(self, prints, limits=(BITS, 64), top=3, skip=None):
        """The nearest photos within the limits, closest first, as
        [(whole bits apart, product bits apart, reference)], each photo once.
        limits: the most bits that may differ, (whole photo of 256, product only of 64).
        skip: a function that says which references to leave out."""
        found = {}
        for p in prints:
            whole, product = int(p[:64], 16), int(p[64:], 16)
            for other_whole, other_product, ref in self.entries:
                d = (whole ^ other_whole).bit_count()
                if d > limits[0]:
                    continue
                d2 = (product ^ other_product).bit_count()
                if d2 > limits[1] or (skip and skip(ref)):
                    continue
                if id(ref) not in found or (d, d2) < found[id(ref)][:2]:
                    found[id(ref)] = (d, d2, ref)
        return sorted(found.values(), key=lambda hit: hit[:2])[:top]


# --- a closer look, for photos whose fingerprints are close -------------------------------

_GRID, _BLOCK = 96, 6          # 96x96 points, judged in 16x16 = 256 blocks


def tiny(img):
    """Small copies of a photo for comparing two photos point by point: the photo itself and,
    when it isn't square, its centre square (what a store thumbnail may be)."""
    img = img.convert("RGB")
    out = [_pixels(img.resize((_GRID, _GRID), Image.BOX))]
    w, h = img.size
    if _not_square(w, h):
        side = min(w, h)
        left, top = (w - side) // 2, (h - side) // 2
        out.append(_pixels(img.crop((left, top, left + side, top + side)).resize((_GRID, _GRID), Image.BOX)))
    return out


def difference(a, b):
    """How different two tiny copies are: (the worst of 256 blocks, the average), each 0-255.

    The same photo at another size or quality differs a little everywhere. The same mug with a
    different logo differs a lot in one place, which the worst block shows and an average hides."""
    blocks, total = [0.0] * (_GRID // _BLOCK) ** 2, 0.0
    per_row = _GRID // _BLOCK
    for i, (x, y) in enumerate(zip(a, b)):
        d = (abs(x[0] - y[0]) + abs(x[1] - y[1]) + abs(x[2] - y[2])) / 3
        row, col = divmod(i, _GRID)
        blocks[(row // _BLOCK) * per_row + col // _BLOCK] += d
        total += d
    return max(blocks) / (_BLOCK * _BLOCK), total / (_GRID * _GRID)


def closest_look(tinies_a, tinies_b):
    """The smallest difference between any copy of one photo and any copy of the other."""
    return min(difference(a, b) for a in tinies_a for b in tinies_b)
