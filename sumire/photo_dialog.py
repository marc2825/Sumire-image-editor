"""「質感・写真効果」 dialog: the settings with a live preview, built-in and saved presets."""
from __future__ import annotations
from .i18n import tr

import random
from dataclasses import replace

import shiboken6
from PIL import Image
from PySide6.QtCore import QEvent, QPointF, QThreadPool, QTimer, Qt, Signal
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QGridLayout, QHBoxLayout, QInputDialog, QLabel,
    QMessageBox, QPushButton, QRadioButton, QScrollArea, QSizePolicy, QSlider, QToolButton, QVBoxLayout, QWidget,
)

from .canvas import qimage
from .icons import icon
from .photo_effects import LIMITS, NEUTRAL, PRESETS, SEED_LIMIT, PhotoSettings, blend, preset, preset_text, render
from .ui import NumberBox
from .workers import Job

TENTHS = {"sharpen_radius", "grain_size"}
PERCENT = {"detail", "gloss_level", "skin_scale", "bloom_threshold", "centre_x", "centre_y"}
PIXELS = {"separation_radius", "soft_radius", "bloom_radius", "lens_blur"}
# A setting that only matters while another effect is on: shown dimmed until then.
DEPENDS = {
    "sharpen_radius": lambda s: s.sharpness != 0, "sharpen_threshold": lambda s: s.sharpness > 0,
    "separation_radius": lambda s: s.detail != 100 or s.smoothing > 0,
    "gloss_level": lambda s: s.gloss > 0, "skin_scale": lambda s: s.skin > 0,
    "grain_size": lambda s: s.grain > 0, "grain_roughness": lambda s: s.grain > 0, "grain_color": lambda s: s.grain > 0,
    "noise_color": lambda s: s.noise > 0, "noise_shadows": lambda s: s.noise > 0,
    "soft_radius": lambda s: s.soft_focus > 0, "soft_highlights": lambda s: s.soft_focus > 0,
    "bloom_radius": lambda s: s.bloom > 0, "bloom_threshold": lambda s: s.bloom > 0,
    "lens_highlights": lambda s: s.lens_blur > 0,
    "vignette_size": lambda s: s.vignette != 0, "vignette_feather": lambda s: s.vignette != 0,
    "centre_x": lambda s: s.vignette != 0 or s.aberration != 0, "centre_y": lambda s: s.vignette != 0 or s.aberration != 0,
}
PREVIEW_SIZE = (900, 700)


