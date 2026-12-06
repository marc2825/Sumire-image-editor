"""「質感・写真効果」 without the interface: identity, bounds, seeds, parts of the image, transparency,
the processed area, presets and the 「効果」 brush."""
import random
import threading
from dataclasses import replace

import pytest
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageStat

from sumire import photo_effects
from sumire.export import Cancelled
from sumire.imaging import Document, ImageProblem, Stroke, Tool
from sumire.photo_effects import (LIMITS, NEUTRAL, PRESETS, PhotoSettings, apply, blend, margin, preset, preset_text, render,
                                  rerender)

# One setting per effect, at a clear but ordinary strength.
SINGLE = {
    "texture": {"texture": 60}, "texture_down": {"texture": -60}, "clarity": {"clarity": 60}, "clarity_down": {"clarity": -60},
    "sharpness": {"sharpness": 70}, "sharpness_down": {"sharpness": -70},
    "separation": {"detail": 160, "smoothing": 40}, "gloss": {"gloss": 80, "gloss_level": 60}, "skin": {"skin": 70},
    "grain": {"grain": 70, "grain_color": 40}, "noise": {"noise": 70}, "soft_focus": {"soft_focus": 60},
    "bloom": {"bloom": 60, "bloom_threshold": 40}, "lens_blur": {"lens_blur": 6}, "vignette": {"vignette": 60},
    "vignette_light": {"vignette": -60, "centre_x": 20}, "aberration": {"aberration": 100}, "softening": {"softening": 60},
}


