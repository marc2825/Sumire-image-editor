"""「質感・写真効果」 in the app: the dialog, the whole image, the 「効果」 tool, saving, undo, presets
and the list's images at once."""
from dataclasses import replace

import pytest
from PIL import Image, ImageChops
from PySide6.QtCore import QItemSelectionModel
from PySide6.QtWidgets import QDialog

from sumire.imaging import load_image
from sumire.photo_dialog import PhotoBatchDialog, PhotoEffectsDialog
from sumire.photo_effects import NEUTRAL, PhotoSettings, preset, render
from sumire.window import Window

from test_gui import draw, wait_saved, window  # noqa: F401  (the window fixture)

FILM = replace(preset("フィルム写真"), seed=77)


def answer(monkeypatch, choice, settings=FILM, amount=100, protect=None):
    """Stand in for the user: set the dialog and press one of its buttons."""
    seen = []

    def confirm(self, dialog, accepted=None):
        seen.append(dialog)
        if isinstance(dialog, PhotoEffectsDialog):
            dialog.set_settings(settings)
            dialog.amount.setValue(amount)
            if protect is not None:
                dialog.protect.setChecked(protect)
            dialog.choice = choice
            return True
        return accepted is not None

    monkeypatch.setattr(Window, "confirm_dialog", confirm)
    return seen


def unchanged_inside(image, before, mask):
    """No pixel differs where ``mask`` is set."""
    inside = mask.point(lambda value: 255 if value else 0)
    return ImageChops.multiply(ImageChops.difference(image, before).convert("L").point(lambda value: 255 if value else 0),
                               inside).getbbox() is None


def settle(qtbot, window):
    qtbot.waitUntil(lambda: not window.finalizing and not window.busy() and window.canvas.ready, timeout=20000)


# --- the dialog ------------------------------------------------------------------------------------

def test_dialog_previews_without_changing_the_image(qtbot, patterned):
    image = patterned.copy()
    dialog = PhotoEffectsDialog(image, replace(NEUTRAL, seed=5))
    qtbot.addWidget(dialog)
    dialog.show()
    # Nothing on yet: nothing to apply.
    assert not dialog.image_button.isEnabled() and not dialog.brush_button.isEnabled()
    assert not dialog.protect.isEnabled()  # no processed area in this image
    dialog.preset_combo.setCurrentIndex(dialog.preset_combo.findText("フィルム写真"))
    dialog.preset_chosen(dialog.preset_combo.currentIndex())
    assert dialog.settings() == replace(preset("フィルム写真"), seed=5)
    assert dialog.image_button.isEnabled()
    qtbot.waitUntil(lambda: dialog.shown is not None and dialog.status.text().startswith("縮小表示"), timeout=10000)
    # The 100 % view shows the image's own pixels with the effects, exactly as they will be applied.
    dialog.set_view("actual")
    qtbot.waitUntil(lambda: dialog.shown is not None and dialog.status.text().startswith("等倍"), timeout=10000)
    result, base = dialog.shown
    box = dialog.actual_box()
    assert base.tobytes() == image.crop(box).tobytes()
    assert result.tobytes() == render(image, dialog.settings()).crop(box).tobytes()
    # Its own undo, a section's reset and the reset of everything.
    dialog.record()
    dialog.sliders["grain"].setValue(90)
    dialog.record()
    dialog.step(-1)
    assert dialog.settings().grain == preset("フィルム写真").grain
    dialog.reset_names(("grain", "grain_size", "grain_roughness", "grain_color", "noise", "noise_color", "noise_shadows"))
    assert dialog.settings().grain == 0 and dialog.settings().vignette == preset("フィルム写真").vignette
    dialog.set_settings(replace(NEUTRAL, seed=dialog.seed), record=True)
    assert dialog.settings().neutral and not dialog.image_button.isEnabled()
    dialog.reject()
    assert image.tobytes() == patterned.tobytes()


def test_dialog_registers_and_deletes_presets(qtbot, patterned, monkeypatch):
    stored = []
    dialog = PhotoEffectsDialog(patterned, replace(FILM, grain=12), store_presets=lambda values: stored.append(values) or True)
    qtbot.addWidget(dialog)
    from PySide6.QtWidgets import QInputDialog, QMessageBox
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("いつもの", True))
    dialog.save_preset()
    assert stored[-1] == {"いつもの": replace(FILM, grain=12).to_dict()}
    assert dialog.preset_combo.currentText() == "いつもの" and dialog.preset_delete.isEnabled()
    # A built-in preset's name cannot be taken.
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("フィルム写真", True))
    dialog.save_preset()
    assert len(stored) == 1 and "組み込み" in dialog.error.text()
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.Yes)
    dialog.delete_preset()
    assert stored[-1] == {}
    dialog.reject()


