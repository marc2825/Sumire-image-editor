"""「質感・写真効果」 in the window: the settings dialog, the whole image at once, the 「効果」
tool (its panel and its settings), the presets kept in the settings file and the list's images
at once.

The effects never touch the edit mask (the processed area: mosaic, blur, fill…). By default they
also leave it alone, so a finishing touch cannot weaken a mosaic."""
from __future__ import annotations
from .i18n import tr

import random
from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QDialog, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget

from .archive_features import writes_files
from .imaging import Patch
from .photo_effects import NEUTRAL, SEED_LIMIT, PhotoSettings, apply as apply_effects
from .ui import ValueLabel, slider_with_box

PRESETS_KEY = "photo_presets"
MAX_FEATHER = 200  # px of the original image
MAX_PRESETS = 200


def new_seed():
    return random.Random().randrange(1, SEED_LIMIT)


def changed_area(document, prepared, key):
    """The box changed between the revision an effect image was made for (``prepared``, a key
    (document, revision, effect key)) and ``key``, when one patch apart (a stroke, or its undo
    or redo); None when the whole image has to be made again."""
    if prepared is None or prepared[0] is not document or prepared[2] != key[2] or prepared[1] == key[1]:
        return None
    revisions = {prepared[1], key[1]}
    for patch in document.undo_stack[-1:] + document.redo_stack[-1:]:
        if isinstance(patch, Patch) and {patch.before_revision, patch.after_revision} == revisions:
            return patch.box
    return None


