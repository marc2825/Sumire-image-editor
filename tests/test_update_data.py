"""Going back to an earlier version must not damage what a later version wrote.

Rules this checks (docs/DEVELOPMENT.md, 「データの互換性」):
- Every SQL INSERT names its columns, so a version keeps working on a table a later version widened.
- Saving the settings keeps keys this version does not know.
- A version declares the data format it reads (``DATA_FORMAT``, in build-info.json); going back to a
  version with a lower number is refused (tests/test_update_service.py, tests/test_update_tool.py).
"""
import ast
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from PIL import Image

from sumire import DATA_FORMAT
from sumire.labels import ReviewLabels
from sumire.masks import MaskStore
from sumire.preferences import Preferences
from sumire.storage import APPLICATION_ID, SCHEMAS, record_path

SOURCE = Path(__file__).resolve().parents[1] / "sumire"
INSERT = re.compile(r"\bINSERT\s+(?:OR\s+\w+\s+)?INTO\s+(\{[^}]*\}|\w+)\s*(\(|VALUES|SELECT)", re.IGNORECASE)


def sql_texts():
    for path in sorted(SOURCE.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                yield path.name, node.value
            elif isinstance(node, ast.JoinedStr):
                yield path.name, "".join(part.value if isinstance(part, ast.Constant) else "{…}" for part in node.values)


def test_every_insert_names_its_columns():
    inserts = [(name, text) for name, text in sql_texts() if INSERT.search(text)]
    assert len(inserts) >= 10
    positional = [(name, text) for name, text in inserts if INSERT.search(text).group(2).upper() != "("]
    assert positional == []


def widened(folder):
    """Records of a later version: every table has a column this version does not know."""
    path = record_path(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
        for table, schema in SCHEMAS.items():
            connection.execute(f"CREATE TABLE {table} ({schema}, added_later TEXT DEFAULT 'kept')")
    return path


def test_records_of_a_later_version_are_written_and_read(tmp_path):
    image = tmp_path / "a.png"
    Image.new("RGB", (8, 8), "red").save(image)
    path = widened(tmp_path)
    labels = ReviewLabels(tmp_path)
    labels.set(image, "accepted")
    labels.set_note(image, "メモ")
    labels.set_tags({image: ("tag",)})
    MaskStore(tmp_path).store(image, b"\x01" * 32, Image.new("L", (8, 8), 255))
    again = ReviewLabels(tmp_path)
    assert again.get(image) == "accepted"
    assert MaskStore(tmp_path).get(image, b"\x01" * 32, (8, 8)) is not None
    with closing(sqlite3.connect(path)) as connection:
        for table in ("review_labels", "review_notes", "review_tags", "edit_masks"):
            assert connection.execute(f"SELECT added_later FROM {table}").fetchall() == [("kept",)], table


def test_settings_keys_of_a_later_version_are_kept(qtbot):
    from sumire.window import Window
    preferences = Preferences()
    preferences.save({"added_later": {"x": 1}, "settings": {"added_later_option": True, "brush": 30}})
    window = Window()
    qtbot.addWidget(window)
    window.remember_workspace()
    saved = Preferences().data
    assert saved["added_later"] == {"x": 1}
    assert saved["settings"]["added_later_option"] is True
    assert saved["settings"]["brush"] == window.brush.value()


def test_the_data_format_is_recorded_with_the_build():
    from scripts import prepare_release
    text = Path(prepare_release.__file__).read_text(encoding="utf-8")
    assert '"data_format": DATA_FORMAT' in text
    assert isinstance(DATA_FORMAT, int) and DATA_FORMAT >= 1
