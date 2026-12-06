"""The operations behind 「質感・写真効果」 (texture and photo effects), on Pillow images only.

The image being worked on is three "F" planes (R, G, B as 0–255 floats). Each operation takes
them and returns new ones, so the image itself is rounded to 8 bits once, at the very end.
Pillow blurs 8-bit images only: a blur goes through an 8-bit copy, which is only ever used to
compute a correction (an error of at most half a level, smoothed by the blur itself).

Anything that depends on the position in the image (noise, the vignette, the aberration, the
reduced grid of the softening) is computed in the whole image's coordinates. A part of the
image therefore comes out exactly as it does in the whole image, given a margin for the blurs
(``photo_effects.margin``); that is what the 1:1 preview, the strips of a large image and the
brush rely on.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass
from functools import lru_cache

from PIL import Image, ImageFilter, ImageMath

# Noise is drawn in tiles of this many grid points; each tile has its own seed, so any part of
# the noise can be made without making the rest.
TILE = 128
# The sum of two uniform bytes: mean 255, standard deviation sqrt(2 * (256² − 1) / 12).
_PAIR_SD = math.sqrt(2 * (256 ** 2 - 1) / 12)


@dataclass(frozen=True)
class Frame:
    """Where the planes are: the whole image's size at this resolution, the planes' top left in
    it, this resolution relative to the original (1, or less for a reduced preview), the size of
    fine detail in px at this resolution, and the seed of the noise."""
    full: tuple[int, int]
    offset: tuple[int, int]
    scale: float
    unit: float
    seed: int

    @property
    def longest(self):
        """The original image's longer side, in px."""
        return max(self.full) / self.scale


def ev(expression, **images):
    return ImageMath.lambda_eval(expression, **images)


def smoothstep(a, x, low, high):
    """0 below ``low``, 1 above ``high``, smooth in between (inside an ImageMath expression)."""
    t = a["min"](a["max"]((x - low) * (1.0 / (high - low)), 0.0), 1.0)
    return t * t * (3.0 - t * 2.0)


def smooth_value(x, low, high):
    if high <= low:  # a step (e.g. the bloom's threshold at 100 %: only pure white)
        return 1.0 if x >= low else 0.0
    t = min(1.0, max(0.0, (x - low) / (high - low)))
    return t * t * (3 - 2 * t)


# --- planes --------------------------------------------------------------------------------------------

def planes_of(rgb):
    return tuple(channel.convert("F") for channel in rgb.split())


def to8(plane):
    """Rounded and clipped to 0–255 (Pillow's float-to-8-bit conversion clips and truncates)."""
    return ev(lambda a: a["p"] + 0.5, p=plane).convert("L")


def rgb_of(planes):
    return Image.merge("RGB", [to8(plane) for plane in planes])


def luma(planes):
    r, g, b = planes
    return ev(lambda a: a["r"] * 0.299 + a["g"] * 0.587 + a["b"] * 0.114, r=r, g=g, b=b)


def blur(plane, radius):
    """A Gaussian blur of a plane (radius = standard deviation, px)."""
    if radius < 0.25:
        return plane
    return to8(plane).filter(ImageFilter.GaussianBlur(radius)).convert("F")


def blur_rgb(planes, radius):
    if radius < 0.25:
        return planes
    return planes_of(rgb_of(planes).filter(ImageFilter.GaussianBlur(radius)))


def add_all(planes, delta):
    """The same correction on every channel (a change of lightness that keeps the colour)."""
    return tuple(ev(lambda a: a["p"] + a["d"], p=plane, d=delta) for plane in planes)


def tone_mask(planes, low, high):
    """An 8-bit weight: 0 where the lightness is below ``low`` (0–1), 255 above ``high``."""
    table = [round(255 * smooth_value(value / 255, low, high)) for value in range(256)]
    return to8(luma(planes)).point(table)


