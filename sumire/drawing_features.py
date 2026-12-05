"""The pen (ペン) and decorations (デコ): their settings in the tools panel and what they write.

A pen line is written into the image as one undoable edit when the pen is lifted. A decoration is
placed like a text (``text_tool``): written as one edit, then moved, resized, rotated or removed
through its box. Like a stamp, the panel's shape, colour, size and glow are for the next one; a
decoration already placed keeps its own.
"""
from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QSizePolicy, QSlider, QToolButton, QVBoxLayout, QWidget

from .archive_features import writes_files
from .decorations import MAX_SIZE as DECO_MAX, MIN_SIZE as DECO_MIN, ColorRow, ShapeGrid
from .i18n import tr
from .pen import MAX_STEADY, MAX_WIDTH, MIN_WIDTH, NIB_TIPS, NIBS, apply_layer, stroke_layer
from .ui import ValueLabel, slider_with_box


class DrawingFeatures:
    # --- the panels ---------------------------------------------------------------------------------

    def _heading(self, label, box):
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(label, 1)
        row.addWidget(box)
        return row

    def _build_pen_panel(self):
        panel = self.pen_panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.pen_color = ColorRow(tr("ペンの色"))
        self.pen_color.set_color(self.pen_style.color)
        self.pen_color.picked.connect(lambda color: self.set_pen_style(color=color))
        layout.addWidget(self.pen_color)
        self.pen_width_label = ValueLabel()
        self.pen_width_label.set_parts(tr("太さ"), "")
        self.pen_width = QSlider(Qt.Orientation.Horizontal)
        self.pen_width.setRange(MIN_WIDTH, MAX_WIDTH)
        self.pen_width.setValue(self.pen_style.width)
        self.pen_width.setAccessibleName(tr("ペンの太さ"))
        self.pen_width.setToolTip(tr("線の太さ（元画像のpx） · [ / ]"))
        self.pen_width.valueChanged.connect(lambda value: self.set_pen_style(width=value))
        self.pen_width_box = slider_with_box(self.pen_width, " px", tr("ペンの太さ（数値）"))
        layout.addLayout(self._heading(self.pen_width_label, self.pen_width_box))
        layout.addWidget(self.pen_width)
        nib_label = ValueLabel()
        nib_label.set_parts(tr("線の質"), "")
        layout.addWidget(nib_label)
        segmented = QFrame()
        segmented.setObjectName("segmented")
        nibs = QHBoxLayout(segmented)
        nibs.setContentsMargins(3, 3, 3, 3)
        nibs.setSpacing(2)
        self.pen_nib_buttons = {}
        for value, name in NIBS.items():
            button = QToolButton()
            button.setObjectName("segment")
            button.setText(name)
            button.setCheckable(True)
            button.setChecked(value == self.pen_style.nib)
            button.setToolTip(NIB_TIPS[value])
            button.setAccessibleName(tr("線の質：{name}").format(name=name))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.clicked.connect(lambda *_args, nib=value: self.set_pen_style(nib=nib))
            nibs.addWidget(button)
            self.pen_nib_buttons[value] = button
        layout.addWidget(segmented)
        self.pen_steady_label = ValueLabel()
        self.pen_steady_label.set_parts(tr("手ぶれ補正"), "")
        self.pen_steady = QSlider(Qt.Orientation.Horizontal)
        self.pen_steady.setRange(0, MAX_STEADY)
        self.pen_steady.setPageStep(1)
        self.pen_steady.setValue(self.pen_style.steady)
        tip = tr("手の震えをならして、なめらかな線にします。0で補正なし、大きいほど強くなります（線が少し遅れてついてきます）。")
        self.pen_steady.setToolTip(tip)
        self.pen_steady_label.setToolTip(tip)
        self.pen_steady.setAccessibleName(tr("手ぶれ補正"))
        self.pen_steady.valueChanged.connect(lambda value: self.set_pen_style(steady=value))
        self.pen_steady_box = slider_with_box(self.pen_steady, "", tr("手ぶれ補正（数値）"))
        layout.addLayout(self._heading(self.pen_steady_label, self.pen_steady_box))
        layout.addWidget(self.pen_steady)
        panel.hide()
        return panel

    def _build_deco_panel(self):
        panel = self.deco_panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        shape_label = ValueLabel()
        shape_label.set_parts(tr("デコの形"), "")
        layout.addWidget(shape_label)
        self.deco_shapes = ShapeGrid()
        self.deco_shapes.set_shape(self.deco_style.shape)
        self.deco_shapes.chosen.connect(lambda shape: self.set_deco_style(shape=shape))
        layout.addWidget(self.deco_shapes)
        self.deco_color = ColorRow(tr("デコの色"))
        self.deco_color.set_color(self.deco_style.color)
        self.deco_color.picked.connect(lambda color: self.set_deco_style(color=color))
        layout.addWidget(self.deco_color)
        self.deco_size_label = ValueLabel()
        self.deco_size_label.set_parts(tr("大きさ"), "")
        self.deco_size = QSlider(Qt.Orientation.Horizontal)
        self.deco_size.setRange(DECO_MIN, DECO_MAX)
        self.deco_size.setValue(self.deco_style.size)
        self.deco_size.setAccessibleName(tr("デコの大きさ"))
        self.deco_size.setToolTip(tr("デコの大きさ（元画像のpx） · [ / ]"))
        self.deco_size.valueChanged.connect(lambda value: self.set_deco_style(size=value))
        self.deco_size_box = slider_with_box(self.deco_size, " px", tr("デコの大きさ（数値）"))
        layout.addLayout(self._heading(self.deco_size_label, self.deco_size_box))
        layout.addWidget(self.deco_size)
        self.deco_glow = QPushButton(tr("光らせる"))
        self.deco_glow.setObjectName("toggle")
        self.deco_glow.setCheckable(True)
        self.deco_glow.setChecked(self.deco_style.glow)
        self.deco_glow.setToolTip(tr("形のまわりに、やわらかい光をつけます。"))
        self.deco_glow.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.deco_glow.toggled.connect(lambda checked: self.set_deco_style(glow=checked))
        layout.addWidget(self.deco_glow)
        panel.hide()
        return panel

    def drawing_widgets(self):
        """The pen and decoration settings (enabled with the other tools)."""
        return [self.pen_color, self.pen_width, self.pen_width_box, *self.pen_nib_buttons.values(), self.pen_steady,
                self.pen_steady_box, self.deco_shapes, self.deco_color, self.deco_size, self.deco_size_box, self.deco_glow]

    # --- settings -----------------------------------------------------------------------------------

    def set_pen_style(self, **changes):
        self.pen_style = replace(self.pen_style, **changes)
        self.show_pen_style()
        self.canvas.pen_style = self.pen_style
        self.canvas.update()

    def show_pen_style(self):
        style = self.pen_style
        for widget, value in ((self.pen_width, style.width), (self.pen_steady, style.steady)):
            if widget.value() != value:
                widget.blockSignals(True)
                widget.setValue(value)
                widget.blockSignals(False)
        self.pen_width_box.blockSignals(True)
        self.pen_width_box.setValue(style.width)
        self.pen_width_box.blockSignals(False)
        self.pen_steady_box.blockSignals(True)
        self.pen_steady_box.setValue(style.steady)
        self.pen_steady_box.blockSignals(False)
        self.pen_color.set_color(style.color)
        for nib, button in self.pen_nib_buttons.items():
            button.setChecked(nib == style.nib)

    def set_deco_style(self, **changes):
        """A change in the panel: for the next decoration (shown faintly under the pointer)."""
        self.deco_style = replace(self.deco_style, **changes)
        self.show_deco_style()
        self.canvas.deco_style = self.deco_style
        self.canvas.update()

    def show_deco_style(self):
        style = self.deco_style
        self.deco_shapes.set_shape(style.shape)
        self.deco_color.set_color(style.color)
        for widget in (self.deco_size, self.deco_size_box):
            if widget.value() != style.size:
                widget.blockSignals(True)
                widget.setValue(style.size)
                widget.blockSignals(False)
        if self.deco_glow.isChecked() != style.glow:
            self.deco_glow.blockSignals(True)
            self.deco_glow.setChecked(style.glow)
            self.deco_glow.blockSignals(False)

    def adjust_size(self, direction):
        """[ and ]: the brush, the pen's width or the decoration's size, by the tool."""
        if self.mode == "pen":
            width = self.pen_style.width
            self.pen_width.setValue(width + direction * max(1, round(width * 0.15)))
        elif self.mode == "deco":
            size = self.deco_style.size
            self.deco_size.setValue(size + direction * max(2, round(size * 0.1)))
        else:
            self.brush.setValue(self.brush.value() + direction * 10)

    # --- the pen ------------------------------------------------------------------------------------

    def toggle_pen(self):
        self.toggle_tool("pen", self.pen_button)

    @writes_files
    def finish_pen(self, stroke):
        """The pen was lifted: write the line as one undoable edit (its preview stays until then)."""
        document = self.document
        if document is None or self.finalizing:
            self.canvas.clear_pen()
            return
        opacity = self.strength.value()
        size = document.image.size
        self.autosave_timer.stop()
        self.finalizing = True
        self.canvas.ready = False
        self.update_controls()

        def work(cancel):
            layer = stroke_layer(stroke, opacity, size)
            if layer is None:
                return False, None
            pixels, (x, y) = layer
            return apply_layer(document, layer), (x, y, x + pixels.width, y + pixels.height)

        def done(result):
            changed, box = result
            self.finalizing = False
            if box is not None:
                self.canvas.refresh(box)
            self.canvas.clear_pen()
            if changed or document.dirty:
                self.after_edit()
            else:
                self.prepare_effect()
                self.update_controls()

        def failed(message):
            self.finalizing = False
            self.canvas.refresh()
            self.canvas.clear_pen()
            self.error(message)
            self.prepare_effect()
            self.update_controls()

        self.run_job(work, done, failed)

    # --- decorations --------------------------------------------------------------------------------

    def toggle_deco(self):
        self.toggle_tool("deco", self.deco_button)

    @writes_files
    def place_deco(self, point):
        """Put a decoration with the panel's settings, centred where the image was clicked."""
        from .text_tool import TextPlacement
        if self.document is None or self.busy() or self.mode != "deco":
            return
        self.write_text(TextPlacement("", self.deco_style, (point.x(), point.y())), None)

    def drawing_hint(self):
        if self.mode == "pen":
            return tr("画像の上をドラッグして線を描きます。Shiftを押しながらクリックすると、前の線の終わりから直線を引きます。"
                      "Alt+クリックで画像の色を取ります。")
        return tr("画像をクリックしてデコを置きます（ここで選んだ形・色・大きさ・光で）。置いたデコは、枠のドラッグで移動、"
                  "角で拡大・縮小、上の丸で回転、Deleteで削除できます。")