class PhotoFeatures:
    # --- the 「効果」 tool's panel ---------------------------------------------------------------

    def _build_photo_panel(self):
        self.photo_settings = replace(NEUTRAL, seed=new_seed())
        panel = self.photo_panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        heading = ValueLabel()
        heading.set_parts(tr("かける効果"), "")
        layout.addWidget(heading)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.photo_summary = QLabel()
        self.photo_summary.setObjectName("muted")
        self.photo_summary.setWordWrap(True)
        row.addWidget(self.photo_summary, 1)
        self.photo_choose = QPushButton(tr("効果の設定…"))
        self.photo_choose.setToolTip(tr("かける効果（粒状感・ノイズ・質感・周辺減光など）を、プレビューを見ながら選びます。"))
        self.photo_choose.clicked.connect(lambda: self.open_photo_effects(brush=True))
        row.addWidget(self.photo_choose)
        layout.addLayout(row)
        feather_label = ValueLabel()
        feather_label.set_parts(tr("境界のぼかし"), "")
        tip = tr("効果をかけた範囲の縁を、この幅（元画像のpx）でなだらかに薄めます。0で、なぞった範囲にそのままかけます。")
        feather_label.setToolTip(tip)
        self.photo_feather = QSlider(Qt.Orientation.Horizontal)
        self.photo_feather.setRange(0, MAX_FEATHER)
        self.photo_feather.setValue(0)
        self.photo_feather.setToolTip(tip)
        self.photo_feather.setAccessibleName(tr("境界のぼかし"))
        self.photo_feather.valueChanged.connect(self.tool_changed)
        self.photo_feather_box = slider_with_box(self.photo_feather, " px", tr("境界のぼかし（数値）"))
        layout.addLayout(self._slider_heading(feather_label, self.photo_feather_box))
        layout.addWidget(self.photo_feather)
        self.photo_protect = QCheckBox(tr("加工した範囲にはかけない"))
        self.photo_protect.setChecked(True)
        self.photo_protect.setToolTip(tr("モザイク・ぼかし・塗りつぶし・ペンなどで加工した範囲（「マスク」で表示される範囲）は、そのまま残します。"))
        self.photo_protect.toggled.connect(self.tool_changed)
        layout.addWidget(self.photo_protect)
        panel.hide()
        self.show_photo_settings()
        return panel

    def photo_widgets(self):
        return [self.photo_choose, self.photo_feather, self.photo_feather_box, self.photo_protect]

    def show_photo_settings(self):
        from .photo_dialog import describe, effect_names
        self.photo_summary.setText(describe(self.photo_settings, self.photo_presets()))
        self.photo_summary.setToolTip(tr("かける順：{names}").format(names=tr("、").join(effect_names(self.photo_settings)))
                                      if not self.photo_settings.neutral else "")

    def photo_hint(self):
        if self.photo_settings.neutral:
            return tr("「効果の設定…」で、かける効果を選んでください。")
        return tr("なぞった範囲や、長方形・投げ縄などで囲んだ範囲に効果をかけます。"
                  "1回の操作の中では、重ねてなぞっても強くなりません。効果の範囲は「マスク」には入りません。")

    def choose_photo_tool(self):
        """The 「効果」 button: the tool, and the settings first while nothing is chosen yet."""
        if self.busy():
            for mode, button in self.mode_buttons:
                button.setChecked(mode == self.mode)
            return
        self.set_mode("photo")
        if self.photo_settings.neutral and self.document is not None and self.archive is None:
            self.open_photo_effects(brush=True)

    # --- settings kept between runs ------------------------------------------------------------

    def photo_state(self):
        return {"effects": self.photo_settings.to_dict(), "feather": self.photo_feather.value(),
                "protect": self.photo_protect.isChecked()}

    def restore_photo_state(self, data):
        if not isinstance(data, dict):
            return
        self.photo_settings = PhotoSettings.from_dict(data.get("effects"), self.photo_settings)
        feather = data.get("feather")
        if type(feather) is int and 0 <= feather <= MAX_FEATHER:
            self.photo_feather.setValue(feather)
        if isinstance(data.get("protect"), bool):
            self.photo_protect.setChecked(data["protect"])
        self.show_photo_settings()

    def photo_presets(self):
        """The presets the user registered: {name: stored settings}."""
        raw = self.preferences.data.get(PRESETS_KEY, {})
        if not isinstance(raw, dict):
            return {}
        return {name: value for name, value in list(raw.items())[:MAX_PRESETS]
                if isinstance(name, str) and 0 < len(name) <= 60 and isinstance(value, dict)}

    def store_photo_presets(self, values):
        try:
            self.preferences.save({**self.preferences.data, PRESETS_KEY: dict(list(values.items())[:MAX_PRESETS])})
        except OSError:
            return False
        return True

    # --- the dialog and the whole image --------------------------------------------------------

    @writes_files
    def open_photo_effects(self, brush=False):
        if not self.document or self.busy() or self.saving:
            return
        from .photo_dialog import PhotoEffectsDialog
        document = self.document
        amount = self.strength.value() if self.mode == "photo" else self.mode_strengths.get("photo", 100)
        dialog = PhotoEffectsDialog(document.image, self.photo_settings, mask=document.edit_mask, amount=amount,
                                    protect=self.photo_protect.isChecked(), user_presets=self.photo_presets(),
                                    store_presets=self.store_photo_presets, brush=brush, parent=self)
        accepted = self.confirm_dialog(dialog, accepted=QDialog.DialogCode.Accepted)
        if not accepted or dialog.choice is None or self.document is not document or self.busy() or self.saving:
            self.show_photo_settings()  # the registered presets may have changed
            return
        settings, amount = dialog.settings(), dialog.amount.value()
        self.photo_settings = settings
        if dialog.protect.isEnabled():
            self.photo_protect.setChecked(dialog.protect.isChecked())
        protect = self.photo_protect.isChecked()
        self.mode_strengths["photo"] = max(1, amount)
        if self.mode == "photo":
            self.strength.setValue(max(1, amount))
        self.show_photo_settings()
        if dialog.choice == "brush":
            if self.mode != "photo":
                self.set_mode("photo")
            else:
                self.tool_changed()
            self.info(tr("「効果」の道具を選びました。かけたい範囲をなぞるか、長方形・投げ縄などで囲んでください。"))
            return
        self.tool_changed()
        self.apply_photo_effects(settings, amount, protect)

    def apply_photo_effects(self, settings, amount, protect):
        """The effects over the whole image (except the processed area when ``protect``): one undo step."""
        if not self.document or self.busy() or self.saving:
            return
        document = self.document
        self.autosave_timer.stop()
        self.finalizing = True
        self.canvas.ready = False
        self.update_controls()
        self.info(tr("質感・写真効果をかけています…"))

        def work(cancel):
            image, changed = apply_effects(document.image, settings, amount=amount,
                                           protect=document.edit_mask if protect else None, cancel=cancel)
            return changed and document.replace(image, document.edit_mask, document.original)

        def done(changed):
            if not changed:
                self.finish_editor_aux()
                self.prepare_effect()
                self.info(tr("画像は変わりませんでした（効果をかけない範囲だけだったか、変化が小さすぎました）。"))
                return
            self.finalizing = False
            self.canvas.refresh()
            self.after_edit()

        def failed(message):
            self.finish_editor_aux()
            self.error(message)
            self.prepare_effect()

        self.run_job(work, done, failed)

    # --- the list's images at once --------------------------------------------------------------

    @writes_files
    def photo_to_images(self):
        """The same effects on other images in the list, saved the usual way."""
        if self.busy() or self.saving:
            return
        from .photo_dialog import PhotoBatchDialog
        current = self.document.path if self.document is not None else None
        usable = lambda path: path != current and path in self.model.rows and not self.is_clipboard_path(path)
        targets = [("selected", tr("選択中の画像"), [path for path in self.selected_paths() if usable(path)]),
                   ("visible", tr("一覧に表示中のほかの画像"), [path for path in self.visible_paths() if usable(path)])]
        if not any(paths for _key, _title, paths in targets):
            self.info(tr("かける画像がありません。表示中の画像には「質感・写真効果…」でかけてください。"))
            return
        amount = self.strength.value() if self.mode == "photo" else self.mode_strengths.get("photo", 100)
        dialog = PhotoBatchDialog(targets, self.photo_settings, self.photo_presets(), amount,
                                  self.photo_protect.isChecked(), self.save_destination_text(), self)
        if not self.confirm_dialog(dialog, accepted=QDialog.DialogCode.Accepted) or self.busy() or self.saving:
            return
        paths, settings, amount, protect = dialog.chosen()
        paths = [path for path in paths if path in self.model.rows]
        if not paths or settings.neutral or amount == 0:
            return

        def transform(image, mask):
            protected = mask if protect and mask is not None and mask.size == image.size else None
            result, changed = apply_effects(image, settings, amount=amount, protect=protected)
            return result, mask, changed

        self.guard(lambda: self._start_batch(paths=paths, transform=transform, done_text=tr("質感・写真効果をかけました")))
