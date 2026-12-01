"""Shared deterministic preprocessing for seed images, uploads, and inference."""
from __future__ import annotations

import hashlib
import io
import warnings
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

PREPROCESS_VERSION = 'barrel-v1-224'
SOFT_FOCUS_WARNING = 'Soft focus: small bubbles may be missed. Consider a sharper photo.'
Image.MAX_IMAGE_PIXELS = 30_000_000


class ImageProblem(ValueError):
    pass


def decode(data: bytes) -> Image.Image:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as source:
                if source.format not in {'JPEG', 'PNG', 'WEBP'}:
                    raise ImageProblem('Use a JPG, PNG, or WebP photo. Export HEIC photos to JPG first.')
                if getattr(source, 'n_frames', 1) != 1:
                    raise ImageProblem('Use a single still image.')
                im = ImageOps.exif_transpose(source).convert('RGB')
                if min(im.size) < 300:
                    raise ImageProblem('This photo is too small. Upload an original at least 300 pixels on each side.')
                return im
    except ImageProblem:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError,
            Image.DecompressionBombWarning, ValueError) as exc:
        raise ImageProblem('Could not read this image. Use an original JPG, PNG, or WebP photo.') from exc


def pixel_hash(im: Image.Image) -> str:
    return hashlib.sha256(str(im.size).encode() + im.tobytes()).hexdigest()


