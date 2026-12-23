"""Find the pictures on a page of text that black and white would spoil.

Leptonica finds the areas dense with ink (its halftone mask): pictures, but
also solid bars, codes and shaded boxes. In a picture much of the area is of
tones between the ink's and the paper's, and they vary; a bar or a code is
ink and paper, and a shaded box is one shade.
"""

import numpy as np
from scipy import ndimage
from skimage.filters import threshold_otsu

from . import leptonica, shading, sheet

# Leptonica's mask is made for 150 to 200 dpi: half the scan's 300.
REDUCED = 2
# A picture is at least this large: a square inch. Other areas the mask finds
# measured half of it at most (2026-12-23).
LEAST_MM2 = sheet.MM_PER_INCH**2
# Averaging over this distance turns a printer's dots, 85 or more to the inch,
# into tones.
TONE_MM = 0.2
# Tones between the ink's and the paper's: the middle half.
MIDDLE = (0.25, 0.75)
# A picture has at least this share of them. Measured (iX500, 2026-12-23):
# pictures 0.26 and up; other areas 0.16 at most. Dark and flat
# pictures have less, and are missed.
MIDDLE_SHARE = 0.2


def has_picture(page: shading.Shading) -> bool:
    """Whether a page has a picture that black and white would spoil; raises
    sane.ScanError when Leptonica cannot measure it."""
    return any(share >= MIDDLE_SHARE for share in middle_shares(page))


def middle_shares(page: shading.Shading) -> list[float]:
    """For each large area dense with ink on a page, the share of it in middle
    tones that vary."""
    gray, dpi = page.gray, page.dpi
    if gray.min() == gray.max():
        return []
    ink = gray <= threshold_otsu(gray)
    # any ink in a block of REDUCED pixels is ink, as Leptonica reduces it
    rows, columns = (n // REDUCED * REDUCED for n in gray.shape)
    blocks = ink[:rows, :columns].reshape(rows // REDUCED, REDUCED, -1, REDUCED)
    areas, _ = ndimage.label(leptonica.halftone_mask(blocks.any(axis=(1, 3))))
    least = LEAST_MM2 / (REDUCED * sheet.MM_PER_INCH / dpi) ** 2
    large = np.flatnonzero(np.bincount(areas.ravel())[1:] >= least) + 1
    if not large.size:
        return []
    dark, light = np.median(gray[ink]), np.median(gray[~ink])
    sigma = TONE_MM / sheet.MM_PER_INCH * dpi
    toned = ndimage.gaussian_filter(gray.astype(np.float32), sigma)
    tone = ((toned - dark) / (light - dark))[::REDUCED, ::REDUCED]
    tone = tone[: areas.shape[0], : areas.shape[1]]
    even = page.even
    # the pixel of even at each of areas'
    at = [
        np.minimum(np.arange(n) * REDUCED // page.shrink, m - 1)
        for n, m in zip(areas.shape, even.shape)
    ]
    middle = (tone > MIDDLE[0]) & (tone < MIDDLE[1]) & ~even[np.ix_(*at)]
    return ndimage.mean(middle, areas, large).tolist()