# --- the whole image -------------------------------------------------------------------------------

def test_whole_image_is_one_undo_step_saved_and_keeps_the_mosaic(qtbot, window, monkeypatch):
    settle(qtbot, window)
    # A mosaic first: the effects leave it exactly as it is.
    window.set_mode("mosaic")
    settle(qtbot, window)
    draw(window, (20, 20), (60, 20))
    wait_saved(qtbot, window)
    mosaic = window.document.edit_mask.copy()
    assert mosaic.getbbox() is not None
    before = window.document.image.copy()
    revision = window.document.revision
    answer(monkeypatch, "image", amount=80)
    window.editor_actions["photo"].trigger()
    settle(qtbot, window)
    wait_saved(qtbot, window)
    document = window.document
    assert document.revision != revision and document.edited
    assert document.edit_mask.tobytes() == mosaic.tobytes()  # not a processed area, and the old one kept
    assert unchanged_inside(document.image, before, mosaic)
    assert ImageChops.difference(document.image, before).getbbox(alpha_only=False) is not None
    assert document.image.getchannel("A").tobytes() == before.getchannel("A").tobytes()
    # The saved file is what is shown; the settings are remembered for the next time.
    with Image.open(document.output) as saved:
        assert saved.convert("RGBA").tobytes() == document.image.tobytes()
    assert window.photo_settings == FILM and window.mode_strengths["photo"] == 80
    assert window.workspace_settings()["photo"]["effects"] == FILM.to_dict()
    window.history(False)
    settle(qtbot, window)
    assert window.document.image.tobytes() == before.tobytes()
    window.history(True)
    settle(qtbot, window)
    assert unchanged_inside(window.document.image, before, mosaic)
    assert ImageChops.difference(window.document.image, before).getbbox(alpha_only=False) is not None


def test_cancelling_the_dialog_changes_nothing(qtbot, window, monkeypatch):
    settle(qtbot, window)
    before, revision = window.document.image.tobytes(), window.document.revision
    monkeypatch.setattr(Window, "confirm_dialog", lambda self, dialog, accepted=None: False)
    window.open_photo_effects()
    assert window.document.image.tobytes() == before and window.document.revision == revision
    assert window.photo_settings.neutral and not window.document.dirty


# --- the 「効果」 tool -------------------------------------------------------------------------------

def test_the_effect_tool_paints_only_where_drawn(qtbot, window, monkeypatch):
    settle(qtbot, window)
    seen = answer(monkeypatch, "brush", amount=100)
    # The button opens the settings while none are chosen, and keeps the tool afterwards.
    window.photo_tool_button.click()
    assert seen and window.mode == "photo" and window.photo_panel.isVisibleTo(window.tools_panel)
    assert window.expansion_row.isHidden() and window.strength_box.suffix() == "%"
    assert "効果の適用量" in window.strength_label.text() and "フィルム写真" in window.photo_summary.text()
    settle(qtbot, window)
    before = window.document.image.copy()
    effect = window.canvas.effect
    assert effect is not None and effect.tobytes() == render(before, FILM).tobytes()
    draw(window, (30, 60), (120, 60))
    wait_saved(qtbot, window)
    image = window.document.image
    assert window.document.edit_mask.getbbox() is None  # the effect is not a processed area
    assert image.getpixel((75, 60)) == effect.getpixel((75, 60))
    assert image.getpixel((75, 5)) == before.getpixel((75, 5))
    # The effect image is brought up to date around the stroke, as if made again from the start.
    settle(qtbot, window)
    fresh = render(window.document.image, FILM)
    assert max(high for _low, high in ImageChops.difference(window.canvas.effect, fresh).getextrema()) <= 1
    window.history(False)
    settle(qtbot, window)
    assert window.document.image.tobytes() == before.tobytes()
    # Not an editing preset.
    window.save_preset()
    assert "効果は編集プリセットに登録できません" in window.status.text()


