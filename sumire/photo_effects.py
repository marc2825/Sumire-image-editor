"""「質感・写真効果」: settings, built-in presets and the rendering of a whole image or a part of it.

Qt-free, so the dialog, the brush, the list's batch work and future automatic tools all call the
same ``render``. Every effect is a manual adjustment with fixed rules; nothing here analyses
what the image shows.

- All values are whole numbers (as on the sliders); 0, or the listed default, changes nothing.
  Settings that change nothing give back the image unchanged, pixel for pixel.
- Sizes are in px of the original image. A reduced preview passes ``scale`` and gets the same
  look at its size; ``region`` renders a part exactly as it is in the whole image.
- Noise is seeded (``seed``): the same image and settings always give the same pixels.
- The size, the transparency (alpha) and fully transparent pixels are never changed.
"""
from __future__ import annotations
from .i18n import tr

import math
from dataclasses import asdict, dataclass, fields, replace

from PIL import Image, ImageChops

from .export import check_cancel
from .imaging import ImageProblem
from . import photo_filters as pf

# name: (lowest, highest, neutral). Every setting is an int.
LIMITS = {
    "texture": (-100, 100, 0), "clarity": (-100, 100, 0),
    "sharpness": (-100, 100, 0), "sharpen_radius": (5, 30, 10), "sharpen_threshold": (0, 30, 2),
    "separation_radius": (1, 64, 6), "detail": (0, 200, 100), "smoothing": (0, 100, 0),
    "gloss": (0, 100, 0), "gloss_level": (40, 95, 80),
    "skin": (0, 100, 0), "skin_scale": (50, 200, 100),
    "grain": (0, 100, 0), "grain_size": (10, 40, 15), "grain_roughness": (0, 100, 50), "grain_color": (0, 100, 0),
    "noise": (0, 100, 0), "noise_color": (0, 100, 40), "noise_shadows": (0, 100, 50),
    "soft_focus": (0, 100, 0), "soft_radius": (2, 100, 16), "soft_highlights": (0, 100, 50),
    "bloom": (0, 100, 0), "bloom_radius": (4, 200, 40), "bloom_threshold": (0, 100, 80),
    "lens_blur": (0, 100, 0), "lens_highlights": (0, 100, 50),
    "vignette": (-100, 100, 0), "vignette_size": (0, 100, 50), "vignette_feather": (0, 100, 50),
    "aberration": (-100, 100, 0), "centre_x": (-50, 50, 0), "centre_y": (-50, 50, 0),
    "softening": (0, 100, 0),
}
SEED_LIMIT = 2 ** 31 - 1
DEFAULT_SEED = 1


@dataclass(frozen=True)
class PhotoSettings:
    texture: int = 0
    clarity: int = 0
    sharpness: int = 0
    sharpen_radius: int = 10  # tenths of a px
    sharpen_threshold: int = 2  # levels
    separation_radius: int = 6  # px
    detail: int = 100  # %
    smoothing: int = 0
    gloss: int = 0
    gloss_level: int = 80  # % lightness where the shine starts to be calmed
    skin: int = 0
    skin_scale: int = 100  # %
    grain: int = 0
    grain_size: int = 15  # tenths of a px
    grain_roughness: int = 50
    grain_color: int = 0
    noise: int = 0
    noise_color: int = 40
    noise_shadows: int = 50
    soft_focus: int = 0
    soft_radius: int = 16  # px
    soft_highlights: int = 50
    bloom: int = 0
    bloom_radius: int = 40  # px
    bloom_threshold: int = 80  # % lightness
    lens_blur: int = 0  # px
    lens_highlights: int = 50
    vignette: int = 0
    vignette_size: int = 50
    vignette_feather: int = 50
    aberration: int = 0
    centre_x: int = 0  # % of the width from the middle (vignette and aberration)
    centre_y: int = 0
    softening: int = 0
    seed: int = DEFAULT_SEED

    def check(self):
        for name, (low, high, _neutral) in LIMITS.items():
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ImageProblem(tr("質感・写真効果の値が範囲外です。"))
        if type(self.seed) is not int or not 0 <= self.seed <= SEED_LIMIT:
            raise ImageProblem(tr("質感・写真効果の値が範囲外です。"))
        return self

    def to_dict(self):
        """Everything, as stored in presets (unknown keys are ignored when reading)."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data, base=None):
        """Settings from stored values; values that are missing, of the wrong kind or out of range
        keep the value of ``base`` (or the neutral one)."""
        base = base or cls()
        changes = {}
        if isinstance(data, dict):
            for name, (low, high, _neutral) in LIMITS.items():
                value = data.get(name)
                if type(value) is int and low <= value <= high:
                    changes[name] = value
            seed = data.get("seed")
            if type(seed) is int and 0 <= seed <= SEED_LIMIT:
                changes["seed"] = seed
        return replace(base, **changes)

    def effects(self):
        """The names of the effects that change the image (in the order they are applied)."""
        return [name for name, _step, active, _margin in STEPS if active(self)]

    @property
    def neutral(self):
        return not self.effects()

    def with_effects_of(self, other):
        """``other``'s effect values with this seed (built-in presets do not choose the noise)."""
        return replace(other, seed=self.seed)


