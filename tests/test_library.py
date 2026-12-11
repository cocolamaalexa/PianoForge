from pianoforge.core import library
from pianoforge.core.models import Note, Score


def _import(root, title):
    score = Score(title=title, notes=[Note(pitch=60, start=0.0, duration=0.5)])
    return library.create_import(root, score)


def test_create_and_list(tmp_path):
    _import(tmp_path, "Beta")
    _import(tmp_path, "Alpha")
    titles = {e.title for e in library.list_imports(tmp_path)}
    assert titles == {"Alpha", "Beta"}


def test_delete_import_removes_folder(tmp_path):
    folder = _import(tmp_path, "Gone")
    assert folder.is_dir()
    library.delete_import(folder)
    assert not folder.exists()
    assert library.list_imports(tmp_path) == []


def test_manual_order_is_persisted(tmp_path):
    first = _import(tmp_path, "First")
    second = _import(tmp_path, "Second")
    library.save_order(tmp_path, [second, first])
    titles = [e.title for e in library.list_imports(tmp_path)]
    assert titles[:2] == ["Second", "First"]


def test_new_import_appears_after_ordered_ones(tmp_path):
    first = _import(tmp_path, "First")
    library.save_order(tmp_path, [first])
    _import(tmp_path, "Later")
    titles = [e.title for e in library.list_imports(tmp_path)]
    assert titles[0] == "First"
    assert "Later" in titles[1:]
