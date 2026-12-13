"""`-C/--project/--dir <folder>` and the folder hint on argparse errors."""

from __future__ import annotations

import shlex
from pathlib import Path

from conftest import run_kechup


def _add(project: Path, title: str) -> None:
    result = run_kechup(["add", "task", title], cwd=project, agent="agent-1")
    assert result.exit_code == 0, result.stderr


def test_trailing_path_gets_hint(new_project: Path, tmp_dir: Path) -> None:
    result = run_kechup(["list", str(new_project)], cwd=tmp_dir, as_json=False)
    assert result.exit_code == 2
    assert "unrecognized arguments" in result.stderr
    assert f"kechup -C {new_project} list" in result.stderr


def test_path_in_command_slot_gets_hint(new_project: Path, tmp_dir: Path) -> None:
    result = run_kechup([str(new_project), "list"], cwd=tmp_dir, as_json=False)
    assert result.exit_code == 2
    assert "invalid choice" in result.stderr
    assert f"kechup -C {new_project} list" in result.stderr


def test_dot_path_gets_hint(new_project: Path) -> None:
    result = run_kechup(["list", "."], cwd=new_project, as_json=False)
    assert result.exit_code == 2
    assert "kechup -C . list" in result.stderr


def test_no_hint_for_non_folder_token(new_project: Path) -> None:
    result = run_kechup(["list", "nope-not-a-dir"], cwd=new_project, as_json=False)
    assert result.exit_code == 2
    assert "hint:" not in result.stderr


def test_flag_forms_list_the_project(new_project: Path, tmp_dir: Path) -> None:
    _add(new_project, "First")
    p = str(new_project)
    forms = [
        ["-C", p, "list"],
        ["list", "-C", p],
        [f"-C{p}", "list"],
        ["--dir", p, "list"],
        [f"--dir={p}", "list"],
        ["--project", p, "list"],
        ["list", "--project", p],
    ]
    for args in forms:
        result = run_kechup(args, cwd=tmp_dir)
        assert result.exit_code == 0, (args, result.stderr)
        titles = [t["title"] for t in result.json["data"]["tasks"]]
        assert titles == ["First"], args


def test_flag_with_add_default_kind(new_project: Path, tmp_dir: Path) -> None:
    p = str(new_project)
    for args in (
        ["-C", p, "add", "Alpha"],
        ["add", "-C", p, "Beta"],
        ["add", "-C", p, "task", "Gamma"],
        ["--dir=" + p, "add", "--json", "Delta"],
    ):
        result = run_kechup(args, cwd=tmp_dir, agent="agent-1")
        assert result.exit_code == 0, (args, result.stderr)
    result = run_kechup(["list"], cwd=new_project)
    titles = [t["title"] for t in result.json["data"]["tasks"]]
    assert titles == ["Alpha", "Beta", "Gamma", "Delta"]


def test_flag_subfolder_of_project(new_project: Path, tmp_dir: Path) -> None:
    sub = new_project / "sub"
    sub.mkdir()
    result = run_kechup(["-C", str(sub), "list"], cwd=tmp_dir)
    assert result.exit_code == 0, result.stderr


def test_flag_missing_folder(tmp_dir: Path) -> None:
    missing = tmp_dir / "missing"
    result = run_kechup(["--dir", str(missing), "list"], cwd=tmp_dir, as_json=False)
    assert result.exit_code == 2
    assert f"project folder not found: {missing}" in result.stderr


def test_flag_folder_not_a_project(tmp_dir: Path) -> None:
    other = tmp_dir / "plain"
    other.mkdir()
    result = run_kechup(["-C", str(other), "list"], cwd=tmp_dir)
    assert result.exit_code == 3
    assert result.json["error"]["code"] == "not_a_project"


def test_no_hint_for_substring_of_message(new_project: Path) -> None:
    (new_project / "a").mkdir()
    result = run_kechup(["show", "a", "--bad"], cwd=new_project, as_json=False)
    assert result.exit_code == 2
    assert "hint:" not in result.stderr


def test_hint_expands_tilde(new_project: Path, tmp_dir: Path) -> None:
    home = tmp_dir / "home"
    (home / "proj").mkdir(parents=True)
    result = run_kechup(
        ["list", "~/proj"], cwd=tmp_dir, as_json=False, extra_env={"HOME": str(home)}
    )
    assert result.exit_code == 2
    assert f"cd {home / 'proj'} &&" in result.stderr
    assert f"kechup -C {home / 'proj'} list" in result.stderr


def test_no_hint_when_dir_flag_given(new_project: Path, tmp_dir: Path) -> None:
    result = run_kechup(
        ["-C", str(new_project), "list", str(tmp_dir)], cwd=tmp_dir, as_json=False
    )
    assert result.exit_code == 2
    assert "hint:" not in result.stderr


def test_trailing_dir_flag_is_clean_error(tmp_dir: Path) -> None:
    for args in (["add", "-C"], ["-C"]):
        result = run_kechup(args, cwd=tmp_dir, as_json=False)
        assert result.exit_code == 2, args
        assert "Traceback" not in result.stderr, args


def test_flag_value_is_a_file(tmp_dir: Path) -> None:
    f = tmp_dir / "file.txt"
    f.write_text("x")
    result = run_kechup(["-C", str(f), "list"], cwd=tmp_dir, as_json=False)
    assert result.exit_code == 2
    assert f"not a folder: {f}" in result.stderr


def test_hint_quotes_special_folder_names(tmp_dir: Path) -> None:
    for name in ("proj.v2", "my proj"):
        folder = tmp_dir / name
        folder.mkdir()
        result = run_kechup(["list", str(folder)], cwd=tmp_dir, as_json=False)
        assert result.exit_code == 2, name
        assert "Traceback" not in result.stderr, name
        quoted = shlex.quote(str(folder))
        assert f"cd {quoted} &&" in result.stderr, name
        assert f"kechup -C {quoted} list" in result.stderr, name