NEUTRAL = PhotoSettings()
EFFECT_FIELDS = tuple(LIMITS)
assert set(EFFECT_FIELDS) | {"seed"} == {field.name for field in fields(PhotoSettings)}
assert all(getattr(NEUTRAL, name) == neutral for name, (_low, _high, neutral) in LIMITS.items())


# Built-in presets: fixed combinations of the effects above (the names are stored in Japanese and
# translated where they are shown). They can be adjusted after they are chosen.
PRESETS = {
    "自然な写真": dict(softening=12, sharpness=15, noise=14, noise_color=30, vignette=8, aberration=10, clarity=-5),
    "スマートフォン写真": dict(softening=22, sharpness=38, sharpen_radius=8, noise=32, noise_color=55, noise_shadows=60,
                       texture=-12, clarity=8, vignette=5),
    "やわらかいポートレート": dict(soft_focus=28, soft_radius=20, soft_highlights=65, texture=-25, clarity=-10,
                         bloom=10, vignette=10, grain=8, grain_size=12),
    "コンパクトデジカメ": dict(softening=30, noise=30, noise_color=60, sharpness=45, sharpen_radius=12, vignette=14,
                      aberration=30, bloom=6),
    "フィルム写真": dict(grain=40, grain_size=18, grain_roughness=55, grain_color=15, softening=18, soft_focus=10, bloom=14,
                   vignette=20, clarity=-5, aberration=10),
    "髪をやわらかく": dict(gloss=60, texture=-25, sharpness=-20, softening=12),
    "肌のきめ（控えめ）": dict(skin=35, smoothing=15),
}


def preset_text(name):
    """(the name shown, what it does) of a built-in preset, in the interface language."""
    return {
        "自然な写真": (tr("自然な写真"), tr("控えめな写真らしさ：解像感を少し落とし、わずかなノイズ・周辺減光・色収差を加えます。")),
        "スマートフォン写真": (tr("スマートフォン写真"), tr("スマートフォンらしさ：暗部で強めのノイズ、強めのシャープネス、つぶれ気味の細部。")),
        "やわらかいポートレート": (tr("やわらかいポートレート"), tr("人物向け：ソフトフォーカスとわずかな光のにじみ。細部と光沢は控えめにします。")),
        "コンパクトデジカメ": (tr("コンパクトデジカメ"), tr("小型のデジタルカメラらしさ：低めの解像感、ノイズ、周辺減光と色収差。")),
        "フィルム写真": (tr("フィルム写真"), tr("フィルムらしさ：粒状感、やわらかい光のにじみ、周辺減光。")),
        "髪をやわらかく": (tr("髪をやわらかく"), tr("髪の強い光沢と、細かすぎる毛先を抑えます。ブラシで髪だけに使うのがおすすめです。")),
        "肌のきめ（控えめ）": (tr("肌のきめ（控えめ）"), tr("なめらかすぎる部分に細かなきめを加えます。ブラシで肌だけに使うのがおすすめです。")),
    }[name]
for _values in PRESETS.values():
    assert NEUTRAL.from_dict(_values) == replace(NEUTRAL, **_values)


def preset(name, base=NEUTRAL):
    """A built-in preset with ``base``'s seed."""
    return base.with_effects_of(replace(NEUTRAL, **PRESETS[name]))


# --- the steps, in the order they are applied ------------------------------------------------------------
# Retouching first (frequency separation, shine, detail, skin), then the lens (blur, diffusion,
# glow, aberration, vignette), then the camera (resolution, noise, sharpening) and film grain last.

def _blur_margin(radius):
    return math.ceil(3.5 * radius) + 3 if radius >= 0.25 else 0


