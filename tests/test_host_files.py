"""What the page may see of the files in a project."""

import os

import pytest

from minicoder.host import files

from .test_host import git, home, repo, script, window  # noqa: F401 -- fixtures


@pytest.fixture(autouse=True)
def forget():
    files._lists.clear()


def test_a_file_is_shown_but_nothing_outside(tmp_path):
    root = tmp_path / "p"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("你好\n")
    (root / "b.bin").write_bytes(b"\0\1")
    (root / "big").write_bytes(b"x" * (files.MAX_TEXT + 1))
    (tmp_path / "private").write_text("secret")
    shown = files.show(str(root), "src/a.py")
    assert (shown["name"], shown["text"], shown["problem"]) == ("src/a.py", "你好\n", None)
    assert files.show(str(root), str(root / "src" / "a.py")) == shown
    assert [files.show(str(root), n)["problem"] for n in ("b.bin", "big")] == ["binary", "large"]
    if os.name != "nt":
        (root / "link").symlink_to(tmp_path / "private")
    for bad in ("../private", str(tmp_path / "private"), "link", "missing", "src", 5):
        with pytest.raises(ValueError):
            files.show(str(root), bad)


def test_names_are_found_the_best_first(repo):  # noqa: F811
    (repo / "x.log").write_text("ignored")
    (repo / "new_b.txt").write_text("not added yet")
    assert files.find(str(repo), "b") == ["sub/b.txt", "new_b.txt"]
    assert files.find(str(repo), "SUB/") == ["sub/b.txt"]
    assert "x.log" not in files.find(str(repo), "") and "a.txt" in files.find(str(repo), "")


def test_without_git(tmp_path):
    for name in ("a/c.txt", "node_modules/c.txt", ".hidden/c.txt"):
        (tmp_path / name).parent.mkdir()
        (tmp_path / name).write_text("")
    assert files.find(str(tmp_path), "c") == ["a/c.txt"]


def test_only_in_known_projects(window, repo, home):  # noqa: F811
    assert window.ask("find_files", project=str(repo), query="a.t") == ["a.txt"]
    assert window.ask("project_branch", project=str(repo)) == "main"
    with pytest.raises(ValueError, match="not one of the projects"):
        window.ask("find_files", project=str(home), query="a")


def test_a_folder(repo, tmp_path):  # noqa: F811
    (repo / "Zoo").mkdir()
    (repo / "out.log").write_text("x")
    (repo / ".gitignore").write_text("*.log\nnode_modules/\n")
    (repo / "node_modules" / "left").mkdir(parents=True)
    (tmp_path / "secret").mkdir()
    (repo / "way-out").symlink_to(tmp_path / "secret")
    found = {e["name"]: (e["folder"], e["ignored"]) for e in files.folder(str(repo))}
    assert found["Zoo"] == (True, False) and found["node_modules"] == (True, True) and found["out.log"] == (False, True)
    assert "way-out" not in found and ".git" not in found and found[".gitignore"] == (False, False)
    folders = [e["folder"] for e in files.folder(str(repo))]
    assert folders == sorted(folders, reverse=True)
    assert files.folder(str(repo), "node_modules") == [{"name": "left", "folder": True, "ignored": True}]
    for bad in ("..", "way-out", str(tmp_path), "a.txt", "missing"):
        with pytest.raises(ValueError, match=r"outside|no such"):
            files.folder(str(repo), bad)
    (tmp_path / "plain").mkdir()
    (tmp_path / "plain" / "a.log").write_text("")
    assert files.folder(str(tmp_path / "plain")) == [{"name": "a.log", "folder": False, "ignored": False}]