def controls():
    """name: (label, what it does), in the interface language."""
    return {
        "texture": (tr("テクスチャ"), tr("細かな質感（肌のきめ・髪・布など）を強める／弱めます。大きな形や強い輪郭はほとんど変えません。")),
        "clarity": (tr("明瞭度"), tr("中くらいの大きさの明暗の差（立体感）を強める／弱めます。輪郭に明るい縁や暗い縁が出にくいように抑えています。")),
        "sharpness": (tr("シャープネス"), tr("輪郭のくっきりさ。マイナスにすると、くっきりしすぎた輪郭を和らげます。")),
        "sharpen_radius": (tr("半径"), tr("シャープネスをかける輪郭の太さ（px）。")),
        "sharpen_threshold": (tr("しきい値"), tr("これより小さい明るさの差（ノイズなど）は強めません。")),
        "separation_radius": (tr("分離の半径"), tr("これより細かいものを「細部」、大きいものを「なめらかな部分」として分けます（px）。")),
        "detail": (tr("細部の強さ"), tr("分けた細部だけを強める／弱めます。100%で変化なし。")),
        "smoothing": (tr("色むらの平滑化"), tr("なめらかな部分の色むら・明るさのむらを均します。輪郭は保ちます。")),
        "gloss": (tr("光沢の抑制"), tr("髪や肌などの強いつや（白く浮いた明るさ）を、周りの色へなじませます。目の光のような小さな光は残します。")),
        "gloss_level": (tr("対象の明るさ"), tr("これより明るい部分の光沢を抑えます。")),
        "skin": (tr("肌の質感"), tr("なめらかすぎる部分に、細かなきめとわずかな色むらを加えます。実在の肌を写すものではありません。ブラシで肌に使うのがおすすめです。")),
        "skin_scale": (tr("きめの大きさ"), tr("加えるきめの大きさ。")),
        "grain": (tr("フィルムグレイン"), tr("フィルムのような粒状感を加えます。中間の明るさで最も目立ちます。")),
        "grain_size": (tr("粒の大きさ"), tr("粒の大きさ（px）。")),
        "grain_roughness": (tr("粗さ"), tr("粒のかたまりやすさ。上げると、大小の粒が混ざった粗い粒状感になります。")),
        "grain_color": (tr("色の粒"), tr("0で白黒の粒。上げると色の粒が混ざります。")),
        "noise": (tr("センサーノイズ"), tr("デジタルカメラやスマートフォンのようなノイズ。暗い部分ほど強く出ます。")),
        "noise_color": (tr("色ノイズ"), tr("色の付いたノイズの強さ。明るさのノイズより粗く出ます。")),
        "noise_shadows": (tr("暗部の強さ"), tr("暗い部分のノイズの強さ。")),
        "soft_focus": (tr("ソフトフォーカス"), tr("輪郭を保ったまま、光をやわらかくにじませます。")),
        "soft_radius": (tr("半径"), tr("にじみの広がり（px）。")),
        "soft_highlights": (tr("ハイライトのにじみ"), tr("上げると、明るい部分だけがにじみ、暗い部分はくっきり保たれます。")),
        "bloom": (tr("ブルーム"), tr("明るい部分から周りへ光があふれます。画像が暗くなることはありません。")),
        "bloom_radius": (tr("半径"), tr("光の広がり（px）。")),
        "bloom_threshold": (tr("しきい値"), tr("これより明るい部分が光ります。")),
        "lens_blur": (tr("レンズぼけ"), tr("ピントの外れたぼけ（半径、px）。明るい点は大きな光の玉になります。背景などにブラシで使います。")),
        "lens_highlights": (tr("光の玉"), tr("明るい点の広がりの強さ。")),
        "softening": (tr("解像感を下げる"), tr("縮小して元の大きさへ戻したように、細部をやわらげます。画像の寸法は変わりません。")),
        "vignette": (tr("周辺減光"), tr("四隅を暗くします（マイナスで明るく）。")),
        "vignette_size": (tr("範囲"), tr("上げると、中央の近くまでかかります。")),
        "vignette_feather": (tr("滑らかさ"), tr("明るさが変わっていく幅。")),
        "aberration": (tr("色収差"), tr("四隅ほど赤と青がずれる、レンズの色のにじみ。プラスとマイナスで、ずれる向きが逆になります。")),
        "centre_x": (tr("中心（横）"), tr("周辺減光と色収差の中心。画像の幅に対する%。")),
        "centre_y": (tr("中心（縦）"), tr("周辺減光と色収差の中心。画像の高さに対する%。")),
    }


def sections():
    return (
        (tr("質感"), ("texture", "clarity", "sharpness", "sharpen_radius", "sharpen_threshold")),
        (tr("周波数分離"), ("separation_radius", "detail", "smoothing")),
        (tr("光沢・肌"), ("gloss", "gloss_level", "skin", "skin_scale")),
        (tr("ノイズ・粒状感"), ("grain", "grain_size", "grain_roughness", "grain_color", "noise", "noise_color", "noise_shadows")),
        (tr("レンズ"), ("soft_focus", "soft_radius", "soft_highlights", "bloom", "bloom_radius", "bloom_threshold",
                       "lens_blur", "lens_highlights", "softening")),
        (tr("周辺減光・色収差"), ("vignette", "vignette_size", "vignette_feather", "aberration", "centre_x", "centre_y")),
    )


def effect_names(settings):
    """The effects that are on, by name, in the order they are applied."""
    labels = controls()
    return [tr("周波数分離") if name == "frequency" else labels[name][0] for name in settings.effects()]


def describe(settings, user_presets=None):
    """A short name for the settings: the preset they match, or how many effects are on."""
    name = matching_preset(settings, user_presets)
    if name is not None:
        return preset_text(name[1])[0] if name[0] == "builtin" else name[1]
    count = len(settings.effects())
    return tr("なし") if not count else tr("カスタム（{count}種類）").format(count=count)


def matching_preset(settings, user_presets=None):
    if settings.neutral:
        return None
    for name in PRESETS:
        if preset(name, settings) == settings:
            return "builtin", name
    for name, values in (user_presets or {}).items():
        if PhotoSettings.from_dict(values, replace(NEUTRAL, seed=settings.seed)) == settings:
            return "user", name
    return None


class TenthsBox(QDoubleSpinBox):
    """A number field for values in tenths, with the same keyboard behaviour as ``NumberBox``."""

    def event(self, event):
        if (event.type() == QEvent.Type.ShortcutOverride and not event.modifiers()
                & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier)):
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.setValue(self.value())
            self.clearFocus()
            return
        super().keyPressEvent(event)
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.selectAll()