STEPS = (
    ("frequency", lambda p, f, s: pf.frequency(p, f, s.separation_radius, s.detail, s.smoothing),
     lambda s: s.detail != 100 or s.smoothing > 0,
     lambda s, f: _blur_margin(s.separation_radius * f.scale) + (_blur_margin(2 * s.separation_radius * f.scale) if s.smoothing else 0)),
    ("gloss", lambda p, f, s: pf.gloss(p, f, s.gloss, s.gloss_level), lambda s: s.gloss > 0,
     lambda s, f: _blur_margin(pf.gloss_radius(f)) + _blur_margin(6.0 * f.unit)),  # the spread is a blur of a blur
    ("texture", lambda p, f, s: pf.texture(p, f, s.texture), lambda s: s.texture != 0,
     lambda s, f: _blur_margin(2.4 * f.unit)),
    ("clarity", lambda p, f, s: pf.clarity(p, f, s.clarity), lambda s: s.clarity != 0,
     lambda s, f: _blur_margin(pf.clarity_radius(f))),
    ("skin", lambda p, f, s: pf.skin_texture(p, f, s.skin, s.skin_scale), lambda s: s.skin > 0,
     lambda s, f: _blur_margin(2.4 * f.unit)),
    ("lens_blur", lambda p, f, s: pf.lens_blur(p, f, s.lens_blur, s.lens_highlights), lambda s: s.lens_blur > 0,
     lambda s, f: _blur_margin(s.lens_blur * f.scale)),
    ("soft_focus", lambda p, f, s: pf.soft_focus(p, f, s.soft_focus, s.soft_radius, s.soft_highlights), lambda s: s.soft_focus > 0,
     lambda s, f: _blur_margin(s.soft_radius * f.scale)),
    ("bloom", lambda p, f, s: pf.bloom(p, f, s.bloom, s.bloom_radius, s.bloom_threshold), lambda s: s.bloom > 0,
     lambda s, f: _blur_margin(s.bloom_radius * f.scale)),
    ("aberration", lambda p, f, s: pf.aberration(p, f, s.aberration, s.centre_x, s.centre_y), lambda s: s.aberration != 0,
     lambda s, f: math.ceil(abs(s.aberration) / 100 * pf.ABERRATION * 1.5 * math.hypot(*f.full)) + 3),
    ("vignette", lambda p, f, s: pf.vignette(p, f, s.vignette, s.vignette_size, s.vignette_feather, s.centre_x, s.centre_y),
     lambda s: s.vignette != 0, lambda s, f: 0),
    ("softening", lambda p, f, s: pf.soften(p, f, s.softening), lambda s: s.softening > 0,
     lambda s, f: math.ceil(6 / pf.softening_factor(s.softening)) + 3),
    ("noise", lambda p, f, s: pf.sensor_noise(p, f, s.noise, s.noise_color, s.noise_shadows), lambda s: s.noise > 0,
     lambda s, f: 0),
    ("sharpness", lambda p, f, s: pf.sharpness(p, f, s.sharpness, s.sharpen_radius / 10, s.sharpen_threshold),
     lambda s: s.sharpness != 0, lambda s, f: _blur_margin(s.sharpen_radius / 10 * f.scale)),
    ("grain", lambda p, f, s: pf.film_grain(p, f, s.grain, s.grain_size / 10, s.grain_roughness, s.grain_color),
     lambda s: s.grain > 0, lambda s, f: 0),
)

# The steps run one after another over the whole part being rendered. A large part goes through
# each step in strips of about this many pixels, counting the rows the step looks at above and
# below (its margin), which bounds the step's own working memory; the strips join without seams
# (see photo_filters). A strip is at least twice as tall as the margin, so a step computes no more
# than about twice the pixels; when the strips would cover most of the part anyway, it is one strip.
STRIP_PIXELS = 4_000_000


