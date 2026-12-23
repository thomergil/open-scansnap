"""Leptonica, the image library Tesseract is built on (BSD 2-clause; the app
carries it with Tesseract), through ctypes: pixFindSkew, its measure of how
far a page's text lines are turned, and pixGenerateHalftoneMask, its mask of
the areas dense with ink. pixFindSkew finds the turn at which the rows of ink
are sharpest (a projection-profile sweep of DefaultSweepRange, 7 degrees
either way, then a binary search), and how sure that is: the sharpest rows'
score over the weakest in the sweep (skew.c, Leptonica 1.87).
"""

import contextlib
import ctypes
import functools
import io
from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np
from PIL import Image

from . import bundle, sane


@dataclass(frozen=True)
class Skew:
    degrees: float  # counterclockwise, as the page is turned
    confidence: float  # 0 on a page without lines of ink


@functools.cache
def _library() -> ctypes.CDLL:
    path = bundle.leptonica()
    if path is None:
        raise sane.ScanError(
            "Leptonica not found; install Tesseract (see docs/DEVELOPMENT.md)"
        )
    lib = ctypes.CDLL(str(path))
    lib.pixReadMem.restype = ctypes.c_void_p
    lib.pixReadMem.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
    lib.pixFindSkew.restype = ctypes.c_int
    lib.pixFindSkew.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float),
    ]
    lib.pixGenerateHalftoneMask.restype = ctypes.c_void_p
    lib.pixGenerateHalftoneMask.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_int),
        ctypes.c_void_p,
    ]
    lib.pixWriteMemPng.restype = ctypes.c_int
    lib.pixWriteMemPng.argtypes = [
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.c_void_p,
        ctypes.c_float,
    ]
    lib.lept_free.restype = None
    lib.lept_free.argtypes = [ctypes.c_void_p]
    lib.pixDestroy.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
    return lib


@contextlib.contextmanager
def _pix(ink: np.ndarray) -> Iterator[ctypes.c_void_p]:
    """ink (True = ink) as a Leptonica image."""
    png = io.BytesIO()
    Image.fromarray(~ink).convert("1").save(png, "PNG")
    data = png.getvalue()
    pix = ctypes.c_void_p(_library().pixReadMem(data, len(data)))
    if not pix:
        raise sane.ScanError("Leptonica could not read the page")
    try:
        yield pix
    finally:
        _library().pixDestroy(ctypes.byref(pix))


def find_skew(ink: np.ndarray) -> Skew:
    """How far the lines of ink (True = ink) are turned; raises
    sane.ScanError when Leptonica cannot measure it."""
    lib = _library()
    if not ink.any():  # Leptonica refuses an empty page
        return Skew(0.0, 0.0)
    degrees, confidence = ctypes.c_float(), ctypes.c_float()
    with _pix(ink) as pix:
        if lib.pixFindSkew(pix, ctypes.byref(degrees), ctypes.byref(confidence)):
            raise sane.ScanError("Leptonica could not measure the page's skew")
    return Skew(degrees.value, confidence.value)


def halftone_mask(ink: np.ndarray) -> np.ndarray:
    """Where ink (True = ink) at 150 to 200 dpi is dense over an area, as in
    pictures and solid fills, not in lines of text."""
    lib = _library()
    found = ctypes.c_int()
    with _pix(ink) as pix:
        mask = ctypes.c_void_p(
            lib.pixGenerateHalftoneMask(pix, None, ctypes.byref(found), None)
        )
        if not mask:  # Leptonica makes none of a page under 100 pixels
            return np.zeros_like(ink)
        try:
            data, size = ctypes.c_void_p(), ctypes.c_size_t()
            if lib.pixWriteMemPng(ctypes.byref(data), ctypes.byref(size), mask, 0.0):
                raise sane.ScanError("Leptonica could not write its mask")
            try:
                png = ctypes.string_at(data, size.value)
            finally:
                lib.lept_free(data)
        finally:
            lib.pixDestroy(ctypes.byref(mask))
    marked = ~np.asarray(Image.open(io.BytesIO(png)).convert("1"))
    # the mask is made on a smaller copy, and leaves out its last few pixels
    missing = [(0, full - kept) for full, kept in zip(ink.shape, marked.shape)]
    return np.pad(marked, missing)