def ramps(frame, size):
    """The whole-image x and y coordinate (pixel centres, 0–1) of every pixel of the planes."""
    width, height = size
    (full_width, full_height), (x0, y0) = frame.full, frame.offset
    row = Image.new("F", (width, 1))
    row.putdata([(x0 + x + 0.5) / full_width for x in range(width)])
    column = Image.new("F", (1, height))
    column.putdata([(y0 + y + 0.5) / full_height for y in range(height)])
    return row.resize(size, Image.Resampling.NEAREST), column.resize(size, Image.Resampling.NEAREST)


# --- noise ---------------------------------------------------------------------------------------------

def _tile(seed, plane, column, row):
    key = ((seed * 1_000_003 + plane) * 1_000_003 + column) * 1_000_003 + row
    data = random.Random(key).randbytes(TILE * TILE * 2)
    return (Image.frombytes("L", (TILE, TILE), data[:TILE * TILE]),
            Image.frombytes("L", (TILE, TILE), data[TILE * TILE:]))


def grid_noise(seed, plane, box):
    """Noise on the grid points ``box`` (x0, y0, x1, y1; may be negative): mean 0, deviation 1."""
    x0, y0, x1, y1 = box
    first, second = Image.new("L", (x1 - x0, y1 - y0)), Image.new("L", (x1 - x0, y1 - y0))
    for row in range(y0 // TILE, (y1 - 1) // TILE + 1):
        for column in range(x0 // TILE, (x1 - 1) // TILE + 1):
            a, b = _tile(seed, plane, column, row)
            first.paste(a, (column * TILE - x0, row * TILE - y0))
            second.paste(b, (column * TILE - x0, row * TILE - y0))
    return ev(lambda a: (a["p"] + a["q"] - 255.0) * (1 / _PAIR_SD), p=first.convert("F"), q=second.convert("F"))


def _bicubic_weights(t):
    t = abs(t)
    if t < 1:
        return 1.5 * t ** 3 - 2.5 * t ** 2 + 1
    if t < 2:
        return -0.5 * t ** 3 + 2.5 * t ** 2 - 4 * t + 2
    return 0.0


@lru_cache(maxsize=64)
def _interpolated_deviation(cell):
    """How much enlarging noise ``cell`` times with Pillow's bicubic filter (a = −0.5) lowers its
    deviation: the root mean square of the weights over the positions that occur, per axis."""
    total, samples = 0.0, 4096
    for x in range(samples):
        u = (x + 0.5) / cell - 0.5
        phase = u - math.floor(u)
        total += sum(_bicubic_weights(phase - k) ** 2 for k in range(-2, 4))
    return total / samples  # per axis the variance factor; two axes multiply to this squared, the deviation to this


def noise(frame, plane, size, cell):
    """Noise of mean 0 and deviation 1 for the planes' pixels, ``cell`` original px across.

    In a reduced preview, grain finer than a preview pixel would be averaged away when the full
    image is shown that small; it is drawn one preview pixel across and weaker by as much."""
    width, height = size
    cell = cell * frame.scale
    weaker = 1.0
    if cell < 1.0:
        weaker, cell = cell, 1.0
    x0, y0 = frame.offset
    seed = frame.seed if frame.scale == 1 else frame.seed + 7919  # a reduced preview has its own grid
    if cell == 1.0:
        field = grid_noise(seed, plane, (x0, y0, x0 + width, y0 + height))
    else:
        gx0, gy0 = math.floor(x0 / cell) - 2, math.floor(y0 / cell) - 2
        gx1, gy1 = math.ceil((x0 + width) / cell) + 2, math.ceil((y0 + height) / cell) + 2
        grid = grid_noise(seed, plane, (gx0, gy0, gx1, gy1))
        field = grid.resize(size, Image.Resampling.BICUBIC,
                            box=(x0 / cell - gx0, y0 / cell - gy0, (x0 + width) / cell - gx0, (y0 + height) / cell - gy0))
        weaker /= _interpolated_deviation(round(cell, 3))
    if weaker == 1.0:
        return field
    return ev(lambda a: a["n"] * weaker, n=field)


# --- detail ----------------------------------------------------------------------------------------------

# Below about one level, a difference is mostly the rounding of an 8-bit gradient; detail is not
# strengthened there (the square of the level where the strengthening is half).
STEP = 1.2 ** 2


def texture(planes, frame, amount):
    """Fine detail (pores, hair, fabric) stronger or weaker; large structures and strong edges
    are mostly left alone, because only the small differences are changed."""
    unit = frame.unit
    y = luma(planes)
    coarse = blur(y, 2.4 * unit)
    if amount > 0:
        band = ev(lambda a: a["f"] - a["c"], f=blur(y, 0.6 * unit), c=coarse)  # not the pixel-level noise
        gain = 2.2 * amount / 100
    else:
        band = ev(lambda a: a["y"] - a["c"], y=y, c=coarse)
        gain = amount / 100
    knee = 6.0
    if amount < 0:
        return add_all(planes, ev(lambda a: a["b"] * gain / ((a["b"] * (1 / knee)) ** 2 + 1.0), b=band))
    # Differences of about one level are the steps of 8-bit gradients: making them stronger would show bands.
    return add_all(planes, ev(lambda a: a["b"] * gain / ((a["b"] * (1 / knee)) ** 2 + 1.0) * (a["b"] * a["b"]) / (a["b"] * a["b"] + STEP),
                              b=band))


def clarity_radius(frame):
    return max(6.0, frame.longest / 100) * frame.scale


def clarity(planes, frame, amount):
    """Local contrast at a middle scale, mostly in the midtones; strong edges are limited so that
    no bright or dark halo forms along them."""
    y = luma(planes)
    band = ev(lambda a: a["y"] - a["b"], y=y, b=blur(y, clarity_radius(frame)))
    gain = amount / 100 * (0.9 if amount > 0 else 0.75)
    knee = 24.0
    step = STEP if amount > 0 else 0.0
    delta = ev(lambda a: a["b"] / (abs(a["b"]) * (1 / knee) + 1.0) * gain * (1.0 - (a["y"] * (2 / 255) - 1.0) ** 2)
               * (a["b"] * a["b"]) / (a["b"] * a["b"] + step + 1e-6), b=band, y=y)
    return add_all(planes, delta)


def sharpness(planes, frame, amount, radius, threshold):
    """Unsharp masking of the lightness (never of the colour, which would fringe); below 0 the
    same detail is taken away instead. Differences under ``threshold`` levels are left alone."""
    radius = radius * frame.scale
    if radius < 0.25:
        return planes
    y = luma(planes)
    band = ev(lambda a: a["y"] - a["b"], y=y, b=blur(y, radius))
    if amount < 0:
        return add_all(planes, ev(lambda a: a["b"] * (amount / 100), b=band))
    gain = 1.8 * amount / 100
    if threshold <= 0:
        return add_all(planes, ev(lambda a: a["b"] * gain, b=band))
    square = float(threshold) ** 2
    return add_all(planes, ev(lambda a: a["b"] * gain * (a["b"] * a["b"]) / (a["b"] * a["b"] + square), b=band))


def frequency(planes, frame, radius, detail, smoothing):
    """Frequency separation: the image as its smooth part plus its detail. The detail can be made
    stronger or weaker and blotches in the smooth part evened out, while edges (large steps of
    the smooth part) are kept."""
    radius = radius * frame.scale
    low = blur_rgb(planes, radius)
    kept = low
    if smoothing:
        wider = blur_rgb(low, radius * 2)
        share, knee = smoothing / 100, 10.0
        kept = tuple(ev(lambda a: a["l"] + (a["w"] - a["l"]) * share / (abs(a["w"] - a["l"]) * (1 / knee) + 1.0), l=l, w=w)
                     for l, w in zip(low, wider))
    gain = detail / 100
    return tuple(ev(lambda a: a["k"] + (a["p"] - a["l"]) * gain, k=k, p=p, l=l) for k, p, l in zip(kept, planes, low))


# --- light ------------------------------------------------------------------------------------------------

def gloss_radius(frame):
    return max(6.0, frame.longest / 50) * frame.scale


def gloss(planes, frame, amount, level):
    """Calmer shine (hair, skin, clothes). Shine is the light's own colour added on top of the
    surface's, so it lifts the smallest of R, G and B above that of the surroundings. Where that
    happens in the bright range, the pixel is drawn towards the colour around it, which brings
    back the surface's colour and evens the bright strands; skin, bright clothes and flat white
    areas, which do not stand out like this, stay as they are, and so do small isolated highlights
    (the light in the eyes). A single photo cannot truly separate reflection from colour; this
    only changes how the shine looks."""
    r, g, b = planes
    radius = gloss_radius(frame)
    lowest = ev(lambda a: a["min"](a["min"](a["r"], a["g"]), a["b"]), r=r, g=g, b=b)
    lifted = ev(lambda a: a["max"](a["n"] - a["s"], 0.0), n=blur(lowest, 2.0 * frame.unit), s=blur(lowest, radius))
    share = amount / 100 * 0.9
    # The widest look around of all the steps, so its strips are the largest: the weight is built
    # factor by factor (multiplied in the same order as in one expression, so the same values) and
    # each working plane goes as soon as its factor is done.
    tone = tone_mask(planes, max(0.05, level / 100 - 0.1), min(1.0, level / 100 + 0.1)).convert("F")
    weight = ev(lambda a: a["t"] * (share / 255) * a["min"](a["l"] * (1 / 30), 1.0), t=tone, l=lifted)
    del tone
    # Shine is nearly the colour of the light: little difference between the channels for its brightness.
    highest = ev(lambda a: a["max"](a["max"](a["r"], a["g"]), a["b"]), r=r, g=g, b=b)
    weight = ev(lambda a: a["w"] * smoothstep(a, 1.0 - (a["h"] - a["n"]) / (a["h"] + 1.0), 0.72, 0.9), w=weight, h=highest, n=lowest)
    del highest, lowest
    # A small, isolated highlight (the light in the eyes) has little lifted area around it: kept.
    spread = blur(lifted, 6.0 * frame.unit)
    weight = ev(lambda a: a["w"] * smoothstep(a, a["s"] / (a["l"] + 1.0), 0.25, 0.6), w=weight, s=spread, l=lifted)
    del spread, lifted
    # The colour around, one channel at a time (the same values as the three blurred together).
    result = []
    for plane in planes:
        local = blur(plane, radius)
        result.append(ev(lambda a: a["p"] - a["w"] * a["max"](a["p"] - a["l"], 0.0), p=plane, w=weight, l=local))
        del local
    return tuple(result)


# --- noise and grain --------------------------------------------------------------------------------------

def _linear(value):
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def _encoded_slope(linear):
    """d(sRGB)/d(linear) at ``linear``."""
    return 12.92 if linear <= 0.0031308 else 1.055 / 2.4 * max(linear, 1e-6) ** (1 / 2.4 - 1)


@lru_cache(maxsize=32)
def _noise_table(shadows):
    """Deviation of camera noise per 8-bit level (×60, as a lookup table), 1 at middle grey.

    Light noise grows with the square root of the light (shot noise), on top of a constant floor
    (read noise, larger with ``shadows``); both happen on the sensor's linear values and are
    seen through the sRGB curve, which is why dark parts look noisier."""
    read = 0.0015 + 0.012 * shadows / 100

    def deviation(level):
        linear = _linear(level / 255)
        return math.sqrt(linear * 0.004 + read ** 2) * min(_encoded_slope(linear), 6.0)

    middle = deviation(118)
    return [min(255, round(60 * deviation(level) / middle)) for level in range(256)]


def sensor_noise(planes, frame, amount, color, shadows):
    """Noise like a digital camera or a phone: fine in the lightness, blotchier in the colour,
    and stronger in the dark parts. An approximation on the finished colours, not a simulation
    of the sensor."""
    size = planes[0].size
    deviation = to8(luma(planes)).point(_noise_table(int(shadows))).convert("F")
    strength = amount / 100 * 9.0 / 60
    fine = noise(frame, 20, size, 1.0)
    dy = ev(lambda a: a["n"] * a["s"] * strength, n=fine, s=deviation)
    r, g, b = planes
    if not color:
        return add_all(planes, dy)
    chroma = strength * color / 100 * 1.1
    cell = 2.2 * frame.unit / frame.scale
    cb = ev(lambda a: a["n"] * a["s"] * chroma, n=noise(frame, 21, size, cell), s=deviation)
    cr = ev(lambda a: a["n"] * a["s"] * chroma, n=noise(frame, 22, size, cell), s=deviation)
    return (ev(lambda a: a["p"] + a["y"] + a["r"] * 1.402, p=r, y=dy, r=cr),
            ev(lambda a: a["p"] + a["y"] - a["b"] * 0.344 - a["r"] * 0.714, p=g, y=dy, b=cb, r=cr),
            ev(lambda a: a["p"] + a["y"] + a["b"] * 1.772, p=b, y=dy, b=cb))


def film_grain(planes, frame, amount, size, roughness, color):
    """Film grain: noise with grains ``size`` px across (correlated between neighbouring pixels,
    not pixel by pixel), clumping more with ``roughness``, most visible in the midtones."""
    shape = planes[0].size
    clumps = roughness / 100 * 0.9
    grain = noise(frame, 30, shape, size)
    if clumps:
        grain = ev(lambda a: (a["g"] + a["c"] * clumps) * (1 / math.sqrt(1 + clumps ** 2)), g=grain, c=noise(frame, 31, shape, size * 2.5))
    tone = ev(lambda a: (1.0 - (a["y"] * (2 / 255) - 1.0) ** 2) * 0.7 + 0.3, y=luma(planes))
    strength = amount / 100 * 16.0
    mix = color / 100
    result = []
    for index, plane in enumerate(planes):
        own = grain
        if mix:
            norm = 1 / math.sqrt((1 - mix) ** 2 + mix ** 2)
            own = ev(lambda a: (a["g"] * (1 - mix) + a["c"] * mix) * norm, g=grain, c=noise(frame, 32 + index, shape, size))
        result.append(ev(lambda a: a["p"] + a["n"] * a["t"] * strength, p=plane, n=own, t=tone))
    return tuple(result)


def skin_texture(planes, frame, amount, scale):
    """Fine, uneven texture for areas that look too smooth (meant for skin, by brush): grain at
    a few sizes, sparse small darker spots and faint unevenness of colour, mostly where the image
    is smooth and of middle lightness. It does not copy any real skin."""
    size = planes[0].size
    unit = frame.unit / frame.scale * scale / 100  # original px
    y = luma(planes)
    band = ev(lambda a: a["y"] - a["b"], y=y, b=blur(y, 2.4 * frame.unit))
    fine, middle, spots = noise(frame, 40, size, 0.9 * unit), noise(frame, 41, size, 1.8 * unit), noise(frame, 42, size, 1.4 * unit)
    micro = ev(lambda a: a["f"] * 0.55 + a["m"] * 0.45 - a["max"](a["s"] * -1.0 - 1.2, 0.0) * 1.6, f=fine, m=middle, s=spots)
    weight = ev(lambda a: (1.0 / ((a["b"] * (1 / 5.0)) ** 2 + 1.0)) * smoothstep(a, a["y"] * (1 / 255), 0.12, 0.35)
                * (1.0 - smoothstep(a, a["y"] * (1 / 255), 0.82, 0.97)), b=band, y=y)
    strength = amount / 100 * 6.0
    delta = ev(lambda a: a["m"] * a["w"] * strength, m=micro, w=weight)
    tint = ev(lambda a: a["n"] * a["w"] * strength * 0.5, n=noise(frame, 43, size, 14 * unit), w=weight)
    r, g, b = planes
    return (ev(lambda a: a["p"] + a["d"] + a["t"], p=r, d=delta, t=tint),
            ev(lambda a: a["p"] + a["d"] - a["t"] * 0.15, p=g, d=delta, t=tint),
            ev(lambda a: a["p"] + a["d"] - a["t"] * 0.35, p=b, d=delta, t=tint))


# --- optics -------------------------------------------------------------------------------------------------

def lens_blur(planes, frame, radius, highlights):
    """Out-of-focus blur: bright points spread into larger, brighter patches instead of fading
    as in a plain blur (each pixel counts more the brighter it is). An approximation: no depth,
    and the patches are round-soft rather than sharp discs."""
    radius = radius * frame.scale
    if radius < 0.3:
        return planes
    plain = blur_rgb(planes, radius)
    weight = highlights / 100 * 5.0
    if not weight:
        return plain
    mask = tone_mask(planes, 0.7, 0.98)
    lit = tuple(ev(lambda a: a["p"] * a["m"] * (1 / 255), p=p, m=mask.convert("F")) for p in planes)
    lit = blur_rgb(lit, radius)
    spread = blur(mask.convert("F"), radius)
    return tuple(ev(lambda a: (a["a"] + a["b"] * weight) / (a["m"] * (weight / 255) + 1.0), a=a_, b=b_, m=spread)
                 for a_, b_ in zip(plain, lit))


def soft_focus(planes, frame, amount, radius, highlights):
    """A soft-focus (diffusion) filter: a blurred copy is laid over the image, so outlines stay
    and light spreads softly around them; with ``highlights``, mostly the bright parts spread."""
    blurred = blur_rgb(planes, radius * frame.scale)
    share, bright = amount / 100 * 0.55, highlights / 100
    return tuple(ev(lambda a: a["p"] + ((a["b"] - a["p"]) * (1 - bright) + a["max"](a["b"] - a["p"], 0.0) * (bright * 1.3)) * share,
                    p=p, b=b) for p, b in zip(planes, blurred))


def bloom(planes, frame, amount, radius, threshold):
    """Light spilling from the bright parts into their surroundings (added light; nothing darker)."""
    low = threshold / 100
    mask = tone_mask(planes, low, min(1.0, low + 0.15)).convert("F")
    bright = tuple(ev(lambda a: a["p"] * a["m"] * (1 / 255), p=p, m=mask) for p in planes)
    radius = radius * frame.scale
    near, far = blur_rgb(bright, radius * 0.3), blur_rgb(bright, radius)
    gain = amount / 100 * 1.2
    return tuple(ev(lambda a: 255.0 - (255.0 - a["p"]) * (255.0 - a["min"]((a["n"] * 0.4 + a["f"] * 0.6) * gain, 255.0)) * (1 / 255),
                    p=p, n=n, f=f) for p, n, f in zip(planes, near, far))


def centre(frame, centre_x, centre_y):
    width, height = frame.full
    return width * (0.5 + centre_x / 100), height * (0.5 + centre_y / 100)


ABERRATION = 0.0025  # the largest difference of magnification between red and blue (±0.25 %)


def aberration(planes, frame, amount, centre_x, centre_y):
    """Lateral chromatic aberration: red and blue enlarged slightly differently about the centre,
    so colour fringes grow towards the corners. Where a shifted channel would come from outside
    the image, the channel is left as it was."""
    k = amount / 100 * ABERRATION
    cx, cy = centre(frame, centre_x, centre_y)
    ox, oy = frame.offset
    size = planes[0].size
    ones = Image.new("F", size, 1.0)
    result = list(planes)
    for index, factor in ((0, 1 + k), (2, 1 - k)):
        data = (1 / factor, 0, (ox - cx) / factor + cx - ox, 0, 1 / factor, (oy - cy) / factor + cy - oy)
        moved = planes[index].transform(size, Image.Transform.AFFINE, data, Image.Resampling.BICUBIC)
        inside = ones.transform(size, Image.Transform.AFFINE, data, Image.Resampling.NEAREST)
        result[index] = ev(lambda a: a["m"] * a["i"] + a["p"] * (1.0 - a["i"]), m=moved, i=inside, p=planes[index])
    return tuple(result)


def vignette(planes, frame, amount, size, feather, centre_x, centre_y):
    """Darker (or, below 0, lighter) towards the edges, in an ellipse that follows the image's
    shape; 1 at the corners of a centred vignette."""
    x, y = ramps(frame, planes[0].size)
    cx, cy = 0.5 + centre_x / 100, 0.5 + centre_y / 100
    start = 0.95 - 0.75 * size / 100
    end = start + 0.05 + 0.6 * feather / 100
    reach = ev(lambda a: smoothstep(a, ((((a["x"] - cx) * 2.0) ** 2 + ((a["y"] - cy) * 2.0) ** 2) * 0.5) ** 0.5, start, end), x=x, y=y)
    if amount >= 0:
        darker = amount / 100 * 0.8
        return tuple(ev(lambda a: a["p"] * (1.0 - a["v"] * darker), p=p, v=reach) for p in planes)
    lighter = -amount / 100 * 0.6
    return tuple(ev(lambda a: a["p"] + (255.0 - a["p"]) * a["v"] * lighter, p=p, v=reach) for p in planes)


def softening_factor(amount):
    return 1 - 0.72 * amount / 100


def soften(planes, frame, amount):
    """Less resolved, as from a camera with fewer pixels: reduced (each pixel averaging an area)
    and enlarged back to the same size. Not a resize: the size stays."""
    factor = softening_factor(amount)
    full_width, full_height = frame.full
    # An odd number of reduced pixels: then no edge between them falls exactly on a pixel's centre
    # (a·W/n = k + ½ would need 2aW = n(2k + 1), even = odd), so a part of the image is reduced
    # exactly as in the whole, whatever the rounding of the box's coordinates.
    small_width, small_height = (max(1, round(side * factor)) for side in (full_width, full_height))
    small_width, small_height = (side - 1 if side % 2 == 0 else side for side in (small_width, small_height))
    ox, oy = frame.offset
    width, height = planes[0].size
    # The reduced grid is the whole image's; only its points lying inside the planes are made.
    a0, a1 = -((-ox * small_width) // full_width), (ox + width) * small_width // full_width
    b0, b1 = -((-oy * small_height) // full_height), (oy + height) * small_height // full_height
    if a1 <= a0 or b1 <= b0:
        return planes
    sx, sy = full_width / small_width, full_height / small_height
    down = (a0 * sx - ox, b0 * sy - oy, a1 * sx - ox, b1 * sy - oy)
    i0, i1 = -((ox * small_width - a0 * full_width) // small_width), (a1 * full_width - ox * small_width) // small_width
    j0, j1 = -((oy * small_height - b0 * full_height) // small_height), (b1 * full_height - oy * small_height) // small_height
    i0, j0, i1, j1 = max(0, i0), max(0, j0), min(width, i1), min(height, j1)
    if i1 <= i0 or j1 <= j0:
        return planes
    up = ((ox + i0) / sx - a0, (oy + j0) / sy - b0, (ox + i1) / sx - a0, (oy + j1) / sy - b0)
    result = []
    for plane in planes:
        small = plane.resize((a1 - a0, b1 - b0), Image.Resampling.BOX, box=down)
        back = small.resize((i1 - i0, j1 - j0), Image.Resampling.BICUBIC, box=up)
        out = plane.copy()
        out.paste(back, (i0, j0))
        result.append(out)
    return tuple(result)


# --- transparency ------------------------------------------------------------------------------------------

def bleed(image):
    """RGB of an RGBA image in which fully transparent pixels take the colour of the visible
    pixels near them, so that blurs never pull in the (meaningless) colour stored there."""
    alpha = image.getchannel("A")
    rgb = image.convert("RGB")
    if alpha.getextrema()[0] > 0:
        return rgb
    known = alpha.point(lambda value: 255 if value else 0)
    if known.getbbox() is None:
        return rgb
    premultiplied = image.convert("RGBa")
    for radius in (2, 8, 32, 128):
        if radius > 8:
            factor = radius // 8
            small = premultiplied.reduce(factor)
            spread = small.filter(ImageFilter.GaussianBlur(8)).resize(image.size, Image.Resampling.BILINEAR).convert("RGBA")
        else:
            spread = premultiplied.filter(ImageFilter.GaussianBlur(radius)).convert("RGBA")
        found = spread.getchannel("A").point(lambda value: 255 if value else 0)
        new = Image.composite(found, Image.new("L", image.size), known.point(lambda value: 255 - value))
        rgb.paste(spread.convert("RGB"), mask=new)
        known.paste(255, mask=new)
        if known.getextrema()[0] == 255:
            break
    return rgb
