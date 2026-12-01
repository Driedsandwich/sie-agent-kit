import pytest

from t2 import imports, versions


def test_ordering_and_equality():
    assert versions.compare("1.10", "1.2.3") > 0
    assert versions.compare("1.0", "1.0.0") == 0
    assert versions.compare("2.0rc1", "2.0") < 0
    assert versions.compare("1.0.post1", "1.0") > 0
    with pytest.raises(ValueError):
        versions.compare("banana", "1.0")


def test_compat_line_rules():
    assert versions.same_compat_line("2.1", "2.9.9")
    assert not versions.same_compat_line("2.9", "3.0")
    assert versions.same_compat_line("0.6.4", "0.6.5")
    assert not versions.same_compat_line("0.6.4", "0.7.0")


def test_osv_ranges():
    r = [[{"introduced": "0"}, {"fixed": "0.6.5"}]]
    assert versions.in_ranges("0.6.4", r) is True
    assert versions.in_ranges("0.6.5", r) is False
    two = [[{"introduced": "2.0"}, {"fixed": "2.3"}], [{"introduced": "3.0"}, {"last_affected": "3.1"}]]
    assert versions.in_ranges("2.2", two) and versions.in_ranges("3.1", two)
    assert not versions.in_ranges("3.2", two) and not versions.in_ranges("2.5", two)
    assert versions.in_ranges("zzz", r) is None


def test_specifiers():
    assert versions.satisfies("3.1", ">=3,<4") is True
    assert versions.satisfies("4.0", ">=3,<4") is False
    assert versions.satisfies("2.14.2", "~=2.14") is True
    assert versions.satisfies("2.14.2", "weird") is None


def test_import_labels_use_ast_not_text():
    files = {
        "a.py": "import jwt\n",
        "b.py": "from jwt.exceptions import InvalidTokenError\n",
        "c.py": "# import jwt is only a comment\nx = 'import jwt'\n",
        "d.py": "from . import jwt\n",
        "e.py": "def broken(:\n",
    }
    out = imports.label_files(files, "PyJWT", None)
    assert out["import_files"] == ["a.py", "b.py"]
    assert "AST" in out["method"] or "ast" in out["method"]


def test_symbol_users_are_a_subset():
    files = {"a.py": "import jwt\njwt.decode(t)\n", "b.py": "import jwt\njwt.encode(t)\n"}
    out = imports.label_files(files, "pyjwt", ["decode"])
    assert out["import_files"] == ["a.py", "b.py"] and out["symbol_files"] == ["a.py"]