def _stopper_next_to_dock_rail(gray: np.ndarray, joined_dark: np.ndarray, *, lighter_rail=False):
    """Recover a horizontal stopper bridged to a long dark vertical rail."""
    h, w = gray.shape
    dark = (gray < 85).astype(np.uint8)
    rail_height = int(h * .15) | 1
    vertical_kernel = np.ones((rail_height, 1), np.uint8)
    solid_rails = cv2.morphologyEx(dark, cv2.MORPH_OPEN, vertical_kernel)
    rails = cv2.morphologyEx(joined_dark, cv2.MORPH_OPEN, vertical_kernel)
    horizontal = cv2.morphologyEx(dark - solid_rails, cv2.MORPH_CLOSE, np.ones((5, 9), np.uint8))
    band_width = int(w * .085) | 1
    horizontal = cv2.morphologyEx(horizontal, cv2.MORPH_OPEN, np.ones((3, band_width), np.uint8))
    contours, _ = cv2.findContours(horizontal, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidates = []
    for contour in contours:
        x, y, width, height = cv2.boundingRect(contour)
        center = (x + width / 2) / w
        area = cv2.contourArea(contour)
        if not (.085*w <= width <= .26*w and .02*h <= height <= .125*h
                and .20*h <= y and y + height <= .79*h and .35 <= center <= .73
                and 1.2 <= width / height <= 5 and area >= .50 * width * height):
            continue
        if lighter_rail:
            # The wider brightness range is only used in the known offset dock
            # framing, with the illuminated diffuser immediately left of the barrel.
            if not (.56 <= center <= .70 and .14*w <= width <= .25*w):
                continue
            diffuser = gray[y:y + height, max(0, x - width):x - width//3]
            if np.median(diffuser) < 160:
                continue
        # A vertical rail must be touching the candidate. Without it, the original
        # framing rules apply and we avoid treating other dark horizontal marks as a stopper.
        band_rails = np.count_nonzero(rails[y:y + height], axis=0) >= height * .75
        edge = w // 40
        if band_rails[max(0, x - edge):x + edge].any() or band_rails[x + width - edge:x + width + edge].any():
            candidates.append((area, x, y, width, height))
    return max(candidates, default=None)


def _barrel_box(stopper, size, scale, bottom_limit):
    if stopper is None:
        return None
    _, x, y, width, height = stopper
    w, h = size
    center = (x + width / 2) / scale
    diameter = width / scale
    left = max(0, round(center - diameter * .60))
    right = min(w, round(center + diameter * .60))
    top = round((y + height) / scale - diameter * .025)
    bottom = min(round(h * bottom_limit), round(top + diameter * 5.2))
    if bottom - top < diameter * .9:
        return None
    return [left, top, right, bottom]


def clean(im: Image.Image) -> tuple[Image.Image, dict]:
    """Find the dark stopper in upright, tip-down photos, then crop the fluid side.

    This deliberately supports similar framing to the pilot, not arbitrary photos.
    No smoothing, generative edits, or selective bubble enhancement is applied.
    """
    w, h = im.size
    if w > h:
        raise ImageProblem('Use a portrait photo with the plunger at the top and tip at the bottom, like the pilot photos.')
    scale = min(1.0, 1200 / h)
    small = np.asarray(im.resize((round(w * scale), round(h * scale))))
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    sh, sw = gray.shape
    search = np.zeros_like(gray)
    search[round(sh*.23):round(sh*.80), round(sw*.28):round(sw*.72)] = 1
    mask = ((gray < 100) & (search > 0)).astype('uint8') * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 5), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidates = []
    for contour in contours:
        x, y, bw, bh = cv2.boundingRect(contour)
        center = (x + bw/2) / sw
        if .055*sw < bw < .32*sw and .006*sh < bh < .095*sh and bw/bh > 1.2 and .35 < center < .65:
            candidates.append((cv2.contourArea(contour), x, y, bw, bh))
    stopper = max(candidates, default=None)
    crop_box = _barrel_box(stopper, im.size, scale, .82)
    dock_rail = crop_box is None
    if dock_rail:
        dock_stopper = _stopper_next_to_dock_rail(gray, mask)
        if dock_stopper is not None:
            stopper = dock_stopper
        crop_box = _barrel_box(dock_stopper, im.size, scale, .96)
    if crop_box is None:
        # Keep the stopper threshold fixed. Only the independent rail evidence
        # gets a brighter cutoff when the dock's rail is washed out by the light.
        lighter_mask = cv2.morphologyEx((gray < 120).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((9, 5), np.uint8))
        lighter_stopper = _stopper_next_to_dock_rail(gray, lighter_mask, lighter_rail=True)
        if lighter_stopper is not None:
            stopper = lighter_stopper
        crop_box = _barrel_box(lighter_stopper, im.size, scale, .96)
    if stopper is None:
        raise ImageProblem('Cannot locate the dark rubber stopper. Use similar framing, sharper focus, and even lighting.')
    if crop_box is None:
        raise ImageProblem('Too little barrel is visible below the stopper. Include the entire fluid-filled region.')
    _, x, y, bw, bh = stopper
    crop = im.crop(crop_box)
    fitted = ImageOps.contain(crop, (224, 224), Image.Resampling.LANCZOS)
    # The padding is constant and independent of the label.
    processed = Image.new('RGB', (224, 224), (128, 128, 128))
    processed.paste(fitted, ((224-fitted.width)//2, (224-fitted.height)//2))
    sharpness = float(cv2.Laplacian(cv2.cvtColor(np.asarray(crop.resize((224, 448))), cv2.COLOR_RGB2GRAY), cv2.CV_64F).var())
    messages = []
    if sharpness < 18:
        messages.append(SOFT_FOCUS_WARNING)
    return processed, {
        'version': PREPROCESS_VERSION, 'original_width': w, 'original_height': h,
        'crop_box': crop_box, 'stopper_box': [round(x/scale), round(y/scale), round(bw/scale), round(bh/scale)],
        'sharpness': round(sharpness, 2), 'warnings': messages,
        **({'stopper_locator': 'dock-rail'} if dock_rail else {}),
        'crop_note': 'Automatic crop. Check that all liquid and suspected air are included.',
    }


def tensor_array(im: Image.Image) -> np.ndarray:
    a = np.asarray(im, dtype=np.float32) / 255.0
    a = (a - np.array([.485, .456, .406], np.float32)) / np.array([.229, .224, .225], np.float32)
    return a.transpose(2, 0, 1).copy()