def strips(height, width, reach):
    """Row ranges (top, bottom) splitting ``height`` rows of ``width`` px for a step that looks
    ``reach`` rows above and below."""
    rows = max(16, STRIP_PIXELS // max(1, width) - 2 * reach, 2 * reach)
    if rows + 2 * reach >= height:
        return [(0, height)]
    return [(top, min(height, top + rows)) for top in range(0, height, rows)]


def frame_for(size, scale, seed, offset=(0, 0)):
    longest = max(size) / scale
    return pf.Frame(size, offset, scale, max(1.0, longest / 1600) * scale, seed)


def margin(settings, size, scale=1.0):
    """How far (px, at this resolution) the settings look around a pixel: a part of the image is
    rendered with this much of its surroundings so that it matches the whole image."""
    frame = frame_for(size, scale, settings.seed)
    return sum(extent(settings, frame) for _name, _step, active, extent in STEPS if active(settings))


def has_transparency(image):
    return image.mode == "RGBA" and image.getchannel("A").getextrema()[0] < 255


def render(image, settings, *, region=None, scale=1.0, cancel=None, progress=None):
    """``image`` (RGBA) with the effects of ``settings``; only ``region`` (x0, y0, x1, y1) if given.

    ``scale`` is the image's size relative to the original (for a reduced preview); ``progress``
    receives (done, total) steps; ``cancel`` (an Event) stops between steps and strips."""
    settings.check()
    image = image if image.mode == "RGBA" else image.convert("RGBA")
    width, height = image.size
    x0, y0, x1, y1 = region or (0, 0, width, height)
    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
        raise ValueError("region outside the image")
    if settings.neutral:
        return image.crop((x0, y0, x1, y1))
    source = pf.bleed(image) if has_transparency(image) else image
    # The part is computed with the margin of every step around it, which the steps use up.
    extent = margin(settings, image.size, scale)
    crop = (max(0, x0 - extent), max(0, y0 - extent), min(width, x1 + extent), min(height, y1 + extent))
    # The float planes are the largest thing held (12 bytes a pixel): made and released one at a time.
    rgb = (source if crop == (0, 0, width, height) else source.crop(crop)).convert("RGB")
    del source
    planes = tuple(rgb.getchannel(index).convert("F") for index in range(3))
    del rgb
    whole = frame_for(image.size, scale, settings.seed)
    active = [(step, reach(settings, whole)) for _name, step, is_active, reach in STEPS if is_active(settings)]
    for number, (step, reach) in enumerate(active, 1):
        check_cancel(cancel)
        planes = _run_step(step, planes, image.size, crop[:2], scale, settings, reach, cancel)
        if progress is not None:
            progress(number, len(active))
    inner = (x0 - crop[0], y0 - crop[1], x1 - crop[0], y1 - crop[1])
    remaining, channels = list(planes), []
    del planes
    for index in range(3):
        plane = remaining[index] if inner == (0, 0, *remaining[index].size) else remaining[index].crop(inner)
        remaining[index] = None
        channels.append(pf.to8(plane))
        del plane
    result = Image.merge("RGB", channels).convert("RGBA")
    original = image.crop((x0, y0, x1, y1))
    alpha = original.getchannel("A")
    result.putalpha(alpha)
    if alpha.getextrema()[0] == 0:
        # Fully transparent pixels keep exactly what was stored in them.
        result.paste(original, mask=alpha.point(lambda value: 255 if value == 0 else 0))
    return result


def _run_step(step, planes, size, origin, scale, settings, reach, cancel):
    """One step over ``planes`` (the part of an image of ``size`` at ``origin``), in strips when
    large. The strips' results go back into ``planes`` (which only ``render`` holds) as soon as no
    later strip reads those rows: a strip is taller than ``reach``, so only the last result waits."""
    width, height = planes[0].size
    parts = strips(height, width, reach)
    if len(parts) == 1:
        return step(planes, frame_for(size, scale, settings.seed, origin), settings)
    waiting = None
    for top, bottom in parts:
        check_cancel(cancel)
        above, below = max(0, top - reach), min(height, bottom + reach)
        frame = frame_for(size, scale, settings.seed, (origin[0], origin[1] + above))
        done = step(tuple(plane.crop((0, above, width, below)) for plane in planes), frame, settings)
        done = tuple(plane.crop((0, top - above, width, bottom - above)) for plane in done)
        if waiting is not None:
            _put(planes, *waiting)
        waiting = top, done
    _put(planes, *waiting)
    return planes


def _put(planes, top, done):
    for target, plane in zip(planes, done):
        target.paste(plane, (0, top))


def blend(source, result, *, amount=100, protect=None):
    """``result`` over ``source`` at ``amount`` % (0–100), except inside ``protect`` (an L mask:
    the processed area, e.g. a mosaic, which then stays exactly as it is)."""
    if not 0 <= amount <= 100:
        raise ImageProblem(tr("質感・写真効果の値が範囲外です。"))
    if amount == 100 and (protect is None or protect.getbbox() is None):
        return result
    weight = Image.new("L", source.size, round(255 * amount / 100))
    if protect is not None and protect.getbbox() is not None:
        weight = ImageChops.multiply(weight, ImageChops.invert(protect))
    return Image.composite(result, source, weight)


def apply(image, settings, *, amount=100, protect=None, cancel=None, progress=None):
    """The whole image (as RGBA) with the effects, ``amount`` % and outside ``protect``; (image, changed)."""
    image = image if image.mode == "RGBA" else image.convert("RGBA")
    if protect is not None and protect.size != image.size:
        raise ImageProblem(tr("画像とマスクの寸法が一致しません。"))
    if settings.neutral or amount == 0:
        return image.copy(), False
    result = blend(image, render(image, settings, cancel=cancel, progress=progress), amount=amount, protect=protect)
    return result, ImageChops.difference(result, image).getbbox(alpha_only=False) is not None


def rerender(effect, image, settings, box, *, cancel=None):
    """``effect`` (``render`` of an earlier ``image``) brought up to date after only ``box`` of the
    image changed: the part the change can reach is rendered again, the rest is kept."""
    width, height = image.size
    extent = margin(settings, image.size)
    region = (max(0, box[0] - extent), max(0, box[1] - extent), min(width, box[2] + extent), min(height, box[3] + extent))
    result = effect.copy()
    if region[2] > region[0] and region[3] > region[1]:
        result.paste(render(image, settings, region=region, cancel=cancel), region[:2])
    return result
