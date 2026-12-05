"""1.7.0: the pen, decorations (デコ), 「最初まで戻す」, the shape menu and 「エクスプローラーで開く」."""
import math
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu

from sumire import folder_features
from sumire.decorations import SHAPES, DecoStyle, glow_reach, shape_path
from sumire.imaging import Document
from sumire.pen import PenStyle, Stroke, apply_layer, stroke_layer, stroke_of
from sumire.shortcuts import COMMANDS, load_bindings
from sumire.text_tool import TextPlacement, render_placed, text_layer, write_text
from sumire.window import Window

from test_gui import window  # noqa: F401  (fixture)


def idle(qtbot, window):
    qtbot.waitUntil(lambda: not window.busy() and not window.saving and not window.finalizing, timeout=10000)


def widget_point(window, x, y):
    return (QPointF(x, y) * window.canvas.scale + window.canvas.offset).toPoint()


def alpha_box(layer):
    pixels, _ = layer
    return pixels.getchannel("A")


# --- the pen: the line ------------------------------------------------------------------

def test_a_touch_is_a_dot_and_a_drag_a_line_through_the_points():
    dot = stroke_of([(20, 20)], PenStyle(width=10, steady=0))
    assert dot.length == 0
    pixels, (x, y) = stroke_layer(dot, 100, (100, 100))
    assert 8 <= pixels.getchannel("A").getbbox()[2] - pixels.getchannel("A").getbbox()[0] <= 13  # about the width
    line = stroke_of([(10, 50), (90, 50)], PenStyle(width=6, steady=0))
    assert line.line[0] == (10, 50) and line.line[-1] == (90, 50) and abs(line.length - 80) < 0.01
    pixels, (x, y) = stroke_layer(line, 100, (100, 100))
    alpha = pixels.getchannel("A")
    assert alpha.getpixel((50 - x, 50 - y)) == 255 and alpha.getpixel((50 - x, 0)) == 0  # the top row is past the line


