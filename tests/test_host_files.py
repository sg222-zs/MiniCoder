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