def photo(size=(96, 72), alpha=False):
    """Edges, gradients, a bright highlight and texture, so every effect has something to change."""
    width, height = size
    base = Image.linear_gradient("L").resize(size)
    noise = Image.frombytes("L", size, random.Random(width * 7 + height).randbytes(width * height)).filter(ImageFilter.BoxBlur(1))
    image = Image.merge("RGB", (base, ImageChops.add(base.transpose(Image.Transpose.FLIP_LEFT_RIGHT), noise, 2.0),
                                noise.filter(ImageFilter.GaussianBlur(1))))
    draw = ImageDraw.Draw(image)
    draw.rectangle((width // 4, height // 4, width // 2, height // 2), fill=(240, 236, 230))
    draw.ellipse((width * 2 // 3, height // 3, width * 2 // 3 + 6, height // 3 + 6), fill=(255, 255, 255))
    draw.line((0, height - 8, width, 8), fill=(20, 30, 40), width=2)
    image = image.convert("RGBA")
    if alpha:
        a = Image.new("L", size, 255)
        ImageDraw.Draw(a).rectangle((0, 0, width // 5, height - 1), fill=0)
        ImageDraw.Draw(a).rectangle((width // 5, 0, width // 3, height - 1), fill=128)
        image.putalpha(a)
    return image


def differs(a, b):
    return ImageChops.difference(a, b).getbbox(alpha_only=False) is not None


def largest_difference(a, b):
    return max(high for _low, high in ImageChops.difference(a, b).getextrema())


# --- identity, bounds and seeds -------------------------------------------------------------------

def test_neutral_settings_change_nothing():
    image = photo(alpha=True)
    assert NEUTRAL.neutral and not NEUTRAL.effects()
    assert render(image, NEUTRAL).tobytes() == image.tobytes()
    result, changed = apply(image, NEUTRAL)
    assert not changed and result.tobytes() == image.tobytes()
    # Settings that only matter while their effect is on change nothing either.
    quiet = replace(NEUTRAL, grain_size=30, noise_color=90, soft_radius=80, bloom_threshold=10, vignette_size=90,
                    centre_x=40, sharpen_radius=25, skin_scale=180, gloss_level=50, separation_radius=30, seed=12345)
    assert quiet.neutral and render(image, quiet).tobytes() == image.tobytes()
    unchanged, changed = apply(image, preset("自然な写真"), amount=0)
    assert not changed and unchanged.tobytes() == image.tobytes()


@pytest.mark.parametrize("name", list(SINGLE))
def test_each_effect_changes_the_image_but_not_its_size_or_transparency(name):
    image = photo(alpha=True)
    settings = PhotoSettings(**SINGLE[name], seed=7)
    assert settings.effects()
    result = render(image, settings)
    assert result.mode == "RGBA" and result.size == image.size
    assert result.getchannel("A").tobytes() == image.getchannel("A").tobytes()
    assert differs(result, image)
    # Fully transparent pixels keep exactly what was stored in them.
    clear = image.getchannel("A").point(lambda value: 255 if value == 0 else 0)
    assert ImageChops.multiply(ImageChops.difference(result, image).convert("L"), clear).getbbox() is None


def test_extreme_values_work_on_every_kind_of_image():
    lowest = PhotoSettings(**{name: low for name, (low, _high, _neutral) in LIMITS.items()}, seed=0)
    highest = PhotoSettings(**{name: high for name, (_low, high, _neutral) in LIMITS.items()}, seed=photo_effects.SEED_LIMIT)
    images = [photo(), photo(alpha=True), Image.new("RGBA", (1, 1), (10, 200, 30, 255)), Image.new("RGBA", (1, 40), (128, 128, 128, 255)),
              Image.new("RGBA", (3, 2), (0, 0, 0, 0)), Image.new("RGBA", (50, 30), (255, 255, 255, 255)),
              Image.new("RGBA", (40, 40), (0, 0, 0, 255))]
    for settings in (lowest, highest):
        settings.check()
        for image in images:
            result = render(image, settings)
            assert result.size == image.size and result.getchannel("A").tobytes() == image.getchannel("A").tobytes()


def test_out_of_range_values_are_refused_and_stored_values_are_checked():
    for name, (low, high, _neutral) in LIMITS.items():
        for value in (low - 1, high + 1):
            with pytest.raises(ImageProblem):
                render(photo(), replace(NEUTRAL, **{name: value}))
    with pytest.raises(ImageProblem):
        replace(NEUTRAL, grain=10.5).check()
    with pytest.raises(ImageProblem):
        replace(NEUTRAL, seed=-1).check()
    with pytest.raises(ImageProblem):
        blend(photo(), photo(), amount=101)
    stored = PhotoSettings(grain=30, vignette=-20, seed=99).to_dict()
    assert PhotoSettings.from_dict(stored) == PhotoSettings(grain=30, vignette=-20, seed=99)
    # Unknown keys are ignored; wrong kinds and values out of range keep the base's value.
    messy = {**stored, "grain": "30", "vignette": 1000, "texture": True, "unknown": 5, "seed": 2 ** 40}
    base = PhotoSettings(grain=5, texture=10, seed=3)
    assert PhotoSettings.from_dict(messy, base) == PhotoSettings(grain=5, vignette=0, texture=10, seed=3)
    assert PhotoSettings.from_dict(None) == NEUTRAL and PhotoSettings.from_dict([1, 2]) == NEUTRAL


def test_noise_is_the_same_for_the_same_seed_and_differs_for_another():
    image = photo()
    for values in ({"grain": 60}, {"noise": 60}, {"skin": 60}):
        first = render(image, PhotoSettings(**values, seed=11))
        assert render(image, PhotoSettings(**values, seed=11)).tobytes() == first.tobytes()
        assert render(image, PhotoSettings(**values, seed=12)).tobytes() != first.tobytes()


def test_cancelling_stops_the_work():
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        render(photo(), PhotoSettings(grain=40), cancel=cancel)


# --- a part of the image is the same as in the whole ----------------------------------------------

@pytest.mark.parametrize("values", [*SINGLE.values(), *(preset(name).to_dict() for name in PRESETS)])
def test_a_region_matches_the_same_part_of_the_whole_image(values):
    image = photo((120, 90))
    settings = PhotoSettings.from_dict({**values, "seed": 5})
    whole = render(image, settings)
    for box in ((0, 0, 40, 30), (37, 21, 101, 77), (110, 80, 120, 90)):
        part = render(image, settings, region=box)
        # Floating-point rounding can differ by one level now and then, never more.
        assert largest_difference(part, whole.crop(box)) <= 1
    with pytest.raises(ValueError):
        render(image, settings, region=(0, 0, 121, 10))


def test_strips_of_a_large_image_join_without_seams(monkeypatch):
    image = photo((130, 160))
    # Every effect, the ones that look far around included: each step has its own strips.
    settings = PhotoSettings(grain=40, noise=30, vignette=30, softening=30, sharpness=40, texture=30, aberration=40,
                             clarity=30, detail=130, smoothing=30, gloss=50, skin=40, soft_focus=30, bloom=30, lens_blur=6, seed=3)
    whole = render(image, settings)
    monkeypatch.setattr(photo_effects, "STRIP_PIXELS", 130 * 20)
    split = []
    original = photo_effects.strips
    monkeypatch.setattr(photo_effects, "strips", lambda *args: split.append(original(*args)) or split[-1])
    steps = []
    striped = render(image, settings, progress=lambda done, total: steps.append((done, total)))
    assert sum(len(parts) > 1 for parts in split) >= 5  # most steps went in strips
    assert steps[-1] == (len(settings.effects()), len(settings.effects()))
    assert largest_difference(striped, whole) <= 1


def test_strips_cover_the_rows_once_and_stay_small():
    assert photo_effects.strips(100, 50, 0) == [(0, 100)]
    for height, width, reach in ((4000, 6000, 0), (4000, 6000, 300), (3000, 200, 40), (4000, 6000, 1500)):
        parts = photo_effects.strips(height, width, reach)
        assert parts[0][0] == 0 and parts[-1][1] == height
        assert all(a[1] == b[0] for a, b in zip(parts, parts[1:]))
        rows = parts[0][1] - parts[0][0]
        assert len(parts) == 1 or rows >= 2 * reach  # no more than about twice the pixels computed
        assert len(parts) == 1 or (rows + 2 * reach) * width <= max(photo_effects.STRIP_PIXELS, 4 * reach * width)


def test_an_effect_image_is_brought_up_to_date_around_a_change():
    image = photo((120, 90))
    settings = replace(preset("スマートフォン写真"), seed=8)
    effect = render(image, settings)
    changed = image.copy()
    ImageDraw.Draw(changed).rectangle((50, 30, 70, 50), fill=(200, 20, 20, 255))
    updated = rerender(effect, changed, settings, (50, 30, 71, 51))
    assert largest_difference(updated, render(changed, settings)) <= 1
    assert margin(settings, image.size) > 0 and margin(NEUTRAL, image.size) == 0


def test_a_reduced_preview_gets_the_same_kind_of_result():
    image = photo((200, 150))
    settings = replace(preset("フィルム写真"), seed=2)
    small = image.resize((100, 75), Image.Resampling.LANCZOS)
    preview = render(small, settings, scale=0.5)
    reduced = render(image, settings).resize((100, 75), Image.Resampling.LANCZOS)
    assert preview.size == (100, 75)
    # Same look, not the same pixels: the mean brightness stays close.
    mean = lambda picture: ImageStat.Stat(picture.convert("L")).mean[0]
    assert abs(mean(preview) - mean(reduced)) < 6


# --- how much, and where ---------------------------------------------------------------------------

def test_amount_and_the_processed_area():
    image = photo()
    settings = PhotoSettings(vignette=100, grain=50, seed=4)
    full, changed = apply(image, settings)
    assert changed
    half, _ = apply(image, settings, amount=50)
    x, y = 2, 2
    expected = [(a + b) / 2 for a, b in zip(image.getpixel((x, y)), full.getpixel((x, y)))]
    assert all(abs(value - target) <= 1 for value, target in zip(half.getpixel((x, y)), expected))
    protect = Image.new("L", image.size)
    ImageDraw.Draw(protect).rectangle((10, 10, 40, 40), fill=255)
    kept, _ = apply(image, settings, protect=protect)
    assert kept.crop((10, 10, 41, 41)).tobytes() == image.crop((10, 10, 41, 41)).tobytes()
    assert differs(kept.crop((50, 10, 90, 60)), image.crop((50, 10, 90, 60)))
    with pytest.raises(ImageProblem):
        apply(image, settings, protect=Image.new("L", (5, 5)))
    # An RGB image comes back as RGBA.
    rgb, changed = apply(image.convert("RGB"), settings)
    assert changed and rgb.mode == "RGBA" and rgb.size == image.size


# --- presets ---------------------------------------------------------------------------------------

def test_built_in_presets_are_valid_named_and_keep_the_seed():
    base = replace(NEUTRAL, seed=4321)
    for name in PRESETS:
        chosen = preset(name, base)
        chosen.check()
        assert not chosen.neutral and chosen.seed == 4321
        label, tip = preset_text(name)
        assert label and tip
    assert {"自然な写真", "スマートフォン写真", "やわらかいポートレート", "コンパクトデジカメ", "フィルム写真",
            "髪をやわらかく", "肌のきめ（控えめ）"} == set(PRESETS)


# --- the 「効果」 brush ------------------------------------------------------------------------------

def brush_document(size=(120, 80)):
    document = Document(None, photo(size))
    return document


def photo_tool(**changes):
    values = {"diameter": 20, "opacity": 100, "effect": PhotoSettings(vignette=100, grain=60, clarity=50, seed=6),
              "feather": 0, "protect": True}
    return Tool("photo", expansion=0, **{**values, **changes})


def test_the_brush_paints_the_effect_without_marking_a_processed_area():
    document = brush_document()
    original = document.image.copy()
    tool = photo_tool()
    effect = render(document.image, tool.effect)
    stroke = Stroke(document, tool, effect)
    stroke.add((20, 40))
    stroke.add((100, 40))
    # Going over the same place again in one stroke adds nothing.
    stroke.add((20, 40))
    assert stroke.finish()
    assert document.edit_mask.getbbox() is None
    assert document.image.getpixel((60, 40)) == effect.getpixel((60, 40))
    assert document.image.getpixel((60, 5)) == original.getpixel((60, 5))
    assert document.undo() and document.image.tobytes() == original.tobytes()


def test_the_brush_mixes_by_its_amount_and_keeps_the_processed_area():
    document = brush_document()
    original = document.image.copy()
    ImageDraw.Draw(document.edit_mask).rectangle((55, 30, 65, 50), fill=255)
    black = Image.new("RGBA", original.size, (0, 0, 0, 255))  # an effect image that is easy to measure
    stroke = Stroke(document, photo_tool(opacity=50), black)
    stroke.add((20, 40))
    stroke.add((100, 40))
    stroke.finish()
    assert all(abs(value - target / 2) <= 1 for value, target in zip(document.image.getpixel((40, 40))[:3], original.getpixel((40, 40))))
    assert document.image.crop((55, 30, 66, 51)).tobytes() == original.crop((55, 30, 66, 51)).tobytes()
    assert document.edit_mask.getbbox() == (55, 30, 66, 51)
    # Without the protection the processed area is painted too (and still not marked again).
    document.undo()
    stroke = Stroke(document, photo_tool(protect=False), black)
    stroke.add((20, 40))
    stroke.add((100, 40))
    stroke.finish()
    assert document.image.getpixel((60, 40)) == (0, 0, 0, 255) and document.edit_mask.getbbox() == (55, 30, 66, 51)


def test_the_brush_edge_fades_over_the_feather():
    document = brush_document()
    original = document.image.copy()
    black = Image.new("RGBA", original.size, (0, 0, 0, 255))
    stroke = Stroke(document, photo_tool(feather=12), black)
    stroke.add((20, 40))
    stroke.add((100, 40))
    stroke.finish()
    weight = lambda y: 1 - document.image.getpixel((60, y))[0] / max(1, original.getpixel((60, y))[0])
    # Strongest along the stroke, fading past its edge (y 30–50), nothing far away.
    assert weight(40) > 0.8 and 0.05 < weight(54) < weight(48) < weight(40)
    assert document.image.getpixel((60, 75)) == original.getpixel((60, 75))
    assert document.edit_mask.getbbox() is None


def test_a_cancelled_brush_stroke_leaves_nothing():
    document = brush_document()
    original = document.image.copy()
    tool = photo_tool(feather=6)
    stroke = Stroke(document, tool, render(document.image, tool.effect))
    stroke.add((10, 10))
    stroke.add((110, 70))
    stroke.cancel()
    assert document.image.tobytes() == original.tobytes() and document.revision == 0