def test_the_effect_tool_and_its_settings_come_back(qtbot, window, monkeypatch):
    settle(qtbot, window)
    window.photo_settings = FILM
    window.photo_feather.setValue(24)
    window.photo_protect.setChecked(False)
    window.set_mode("photo")
    window.strength.setValue(40)
    data = window.workspace_settings()
    assert data["mode"] == "photo" and data["strengths"]["photo"] == 40
    assert data["photo"] == {"effects": FILM.to_dict(), "feather": 24, "protect": False}
    window.set_mode("mosaic")
    window.photo_settings = replace(NEUTRAL, seed=1)
    window.photo_feather.setValue(0)
    window.photo_protect.setChecked(True)
    window.restore_settings(data)
    assert window.mode == "photo" and window.strength.value() == 40
    assert window.photo_settings == FILM and window.photo_feather.value() == 24 and not window.photo_protect.isChecked()
    tool = window.tool()
    assert tool.effect == FILM and tool.feather == 24 and not tool.protect and tool.opacity == 40 and tool.expansion == 0
    # Broken stored values are ignored.
    window.restore_photo_state({"effects": {"grain": 999}, "feather": -3, "protect": "yes"})
    assert window.photo_settings == FILM and window.photo_feather.value() == 24


def test_registered_presets_are_kept_in_the_settings_and_reset(qtbot, window):
    assert window.photo_presets() == {}
    assert window.store_photo_presets({"いつもの": FILM.to_dict(), "": {}, "x" * 61: {}})
    assert set(window.photo_presets()) == {"いつもの"}
    assert window.preferences.data["photo_presets"]["いつもの"] == FILM.to_dict()
    window.preferences.save({**window.preferences.data, "photo_presets": ["broken"]})
    assert window.photo_presets() == {}
    window.store_photo_presets({"いつもの": FILM.to_dict()})
    assert window.reset_all_settings() is not False
    assert window.photo_presets() == {} and "photo_presets" not in window.preferences.data


# --- the list's images at once ----------------------------------------------------------------------

def test_effects_on_the_selected_images_are_saved(qtbot, window, monkeypatch):
    settle(qtbot, window)
    first, second, third = window.model.paths
    before = {path: path.read_bytes() for path in (first, second, third)}
    selection = window.list.selectionModel()
    selection.select(window.proxy.index(1, 0), QItemSelectionModel.SelectionFlag.Select)
    assert window.workflow_actions["photo_batch"].isEnabled()
    seen = []

    def confirm(self, dialog, accepted=None):
        assert isinstance(dialog, PhotoBatchDialog)
        dialog.choice.setCurrentIndex(dialog.choice.findText("フィルム写真"))
        seen.append(dialog.chosen())
        return True

    monkeypatch.setattr(Window, "confirm_dialog", confirm)
    window.workflow_actions["photo_batch"].trigger()
    qtbot.waitUntil(lambda: window.batch_job is None and "質感・写真効果をかけました" in window.status.text(), timeout=20000)
    paths, settings, amount, protect = seen[0]
    assert paths == [second] and settings == preset("フィルム写真", window.photo_settings) and amount == 100 and protect
    assert "保存 1 / 失敗 0" in window.status.text()
    # The shown image and the one not chosen are untouched; the chosen one has the effects.
    assert first.read_bytes() == before[first] and third.read_bytes() == before[third]
    original = Image.open(__import__("io").BytesIO(before[second])).convert("RGBA")
    assert load_image(second).convert("RGBA").tobytes() == render(original, settings).tobytes()


def test_nothing_to_do_without_other_images(qtbot, tmp_path, patterned):
    patterned.save(tmp_path / "only.png")
    widget = Window()
    qtbot.addWidget(widget)
    widget.show()
    widget.open_inputs([str(tmp_path / "only.png")])
    qtbot.waitUntil(lambda: widget.document is not None and widget.canvas.ready, timeout=10000)
    assert not widget.workflow_actions["photo_batch"].isEnabled()
    widget.photo_to_images()
    assert "かける画像がありません" in widget.status.text()
    widget.auto.setChecked(False)


@pytest.mark.parametrize("key", ["photo"])
def test_the_effects_are_off_in_a_zip(window, key):
    assert window.editor_actions[key] in window.read_only_widgets()
    assert window.workflow_actions["photo_batch"] in window.read_only_widgets()
    assert all(widget in window.read_only_widgets() for widget in window.photo_widgets())