def test_steadying_takes_the_shake_out_and_still_ends_where_the_pen_was_lifted():
    shaky = [(x, 50 + (6 if (x // 2) % 2 else -6)) for x in range(0, 100, 2)]
    raw, steady = stroke_of(shaky, PenStyle(steady=0)), stroke_of(shaky, PenStyle(steady=8))
    spread = lambda stroke: max(y for _, y in stroke.line[5:-5]) - min(y for _, y in stroke.line[5:-5])  # noqa: E731
    assert spread(steady) < spread(raw) / 3
    assert steady.line[-1] == shaky[-1]


def test_the_tapered_nib_is_thin_at_both_ends():
    stroke = stroke_of([(10 + i, 50) for i in range(0, 181, 3)], PenStyle(width=20, nib="taper", steady=0))
    pixels, (x, y) = stroke_layer(stroke, 100, (200, 100))
    alpha = pixels.getchannel("A")

    def thickness(column):
        return sum(1 for row in range(alpha.height) if alpha.getpixel((column - x, row)) > 128)

    assert thickness(100) >= 18 and thickness(14) <= 6 and thickness(186) <= 6


def test_the_soft_nib_has_blurred_edges():
    points = [(10, 50), (90, 50)]
    solid = alpha_box(stroke_layer(stroke_of(points, PenStyle(width=10, nib="solid")), 100, (100, 100)))
    soft = alpha_box(stroke_layer(stroke_of(points, PenStyle(width=10, nib="soft")), 100, (100, 100)))
    partial = lambda alpha: sum(alpha.histogram()[21:235])  # noqa: E731
    assert partial(soft) > partial(solid) * 3


def test_opacity_is_even_where_the_line_crosses_itself():
    loop = [(50 + 30 * math.sin(a / 40 * 2 * math.pi), 50 + 20 * math.sin(a / 40 * 4 * math.pi)) for a in range(41)]
    alpha = alpha_box(stroke_layer(stroke_of(loop, PenStyle(width=8, steady=0)), 50, (100, 100)))
    assert alpha.getextrema()[1] == 127  # 50 %: never darker where the figure eight crosses


def test_a_line_is_one_undoable_edit_and_counts_as_edited(tmp_path, patterned):
    document = Document(tmp_path / "a.png", patterned.copy())
    before = document.image.copy()
    layer = stroke_layer(stroke_of([(10, 10), (150, 110)], PenStyle(color="#00ff00", width=6)), 100, document.image.size)
    assert apply_layer(document, layer)
    assert document.image.getpixel((80, 60))[:3] == (0, 255, 0) and document.edit_mask.getpixel((80, 60)) == 255
    assert len(document.undo_stack) == 1
    document.undo()
    assert document.image.tobytes() == before.tobytes() and document.edit_mask.getbbox() is None


def test_pen_and_decoration_settings_are_checked():
    assert PenStyle.from_settings({"color": "#ABCDEF", "width": 30, "nib": "taper", "steady": 0}) == PenStyle("#abcdef", 30, "taper", 0)
    assert PenStyle.from_settings({"width": 0, "nib": "brush", "steady": 99, "color": "pink"}) == PenStyle()
    assert DecoStyle.from_settings({"shape": "paw", "size": 300, "color": "#FFFFFF", "glow": True}) == DecoStyle("paw", 300, "#ffffff", True)
    assert DecoStyle.from_settings({"shape": "dragon", "size": 1, "glow": "yes"}) == DecoStyle()
    assert DecoStyle.from_settings(None) == DecoStyle()


# --- decorations: the shapes ------------------------------------------------------------

def test_every_shape_is_drawn_inside_its_square():
    assert len(SHAPES) >= 24 and {"star", "star_outline", "sparkle", "heart", "heart_outline", "note", "notes2",
                                   "snowflake2", "paw"} <= set(SHAPES)
    for shape in SHAPES:
        box = shape_path(shape).boundingRect()
        assert 0 <= box.left() and box.right() <= 100 and 0 <= box.top() and box.bottom() <= 100, shape
        assert box.width() > 20 and box.height() > 20, shape
        rendered = render_placed(TextPlacement("", DecoStyle(shape, 80, "#ff0000"), (50, 50)), (100, 100))
        assert rendered is not None
        image, rect = rendered
        assert rect.width() <= 84 + 1 and rect.height() <= 84 + 1, shape  # the square and a small margin


def test_the_glow_reaches_past_the_shape():
    plain = text_layer(TextPlacement("", DecoStyle("star", 100, "#ffd84d"), (100, 100)), (200, 200))
    glowing = text_layer(TextPlacement("", DecoStyle("star", 100, "#ffd84d", True), (100, 100)), (200, 200))
    assert glowing[0].width > plain[0].width and glow_reach(DecoStyle(size=100, glow=True)) > 10
    alpha = glowing[0].getchannel("A")
    assert 0 < alpha.getpixel((2, glowing[0].height // 2)) < 255 or alpha.getextrema()[1] == 255


def test_a_decoration_is_placed_moved_and_removed_like_a_text(tmp_path, patterned):
    document = Document(tmp_path / "a.png", patterned.copy())
    before = document.image.copy()
    placed = TextPlacement("", DecoStyle("heart", 40, "#ff0000"), (40, 40))
    state, changed = write_text(document, placed, text_layer(placed, document.image.size), None)
    assert changed and document.image.getpixel((40, 42))[:3] == (255, 0, 0)
    moved = TextPlacement("", placed.style, (120, 80), 30)
    state2, changed = write_text(document, moved, text_layer(moved, document.image.size), state)
    assert document.image.crop(state.box).tobytes() == before.crop(state.box).tobytes()
    _, changed = write_text(document, None, None, state2)
    assert changed and document.image.tobytes() == before.tobytes()


# --- the window -------------------------------------------------------------------------

def test_the_pen_draws_where_the_pointer_goes(qtbot, window):
    window.auto.setChecked(False)
    document = window.document
    before = document.image.copy()
    QTest.keyClick(window.canvas, Qt.Key.Key_P)
    assert window.mode == "pen" and window.pen_button.isChecked() and not window.pen_panel.isHidden()
    assert window.brush.isHidden() and not window.shape_button.isEnabled() and not window.strength.isHidden()
    window.set_pen_style(color="#00ff00", width=6, steady=0)
    canvas = window.canvas
    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, widget_point(window, 20, 60))
    assert window.busy()  # the line is being drawn
    for x in range(24, 141, 4):
        QTest.mouseMove(canvas, widget_point(window, x, 60))
    assert canvas.pen_preview is not None
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, widget_point(window, 140, 60))
    idle(qtbot, window)
    assert canvas.pen_preview is None and canvas.pen_line is None
    assert document.dirty and len(document.undo_stack) == 1
    green = document.image.getpixel((80, 60))
    assert green[1] > 200 and green[0] < 60 and document.edit_mask.getpixel((80, 60)) == 255
    assert window.workspace_settings()["pen"]["width"] == 6
    # Shift+click: a straight line from where the last one ended.
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, widget_point(window, 140, 110))
    idle(qtbot, window)
    assert document.image.getpixel((140, 85))[1] > 200 and len(document.undo_stack) == 2
    window.history(False)
    idle(qtbot, window)
    window.history(False)
    idle(qtbot, window)
    assert document.image.tobytes() == before.tobytes()
    QTest.keyClick(window.canvas, Qt.Key.Key_P)
    assert window.mode == "mosaic" and window.pen_panel.isHidden()


def test_escape_drops_the_line_being_drawn(qtbot, window):
    window.set_mode("pen")
    before = window.document.image.tobytes()
    canvas = window.canvas
    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, widget_point(window, 20, 20))
    QTest.mouseMove(canvas, widget_point(window, 80, 80))
    QTest.keyClick(canvas, Qt.Key.Key_Escape)
    assert canvas.pen_stroke is None and canvas.pen_preview is None and not window.busy()
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, widget_point(window, 80, 80))
    idle(qtbot, window)
    assert window.document.image.tobytes() == before and not window.document.undo_stack


def test_the_pen_opacity_is_the_strength_slider(qtbot, window):
    window.set_mode("pen")
    window.set_pen_style(color="#000000", width=10, steady=0)
    window.strength.setValue(50)
    assert window.strength_box.suffix() == "%" and "不透明度" in window.strength_label.text()
    window.finish_pen(stroke_of([(20, 60), (140, 60)], window.pen_style))
    idle(qtbot, window)
    pixel = window.document.image.getpixel((80, 60))
    original = window.document.original.getpixel((80, 60))
    assert all(abs(value - round(base * 0.5)) <= 2 for value, base in zip(pixel[:3], original[:3]))


def test_alt_click_takes_the_pen_colour_from_the_image(qtbot, window):
    window.set_mode("pen")
    qtbot.waitUntil(lambda: window.canvas.ready, timeout=5000)
    QTest.mouseClick(window.canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.AltModifier, widget_point(window, 30, 40))
    r, g, b, _ = window.document.image.getpixel((30, 40))
    assert window.pen_style.color == f"#{r:02x}{g:02x}{b:02x}" and not window.document.undo_stack


def test_decorations_are_stamped_with_the_panel_settings(qtbot, window):
    window.auto.setChecked(False)
    document = window.document
    QTest.keyClick(window.canvas, Qt.Key.Key_D)
    assert window.mode == "deco" and window.deco_button.isChecked() and not window.deco_panel.isHidden()
    assert window.strength.isHidden() and window.brush.isHidden()
    window.deco_shapes.buttons["heart"].click()
    window.deco_color.pick("#ff0000")
    window.deco_size.setValue(30)
    assert window.deco_style == DecoStyle("heart", 30, "#ff0000", False) and window.canvas.deco_style == window.deco_style
    QTest.mouseClick(window.canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, widget_point(window, 40, 40))
    idle(qtbot, window)
    assert document.image.getpixel((40, 42))[:3] == (255, 0, 0)
    assert window.canvas.text_box is not None  # the box: move, resize, rotate, delete
    # The panel is for the next one: the one already placed keeps its colour.
    window.deco_color.pick("#0000ff")
    idle(qtbot, window)
    assert document.image.getpixel((40, 42))[:3] == (255, 0, 0) and len(document.undo_stack) == 1
    # A click beside the box puts down the next one at once.
    QTest.mouseClick(window.canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, widget_point(window, 120, 80))
    idle(qtbot, window)
    assert document.image.getpixel((120, 82))[:3] == (0, 0, 255) and len(document.undo_stack) == 2
    # Delete takes the selected one out again.
    QTest.keyClick(window.canvas, Qt.Key.Key_Delete)
    idle(qtbot, window)
    assert document.image.getpixel((120, 82))[:3] != (0, 0, 255) and "デコを消しました" in window.status.text()
    assert window.workspace_settings()["deco"] == {"shape": "heart", "size": 30, "color": "#0000ff", "glow": False}


def test_a_decoration_is_moved_by_its_box(qtbot, window):
    window.set_mode("deco")
    window.set_deco_style(shape="circle", size=24, color="#00ff00")
    window.place_deco(QPointF(40, 40))
    idle(qtbot, window)
    state = window.current_text_state()
    moved = TextPlacement("", state.placement.style, (120, 80))
    window.transform_text(moved)
    idle(qtbot, window)
    assert window.document.image.getpixel((120, 80))[:3] == (0, 255, 0)
    assert window.document.image.getpixel((40, 40))[:3] == window.document.original.getpixel((40, 40))[:3]
    # The text tool does not pick up a decoration's box, nor double-click open the text dialog for it.
    window.set_mode("text")
    assert window.canvas.text_box is None
    window.edit_text()
    assert not window.busy()


def test_pen_and_decorations_are_not_presets_and_are_kept_per_tab(qtbot, window, monkeypatch):
    window.set_mode("deco")
    window.save_preset()
    assert "編集プリセットに登録できません" in window.status.text()
    window.set_pen_style(color="#123456", width=42, nib="soft", steady=7)
    window.set_deco_style(shape="snowflake2", size=150, color="#abcdef", glow=True)
    settings = window.workspace_settings()
    window.set_pen_style(width=3)
    window.set_deco_style(shape="star")
    window.restore_settings(settings)
    assert window.pen_style == PenStyle("#123456", 42, "soft", 7) and window.pen_width.value() == 42
    assert window.deco_style == DecoStyle("snowflake2", 150, "#abcdef", True) and window.deco_glow.isChecked()


def test_back_to_the_start_undoes_everything_at_once(qtbot, window):
    window.auto.setChecked(False)
    document = window.document
    before = document.image.copy()
    assert not window.undo_all_button.isEnabled()
    window.set_mode("pen")
    for y in (20, 50, 80):
        window.finish_pen(stroke_of([(10, y), (150, y)], PenStyle(width=4)))
        idle(qtbot, window)
    assert len(document.undo_stack) == 3 and window.undo_all_button.isEnabled()
    window.undo_all_button.click()
    idle(qtbot, window)
    assert document.image.tobytes() == before.tobytes() and document.revision == 0
    assert len(document.redo_stack) == 3 and not window.undo_all_button.isEnabled()
    assert "開いたときの状態まで戻しました" in window.status.text()
    window.history(True)  # 「やり直す」 brings the steps back one by one
    idle(qtbot, window)
    assert len(document.undo_stack) == 1


def test_back_to_the_start_says_when_older_steps_were_dropped(qtbot, window):
    document = window.document
    for x in (10, 40, 70):
        apply_layer(document, stroke_layer(stroke_of([(x, 10), (x, 100)], PenStyle(width=4)), 100, document.image.size))
    document.undo_stack.pop(0)  # as if the history limit had dropped the oldest step
    window.update_controls()
    window.history_to_start()
    idle(qtbot, window)
    assert document.revision != 0 and "履歴の上限" in window.status.text()


def test_undo_all_on_the_document(tmp_path, patterned):
    document = Document(tmp_path / "a.png", patterned.copy())
    assert not document.undo_all()
    before = document.image.copy()
    for x in (10, 60, 110):
        apply_layer(document, stroke_layer(stroke_of([(x, 10), (x, 100)], PenStyle(width=4)), 100, document.image.size))
    assert document.undo_all() and document.image.tobytes() == before.tobytes() and len(document.redo_stack) == 3


# --- keys -------------------------------------------------------------------------------

def test_p_and_d_switch_the_pen_and_decorations(window):
    assert COMMANDS["pen"][1] == ("P",) and COMMANDS["deco"][1] == ("D",)
    assert "P" in window.key_hints["pen"].text() and "D" in window.key_hints["deco"].text()


def test_an_older_assignment_of_p_or_d_is_kept(tmp_path):
    class Preferences:
        data = {"shortcuts": {"previous": ["P"], "next": ["D"]}}

    bindings = load_bindings(Preferences())
    assert bindings["previous"] == ["P"] and bindings["next"] == ["D"]
    assert bindings["pen"] == [] and bindings["deco"] == []


def test_bracket_keys_size_the_pen_and_decorations(window):
    window.set_mode("pen")
    width = window.pen_style.width
    window.adjust_size(1)
    assert window.pen_style.width > width
    window.set_mode("deco")
    size = window.deco_style.size
    window.adjust_size(-1)
    assert window.deco_style.size < size


# --- the file manager -------------------------------------------------------------------

def test_folders_and_images_can_be_shown_in_the_file_manager(qtbot, window, monkeypatch, tmp_path):
    shown = []
    monkeypatch.setattr(folder_features, "reveal", lambda path: shown.append(Path(path)) or True)
    (tmp_path / "sub").mkdir()
    window.reload_action.trigger()
    idle(qtbot, window)
    menus = []
    monkeypatch.setattr(window, "popup_menu", lambda menu, position: menus.append([action.text() for action in menu.actions()]))
    # A folder row: open it here, or in the file manager.
    item = window.folder_list.item(0)
    window.folder_row_menu(window.folder_list.visualItemRect(item).center())
    assert menus[-1][0] == "開く" and menus[-1][1].endswith("で開く")
    window.reveal_path(Path(item.data(folder_features.FOLDER_ROLE)))
    assert shown[-1] == tmp_path / "sub"
    # The folder of the tab (the path above the list).
    window.show_folder_menu(QPoint(0, 0))
    assert menus[-1] == [f"このフォルダーを{folder_features.file_manager()}で開く"]
    # An image: shown selected in its folder.
    window.reveal_selected()
    assert shown[-1] == window.document.path
    menu = QMenu()
    window.populate_selection_menu(menu)
    assert any(action.text() == f"{folder_features.file_manager()}で表示" for action in menu.actions())


def test_a_failed_reveal_is_reported(window, monkeypatch, tmp_path):
    monkeypatch.setattr(folder_features, "reveal", lambda path: False)
    window.reveal_path(tmp_path / "gone")
    assert "開けませんでした" in window.status.text()


def test_reveal_opens_folders_and_selects_files(monkeypatch, tmp_path):
    opened, started = [], []
    monkeypatch.setattr(folder_features.QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()) or True)
    monkeypatch.setattr(folder_features.subprocess, "Popen", lambda command, *args, **kwargs: started.append(command))
    image = tmp_path / "a.png"
    Image.new("RGB", (2, 2)).save(image)
    assert folder_features.reveal(tmp_path) and Path(opened[-1]) == tmp_path
    assert folder_features.reveal(image)
    if folder_features.sys.platform == "win32":
        assert started[-1] == f'explorer /select,"{image}"'
    elif folder_features.sys.platform == "darwin":
        assert started[-1] == ["open", "-R", str(image)]
    else:
        assert Path(opened[-1]) == tmp_path  # the folder, opened
    assert not folder_features.reveal(tmp_path / "missing")


def test_reveal_selects_the_file_in_explorer_on_windows(monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(folder_features.sys, "platform", "win32")
    monkeypatch.setattr(folder_features.subprocess, "Popen", lambda command, *args, **kwargs: started.append(command))
    image = tmp_path / "a b.png"
    Image.new("RGB", (2, 2)).save(image)
    assert folder_features.reveal(image) and started == [f'explorer /select,"{image}"']
    assert folder_features.file_manager() == "エクスプローラー"


def test_the_stroke_keeps_drawing_after_many_points():
    stroke = Stroke(PenStyle(steady=3))
    for index in range(30_000):
        stroke.add(index % 500, index // 500)
    stroke.finish()
    assert len(stroke.steady) == 20_000 and stroke.finished