class PreviewLabel(QLabel):
    """The preview: a click picks the place to show at 100 %, a drag moves it while at 100 %."""
    picked = Signal(QPointF)
    dragged = Signal(QPointF)

    def __init__(self):
        super().__init__()
        self.press = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.press = event.position()
            self.moved = False

    def mouseMoveEvent(self, event):
        if self.press is not None:
            delta = event.position() - self.press
            if self.moved or abs(delta.x()) + abs(delta.y()) > 3:
                self.moved = True
                self.press = event.position()
                self.dragged.emit(delta)

    def mouseReleaseEvent(self, event):
        if self.press is not None and not self.moved and event.button() == Qt.MouseButton.LeftButton:
            self.picked.emit(event.position())
        self.press = None


class PhotoEffectsDialog(QDialog):
    """Choose the effects with a preview. ``choice`` afterwards is "image" (the whole image) or
    "brush" (paint them where wanted with the 「効果」 tool).

    ``image`` is the shown image (not changed here); ``mask`` its processed area (the mosaic and
    the like), which can be left out. ``user_presets`` and ``store_presets(dict) -> bool`` are
    the presets saved in the settings."""

    def __init__(self, image, settings, *, mask=None, amount=100, protect=True, user_presets=None, store_presets=None,
                 brush=False, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("質感・写真効果"))
        self.image = image
        self.mask = mask if mask is not None and mask.getbbox() is not None else None
        self.user_presets = dict(user_presets or {})
        self.store_presets = store_presets
        self.choice = None
        self.seed = settings.seed
        self.generation = 0
        self.job = None
        self.view = "fit"
        self.focus = QPointF(image.width / 2, image.height / 2)
        self.shown = None
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        available = self.screen().availableGeometry()
        self.resize(min(1240, available.width() - 40), min(820, available.height() - 64))
        self.setSizeGripEnabled(True)
        self.small = image.copy()
        self.small.thumbnail(PREVIEW_SIZE, Image.Resampling.LANCZOS)
        self.scale = self.small.width / image.width
        self.small_mask = self.mask.resize(self.small.size, Image.Resampling.BILINEAR) if self.mask is not None else None
        layout = QVBoxLayout(self)
        body = QHBoxLayout()
        body.setSpacing(16)
        layout.addLayout(body, 1)
        page = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(page)
        scroll.setMinimumWidth(430)
        body.addWidget(scroll, 4)
        self.build_controls(page)
        body.addLayout(self.build_preview(), 5)
        options = QHBoxLayout()
        options.setSpacing(10)
        options.addWidget(QLabel(tr("適用量")))
        self.amount = QSlider(Qt.Orientation.Horizontal)
        self.amount.setRange(0, 100)
        self.amount.setValue(amount)
        self.amount.setAccessibleName(tr("適用量"))
        self.amount.setToolTip(tr("効果をかける強さ。下げると、元の画像と混ぜます。"))
        self.amount_box = NumberBox()
        self.amount_box.setRange(0, 100)
        self.amount_box.setSuffix("%")
        self.amount_box.setValue(amount)
        self.amount_box.setAccessibleName(tr("適用量（数値）"))
        self.amount_box.setButtonSymbols(NumberBox.ButtonSymbols.NoButtons)
        self.amount_box.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.amount_box.setFixedWidth(72)
        self.amount.valueChanged.connect(self.amount_box.setValue)
        self.amount_box.valueChanged.connect(self.amount.setValue)
        self.amount.valueChanged.connect(self.schedule_preview)
        options.addWidget(self.amount, 1)
        options.addWidget(self.amount_box)
        self.protect = QCheckBox(tr("加工した範囲（モザイクなど）にはかけない"))
        self.protect.setChecked(protect)
        self.protect.setToolTip(tr("モザイク・ぼかし・塗りつぶし・ペンなどで加工した範囲（「マスク」で表示される範囲）は、そのまま残します。")
                                if self.mask is not None else tr("この画像には、加工した範囲がありません。"))
        self.protect.setEnabled(self.mask is not None)
        self.protect.toggled.connect(self.schedule_preview)
        options.addSpacing(12)
        options.addWidget(self.protect)
        layout.addLayout(options)
        note = QLabel(tr("※ 適用後も「元に戻す」で取り消せます。寸法と透明度は変わりません。"
                         "「全体」は縮小した表示です。細かな粒やきめは「等倍」で確かめてください。"))
        note.setObjectName("faint")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton(tr("キャンセル"))
        cancel.clicked.connect(self.reject)
        self.brush_button = QPushButton(tr("ブラシで部分的にかける"))
        self.brush_button.setToolTip(tr("この設定を「効果」の道具に入れます。なぞった範囲や、長方形・投げ縄などで囲んだ範囲にかけます。"))
        self.brush_button.clicked.connect(lambda: self.finish("brush"))
        self.image_button = QPushButton(tr("画像全体にかける"))
        self.image_button.clicked.connect(lambda: self.finish("image"))
        primary = self.brush_button if brush else self.image_button
        primary.setObjectName("primary")
        primary.setDefault(True)
        for button in (cancel, self.brush_button, self.image_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.preview_timer = QTimer(self)
        self.preview_timer.setSingleShot(True)
        self.preview_timer.setInterval(120)
        self.preview_timer.timeout.connect(self.start_preview)
        self.history = [settings]
        self.history_index = 0
        self.restoring = False
        self.history_timer = QTimer(self)
        self.history_timer.setSingleShot(True)
        self.history_timer.timeout.connect(self.record)
        for keys, step in ((QKeySequence.StandardKey.Undo, -1), (QKeySequence.StandardKey.Redo, 1), ("Ctrl+Y", 1)):
            QShortcut(QKeySequence(keys), self, activated=lambda value=step: self.step(value))
        self.set_settings(settings)
        self.update_buttons()

    # --- controls ---------------------------------------------------------------------------------------

    def build_controls(self, page):
        outer = QVBoxLayout(page)
        outer.setSpacing(8)
        presets = QHBoxLayout()
        presets.setSpacing(6)
        self.preset_combo = QComboBox()
        self.preset_combo.setAccessibleName(tr("プリセット"))
        self.preset_combo.setToolTip(tr("効果の組み合わせを選びます。選んだ後も、各効果を調整できます。"))
        self.preset_combo.activated.connect(self.preset_chosen)
        presets.addWidget(self.preset_combo, 1)
        self.preset_save = QPushButton(tr("登録…"))
        self.preset_save.setToolTip(tr("今の設定に名前を付けて登録します。ほかの画像や、一覧の画像にまとめてかけるときに選べます。"))
        self.preset_save.clicked.connect(self.save_preset)
        self.preset_delete = QPushButton(tr("削除"))
        self.preset_delete.setToolTip(tr("選んでいる登録済みのプリセットを削除します（組み込みのものは削除できません）。"))
        self.preset_delete.clicked.connect(self.delete_preset)
        presets.addWidget(self.preset_save)
        presets.addWidget(self.preset_delete)
        outer.addLayout(presets)
        history = QHBoxLayout()
        history.setSpacing(6)
        self.undo_button = QPushButton(tr("元に戻す"))
        self.undo_button.setIcon(icon("undo"))
        self.undo_button.setToolTip(tr("一つ前の設定に戻す · Ctrl+Z"))
        self.undo_button.clicked.connect(lambda: self.step(-1))
        self.redo_button = QPushButton(tr("やり直す"))
        self.redo_button.setIcon(icon("redo"))
        self.redo_button.setToolTip(tr("戻した設定をやり直す · Ctrl+Shift+Z / Ctrl+Y"))
        self.redo_button.clicked.connect(lambda: self.step(1))
        reset = QPushButton(tr("すべて初期値に戻す"))
        reset.clicked.connect(lambda: self.set_settings(replace(NEUTRAL, seed=self.seed), record=True))
        history.addWidget(self.undo_button)
        history.addWidget(self.redo_button)
        history.addStretch(1)
        history.addWidget(reset)
        outer.addLayout(history)
        texts = controls()
        self.sliders = {}
        self.rows = {}
        self.section_toggles = []
        for title, names in sections():
            header = QHBoxLayout()
            toggle = QToolButton()
            toggle.setObjectName("disclosure")
            toggle.setText(title)
            toggle.setCheckable(True)
            toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            toggle.setCursor(Qt.CursorShape.PointingHandCursor)
            header.addWidget(toggle)
            header.addStretch(1)
            reset_section = QToolButton()
            reset_section.setProperty("variant", "ghost")
            reset_section.setText(tr("初期値"))
            reset_section.setToolTip(tr("「{title}」の値を初期値に戻します。").format(title=title))
            reset_section.setCursor(Qt.CursorShape.PointingHandCursor)
            reset_section.clicked.connect(lambda _checked=False, group=names: self.reset_names(group))
            header.addWidget(reset_section)
            outer.addLayout(header)
            content = QWidget()
            grid = QGridLayout(content)
            grid.setContentsMargins(0, 2, 0, 6)
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(4)
            grid.setColumnMinimumWidth(0, 118)
            grid.setColumnStretch(1, 1)
            for row, name in enumerate(names):
                label, tip = texts[name]
                self.add_row(grid, row, name, label, tip, indented=name in DEPENDS)
            content.setVisible(False)
            toggle.toggled.connect(lambda shown, widget=content, button=toggle: self.show_section(widget, button, shown))
            self.show_section(content, toggle, False)
            outer.addWidget(content)
            self.section_toggles.append((toggle, content, names))
        seed_row = QHBoxLayout()
        self.seed_label = QLabel()
        self.seed_label.setObjectName("faint")
        seed_row.addWidget(self.seed_label, 1)
        self.seed_button = QPushButton(tr("粒の模様を変える"))
        self.seed_button.setToolTip(tr("ノイズ・粒状感・肌の質感の模様を別のものにします。同じ模様なら、何度かけても同じ結果になります。"))
        self.seed_button.clicked.connect(self.new_seed)
        seed_row.addWidget(self.seed_button)
        outer.addLayout(seed_row)
        hint = QLabel(tr("ハイライト・シャドウ・白レベル・黒レベルは「色調の調整」にあります。"))
        hint.setObjectName("faint")
        hint.setWordWrap(True)
        outer.addWidget(hint)
        outer.addStretch(1)

    def add_row(self, grid, row, name, label, tip, indented):
        low, high, neutral = LIMITS[name]
        name_label = QLabel(("    " if indented else "") + label)
        name_label.setToolTip(tip)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(low, high)
        slider.setValue(neutral)
        slider.setAccessibleName(label)
        slider.setToolTip(tip + tr("。ダブルクリックで初期値"))
        slider.mouseDoubleClickEvent = lambda event, field=slider, home=neutral: field.setValue(home)
        if name in TENTHS:
            box = TenthsBox()
            box.setDecimals(1)
            box.setSingleStep(0.1)
            box.setRange(low / 10, high / 10)
            box.setValue(neutral / 10)
            box.setSuffix(" px")
            box.valueChanged.connect(lambda value, field=slider: field.setValue(round(value * 10)))
            slider.valueChanged.connect(lambda value, field=box: (field.blockSignals(True), field.setValue(value / 10), field.blockSignals(False)))
        else:
            box = NumberBox()
            box.setRange(low, high)
            box.setValue(neutral)
            box.setSuffix("%" if name in PERCENT else " px" if name in PIXELS else "")
            box.valueChanged.connect(slider.setValue)
            slider.valueChanged.connect(lambda value, field=box: (field.blockSignals(True), field.setValue(value), field.blockSignals(False)))
        box.setKeyboardTracking(False)
        box.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
        box.setAlignment(Qt.AlignmentFlag.AlignRight)
        box.setFixedWidth(72)
        box.setAccessibleName(tr("{label}（数値）").format(label=label))
        slider.valueChanged.connect(self.changed)
        grid.addWidget(name_label, row, 0)
        grid.addWidget(slider, row, 1)
        grid.addWidget(box, row, 2)
        self.sliders[name] = slider
        self.rows[name] = (name_label, slider, box)

    def show_section(self, content, toggle, shown):
        content.setVisible(shown)
        toggle.setChecked(shown)
        toggle.setIcon(icon("chevron_down" if shown else "chevron_right", "text_muted"))

    def settings(self):
        return PhotoSettings(**{name: slider.value() for name, slider in self.sliders.items()}, seed=self.seed)

    def set_settings(self, settings, *, record=False):
        self.restoring = True
        self.seed = settings.seed
        for name, slider in self.sliders.items():
            slider.setValue(getattr(settings, name))
        self.restoring = False
        # Open the groups that have something on (and the first one when nothing is on yet).
        for index, (toggle, content, names) in enumerate(self.section_toggles):
            on = any(getattr(settings, name) != LIMITS[name][2] for name in names)
            if on or (index == 0 and settings.neutral):
                self.show_section(content, toggle, True)
        self.changed(record=record)

    def reset_names(self, names):
        current = self.settings()
        self.set_settings(replace(current, **{name: LIMITS[name][2] for name in names}), record=True)

    def changed(self, *_args, record=None):
        if self.restoring:
            return
        settings = self.settings()
        for name, check in DEPENDS.items():
            on = check(settings)
            for widget in self.rows[name]:
                widget.setEnabled(on)
        self.seed_label.setText(tr("粒の模様：{seed}").format(seed=self.seed))
        noisy = settings.grain > 0 or settings.noise > 0 or settings.skin > 0
        self.seed_button.setEnabled(noisy)
        self.show_matching_preset(settings)
        if record:
            self.history_timer.stop()
            self.record()
        elif hasattr(self, "history"):
            self.history_timer.start(350)
        self.update_buttons()
        self.schedule_preview()

    def update_buttons(self):
        if not hasattr(self, "image_button"):
            return
        settings = self.settings()
        self.image_button.setEnabled(not settings.neutral)
        self.brush_button.setEnabled(not settings.neutral)
        self.undo_button.setEnabled(self.history_index > 0 or self.history_timer.isActive())
        self.redo_button.setEnabled(self.history_index < len(self.history) - 1)

    def new_seed(self):
        self.seed = random.Random().randrange(1, SEED_LIMIT)
        self.changed(record=True)

    # --- history inside the dialog ---------------------------------------------------------------------------

    def record(self):
        settings = self.settings()
        if settings != self.history[self.history_index]:
            del self.history[self.history_index + 1:]
            self.history.append(settings)
            self.history_index += 1
        self.update_buttons()

    def step(self, direction):
        if self.history_timer.isActive():
            self.history_timer.stop()
            self.record()
        index = self.history_index + direction
        if not 0 <= index < len(self.history):
            return
        self.history_index = index
        self.set_settings(self.history[index])
        self.history_timer.stop()
        self.update_buttons()

    # --- presets ---------------------------------------------------------------------------------------------

    def fill_presets(self, current=None):
        combo = self.preset_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(tr("プリセットを選ぶ…"), None)
        for name in PRESETS:
            label, tip = preset_text(name)
            combo.addItem(label, ("builtin", name))
            combo.setItemData(combo.count() - 1, tip, Qt.ItemDataRole.ToolTipRole)
        if self.user_presets:
            combo.insertSeparator(combo.count())
            for name in sorted(self.user_presets):
                combo.addItem(name, ("user", name))
        # (findData compares Python tuples by identity, not by value.)
        index = next((number for number in range(combo.count()) if combo.itemData(number) == current), 0) if current else 0
        combo.setCurrentIndex(index)
        combo.blockSignals(False)
        self.preset_delete.setEnabled(current is not None and current[0] == "user")

    def show_matching_preset(self, settings):
        self.fill_presets(matching_preset(settings, self.user_presets))

    def preset_chosen(self, index):
        key = self.preset_combo.itemData(index)
        if key is None:
            return
        kind, name = key
        current = self.settings()
        chosen = preset(name, current) if kind == "builtin" else \
            PhotoSettings.from_dict(self.user_presets[name], replace(NEUTRAL, seed=current.seed))
        self.set_settings(chosen, record=True)

    def save_preset(self):
        settings = self.settings()
        current = matching_preset(settings, self.user_presets)
        suggested = current[1] if current is not None and current[0] == "user" else ""
        name, accepted = QInputDialog.getText(self, tr("質感・写真効果のプリセットを登録"), tr("名前（60文字以内）"), text=suggested)
        name = name.strip()
        if not accepted or not name:
            return
        if len(name) > 60:
            self.error.setText(tr("プリセット名は60文字以内で入力してください。"))
            return
        if name in PRESETS or name in {preset_text(key)[0] for key in PRESETS}:
            self.error.setText(tr("組み込みのプリセットと同じ名前は使えません。"))
            return
        if name in self.user_presets and QMessageBox.question(
                self, tr("プリセットを更新"), tr("「{name}」の設定を置き換えますか？").format(name=name)) != QMessageBox.StandardButton.Yes:
            return
        values = {**self.user_presets, name: settings.to_dict()}
        if self.store_presets is not None and not self.store_presets(values):
            self.error.setText(tr("設定を保存できません。設定の保存先を確認してください。"))
            return
        self.user_presets = values
        self.error.setText("")
        self.show_matching_preset(settings)

    def delete_preset(self):
        key = self.preset_combo.currentData()
        if key is None or key[0] != "user" or key[1] not in self.user_presets:
            return
        name = key[1]
        if QMessageBox.question(self, tr("プリセットを削除"), tr("「{name}」を削除しますか？").format(name=name)) != QMessageBox.StandardButton.Yes:
            return
        values = {key: value for key, value in self.user_presets.items() if key != name}
        if self.store_presets is not None and not self.store_presets(values):
            self.error.setText(tr("設定を保存できません。設定の保存先を確認してください。"))
            return
        self.user_presets = values
        self.show_matching_preset(self.settings())

    # --- preview ---------------------------------------------------------------------------------------------

    def build_preview(self):
        side = QVBoxLayout()
        side.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(QLabel(tr("プレビュー")))
        row.addStretch(1)
        self.view_group = QButtonGroup(self)
        self.view_buttons = {}
        for key, text, tip in (("fit", tr("全体"), tr("画像全体を縮小して表示します。")),
                               ("actual", tr("等倍"), tr("実際の画素（100%）で表示します。プレビューをドラッグすると場所を動かせます。"))):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setToolTip(tip)
            button.clicked.connect(lambda _checked=False, value=key: self.set_view(value))
            self.view_group.addButton(button)
            self.view_buttons[key] = button
            row.addWidget(button)
        self.view_buttons["fit"].setChecked(True)
        self.compare_button = QPushButton(tr("比較"))
        self.compare_button.setIcon(icon("compare"))
        self.compare_button.setToolTip(tr("押している間、かける前の画像を表示します。"))
        self.compare_button.pressed.connect(self.show_shown)
        self.compare_button.released.connect(self.show_shown)
        row.addWidget(self.compare_button)
        side.addLayout(row)
        self.preview = PreviewLabel()
        self.preview.setObjectName("editPreview")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(260, 200)
        self.preview.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.preview.setAccessibleName(tr("適用後のプレビュー"))
        self.preview.picked.connect(self.preview_picked)
        self.preview.dragged.connect(self.preview_dragged)
        side.addWidget(self.preview, 1)
        self.status = QLabel()
        self.status.setObjectName("faint")
        self.status.setWordWrap(True)
        side.addWidget(self.status)
        return side

    def set_view(self, view):
        self.view = view
        self.view_buttons[view].setChecked(True)
        self.start_preview()

    def actual_box(self):
        width = max(1, min(self.image.width, self.preview.width() - 8))
        height = max(1, min(self.image.height, self.preview.height() - 8))
        x0 = round(min(max(self.focus.x() - width / 2, 0), self.image.width - width))
        y0 = round(min(max(self.focus.y() - height / 2, 0), self.image.height - height))
        return x0, y0, x0 + width, y0 + height

    def preview_picked(self, point):
        """A click on the reduced view shows that place at 100 %."""
        if self.view == "fit" and self.shown is not None:
            result = self.shown[0]
            scale = min((self.preview.width() - 8) / result.width, (self.preview.height() - 8) / result.height, 1.0)
            left = (self.preview.width() - result.width * scale) / 2
            top = (self.preview.height() - result.height * scale) / 2
            x, y = (point.x() - left) / scale / self.scale, (point.y() - top) / scale / self.scale
            if 0 <= x < self.image.width and 0 <= y < self.image.height:
                self.focus = QPointF(x, y)
                self.set_view("actual")

    def preview_dragged(self, delta):
        if self.view == "actual":
            self.focus = QPointF(min(max(self.focus.x() - delta.x(), 0), self.image.width),
                                 min(max(self.focus.y() - delta.y(), 0), self.image.height))
            self.schedule_preview()

    def schedule_preview(self, *_args):
        if hasattr(self, "preview_timer"):
            self.preview_timer.start()

    def start_preview(self):
        if not hasattr(self, "amount"):
            return
        self.generation += 1
        generation = self.generation
        if self.job is not None:
            self.job.cancel.set()
        settings, amount, protect = self.settings(), self.amount.value(), self.protect.isChecked()
        if self.view == "fit":
            source, region, scale, mask = self.small, None, self.scale, self.small_mask
        else:
            region = self.actual_box()
            source, scale = self.image, 1.0
            mask = self.mask.crop(region) if self.mask is not None else None

        def work(cancel):
            base = source if region is None else source.crop(region)
            result = render(source, settings, region=region, scale=scale, cancel=cancel)
            return blend(base, result, amount=amount, protect=mask if protect else None), base

        job = self.job = Job(work)
        job.signals.done.connect(lambda result: self.show_preview(generation, *result))
        job.signals.failed.connect(lambda message: self.preview_failed(generation, message))
        self.status.setText(tr("プレビューを計算中…"))
        self.pool.start(job)

    def show_preview(self, generation, result, base):
        # A result for older settings, or one that arrives after the dialog was deleted without done().
        if generation != self.generation or not shiboken6.isValid(self.preview):
            return
        self.shown = (result, base)
        self.status.setText(tr("等倍（100%）：ドラッグで場所を動かせます。") if self.view == "actual"
                            else tr("縮小表示（{percent}%）：クリックした場所を等倍で表示します。").format(percent=max(1, round(self.scale * 100))))
        self.show_shown()

    def preview_failed(self, generation, message):
        if generation == self.generation and shiboken6.isValid(self.status):
            self.status.setText(message)

    def show_shown(self):
        if self.shown is None:
            return
        result, base = self.shown
        picture = QPixmap.fromImage(qimage(base if self.compare_button.isDown() else result))
        width, height = max(1, self.preview.width() - 8), max(1, self.preview.height() - 8)
        if self.view == "fit" and (picture.width() > width or picture.height() > height):
            # Reduced to fit, never enlarged (a click maps back to the image the same way).
            picture = picture.scaled(width, height, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self.preview.setPixmap(picture)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "preview_timer"):
            self.show_shown() if self.view == "fit" else self.schedule_preview()

    # --- result ----------------------------------------------------------------------------------------------

    def finish(self, choice):
        if self.settings().neutral:
            return
        self.choice = choice
        self.accept()

    def done(self, result):
        self.generation += 1
        if self.job is not None:
            self.job.cancel.set()
        self.preview_timer.stop()
        self.history_timer.stop()
        self.pool.waitForDone()
        super().done(result)


class PhotoBatchDialog(QDialog):
    """「質感・写真効果をまとめてかける」: which images, which settings and how strongly.

    ``targets`` is [(key, title, paths)]; ``settings`` the current settings (offered first when
    something is on); ``save_text`` says where the images are saved."""

    def __init__(self, targets, settings, user_presets, amount, protect, save_text, parent=None):
        super().__init__(parent)
        from .output_dialogs import dialog_buttons, faint
        self.setWindowTitle(tr("質感・写真効果をまとめてかける"))
        self.setMinimumWidth(520)
        self.current = settings
        self.user_presets = dict(user_presets or {})
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        intro = QLabel(tr("選んだ画像に同じ効果をかけて保存します。表示中の画像は含みません"
                          "（表示中の画像には「質感・写真効果…」でかけます）。"))
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QGridLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)
        form.setColumnStretch(1, 1)
        self.target_group = QButtonGroup(self)
        target_box = QVBoxLayout()
        self.targets = {}
        for key, title, paths in targets:
            button = QRadioButton(tr("{title}（{count}枚）").format(title=title, count=len(paths)))
            button.setEnabled(bool(paths))
            self.target_group.addButton(button)
            self.targets[key] = (button, paths)
            target_box.addWidget(button)
        first = next((button for button, paths in self.targets.values() if paths), None)
        if first is not None:
            first.setChecked(True)
        form.addWidget(QLabel(tr("かける先")), 0, 0, Qt.AlignmentFlag.AlignTop)
        form.addLayout(target_box, 0, 1)
        self.choice = QComboBox()
        self.choice.setAccessibleName(tr("かける効果"))
        if not settings.neutral:
            self.choice.addItem(tr("今の設定（{name}）").format(name=describe(settings, self.user_presets)), ("current", ""))
        for name in PRESETS:
            label, tip = preset_text(name)
            self.choice.addItem(label, ("builtin", name))
            self.choice.setItemData(self.choice.count() - 1, tip, Qt.ItemDataRole.ToolTipRole)
        for name in sorted(self.user_presets):
            self.choice.addItem(name, ("user", name))
        form.addWidget(QLabel(tr("効果")), 1, 0)
        form.addWidget(self.choice, 1, 1)
        amount_row = QHBoxLayout()
        self.amount = QSlider(Qt.Orientation.Horizontal)
        self.amount.setRange(1, 100)
        self.amount.setValue(max(1, amount))
        self.amount.setAccessibleName(tr("適用量"))
        self.amount_box = NumberBox()
        self.amount_box.setRange(1, 100)
        self.amount_box.setSuffix("%")
        self.amount_box.setValue(self.amount.value())
        self.amount_box.setAccessibleName(tr("適用量（数値）"))
        self.amount_box.setButtonSymbols(NumberBox.ButtonSymbols.NoButtons)
        self.amount_box.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.amount_box.setFixedWidth(72)
        self.amount.valueChanged.connect(self.amount_box.setValue)
        self.amount_box.valueChanged.connect(self.amount.setValue)
        amount_row.addWidget(self.amount, 1)
        amount_row.addWidget(self.amount_box)
        form.addWidget(QLabel(tr("適用量")), 2, 0)
        form.addLayout(amount_row, 2, 1)
        layout.addLayout(form)
        self.protect = QCheckBox(tr("加工した範囲（モザイクなど）にはかけない"))
        self.protect.setChecked(protect)
        self.protect.setToolTip(tr("それぞれの画像で、Sumīreで加工して保存した範囲（「マスク」の範囲）はそのまま残します。"))
        layout.addWidget(self.protect)
        layout.addWidget(faint(tr("粒やノイズの模様は、設定の「粒の模様」で決まります。同じ寸法の画像には同じ模様がつきます。")))
        layout.addWidget(faint(save_text))
        buttons, self.ok = dialog_buttons(self, tr("かけて保存する"))
        self.ok.setEnabled(first is not None)
        layout.addWidget(buttons)

    def settings(self):
        kind, name = self.choice.currentData()
        if kind == "builtin":
            return preset(name, self.current)
        if kind == "user":
            return PhotoSettings.from_dict(self.user_presets[name], replace(NEUTRAL, seed=self.current.seed))
        return self.current

    def chosen(self):
        """(paths, settings, amount, protect)."""
        paths = next((paths for button, paths in self.targets.values() if button.isChecked()), [])
        return list(paths), self.settings(), self.amount.value(), self.protect.isChecked()
