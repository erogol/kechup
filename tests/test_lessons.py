"""`kechup lesson add/list/remove` and `.kechup/lessons.json`."""

from __future__ import annotations

import json
from pathlib import Path

from conftest import git, run_kechup


def _add(project: Path, text: str, *extra: str) -> dict:
    result = run_kechup(["lesson", "add", text, *extra], cwd=project, agent="agent-1")
    assert result.exit_code == 0, result.stderr
    return result.json["data"]


def _lessons_file(project: Path) -> dict:
    return json.loads((project / ".kechup" / "lessons.json").read_text(encoding="utf-8"))


def test_list_empty_project_has_zero_lessons(new_project: Path) -> None:
    result = run_kechup(["lesson", "list"], cwd=new_project)
    assert result.exit_code == 0, result.stderr
    assert result.json == {
        "kechup_json": 1,
        "ok": True,
        "command": "lesson list",
        "data": {"lessons": []},
    }
    assert not (new_project / ".kechup" / "lessons.json").exists()


def test_add_writes_schema_and_commits(new_project: Path) -> None:
    run_kechup(["add", "task", "First"], cwd=new_project, agent="agent-1")
    data = _add(new_project, "Use the fixed eval set.", "--task", "T1", "--tag", "eval", "--tag", "gate")
    assert data["id"] == "L1"
    stored = _lessons_file(new_project)
    assert stored["version"] == 1
    lesson = stored["lessons"][0]
    assert lesson["id"] == "L1"
    assert lesson["text"] == "Use the fixed eval set."
    assert lesson["tags"] == ["eval", "gate"]
    assert lesson["task"] == "T1"
    assert lesson["by"] == "agent-1"
    assert lesson["created_at"].endswith("+00:00")
    head = git(new_project, "log", "-1", "--format=%H%n%an%n%B").stdout.splitlines()
    assert head[0] == data["commit"]
    assert head[1] == "agent-1"
    assert head[2] == "Lesson add L1"
    assert "Task: T1" in head
    assert git(new_project, "status", "--porcelain").stdout.strip() == ""


def test_list_filters_by_task_and_human_output(new_project: Path) -> None:
    run_kechup(["add", "task", "First"], cwd=new_project, agent="agent-1")
    _add(new_project, "Rule for T1.", "--task", "T1")
    _add(new_project, "Rule for all tasks.")
    result = run_kechup(["lesson", "list", "--task", "T1"], cwd=new_project)
    assert [row["id"] for row in result.json["data"]["lessons"]] == ["L1"]
    row = result.json["data"]["lessons"][0]
    assert set(row) == {"id", "text", "tags", "task", "by", "created_at"}
    human = run_kechup(["lesson", "list"], cwd=new_project, as_json=False)
    assert human.exit_code == 0
    assert human.stdout.splitlines() == ["L1\tT1\t-\tRule for T1.", "L2\t-\t-\tRule for all tasks."]


def test_remove_commits_and_ids_never_reused(new_project: Path) -> None:
    _add(new_project, "One.")
    _add(new_project, "Two.")
    result = run_kechup(["lesson", "remove", "L2"], cwd=new_project, agent="agent-1")
    assert result.exit_code == 0, result.stderr
    assert git(new_project, "log", "-1", "--format=%s").stdout.strip() == "Lesson remove L2"
    assert [i["id"] for i in _lessons_file(new_project)["lessons"]] == ["L1"]
    assert _add(new_project, "Three.")["id"] == "L3"
    run_kechup(["lesson", "remove", "L3"], cwd=new_project, agent="agent-1")
    run_kechup(["lesson", "remove", "L1"], cwd=new_project, agent="agent-1")
    assert _add(new_project, "Four.")["id"] == "L4"
    old = git(new_project, "log", "--all", "-p", "--", ".kechup/lessons.json").stdout
    assert "Two." in old


def test_remove_unknown_id(new_project: Path) -> None:
    result = run_kechup(["lesson", "remove", "L9"], cwd=new_project, agent="agent-1")
    assert result.exit_code == 1
    assert result.json["error"]["code"] == "unknown_lesson"


def test_add_validation_errors(new_project: Path) -> None:
    cases = [
        (["lesson", "add", "   "], "bad_lesson"),
        (["lesson", "add", "line one\nline two"], "bad_lesson"),
        (["lesson", "add", "x" * 301], "bad_lesson"),
        (["lesson", "add", "ok", "--tag", "two words"], "bad_lesson"),
        (["lesson", "add", "ok", "--task", "T99"], "unknown_task"),
        (["lesson", "add", "ok", "--task", "--x"], None),
    ]
    head = git(new_project, "rev-parse", "HEAD").stdout
    for args, code in cases:
        result = run_kechup(args, cwd=new_project, agent="agent-1")
        assert result.exit_code != 0, args
        if code is not None:
            assert result.exit_code == 1
            assert result.json["error"]["code"] == code, args
    assert git(new_project, "rev-parse", "HEAD").stdout == head
    assert _add(new_project, "x" * 300)["id"] == "L1"


def test_add_needs_agent_id(new_project: Path) -> None:
    result = run_kechup(["lesson", "add", "A rule."], cwd=new_project)
    assert result.exit_code == 3
    assert result.json["error"]["code"] == "no_agent_id"


def test_reads_t6_fixture_schema(new_project: Path) -> None:
    """A T6-style file (custom ids, no next_id) loads; new ids skip used L<n>."""
    path = new_project / ".kechup" / "lessons.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "lessons": [
                    {"id": "YT01", "tags": ["cfm"], "text": "Keep the cfg row."},
                    {"id": "L7", "tags": [], "text": "Old rule."},
                ],
            }
        ),
        encoding="utf-8",
    )
    git(new_project, "add", ".kechup/lessons.json")
    git(new_project, "commit", "-m", "fixture")
    listed = run_kechup(["lesson", "list"], cwd=new_project).json["data"]["lessons"]
    assert [row["id"] for row in listed] == ["YT01", "L7"]
    assert listed[0]["task"] is None
    assert _add(new_project, "New rule.")["id"] == "L8"


def test_bad_lessons_json(new_project: Path) -> None:
    (new_project / ".kechup" / "lessons.json").write_text("{nope", encoding="utf-8")
    git(new_project, "add", ".kechup/lessons.json")
    git(new_project, "commit", "-m", "broken")
    result = run_kechup(["lesson", "list"], cwd=new_project)
    assert result.exit_code == 3
    assert result.json["error"]["code"] == "bad_lessons_json"


def test_dirty_lessons_file_is_crash_residue(new_project: Path) -> None:
    _add(new_project, "One.")
    path = new_project / ".kechup" / "lessons.json"
    path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    result = run_kechup(["lesson", "add", "Two."], cwd=new_project, agent="agent-1")
    assert result.exit_code == 3
    assert result.json["error"]["code"] == "crash_residue"
    repair = run_kechup(["repair"], cwd=new_project, agent="agent-1")
    assert repair.exit_code == 0, repair.stderr
    assert repair.json["data"]["committed"] is True
    assert _add(new_project, "Two.")["id"] == "L2"


def test_lesson_add_crash_before_commit_recovers(new_project: Path) -> None:
    """Kill after the file write, before the commit: the next write commits it."""
    import os
    import subprocess
    import sys

    from conftest import KECHUP_SRC

    code = (
        "import os, sys\n"
        "from pathlib import Path\n"
        "from kechup import gitutil, lessons\n"
        "def boom(*a, **k):\n"
        "    os._exit(9)\n"
        "gitutil.commit = boom\n"
        "lessons.add_lesson(Path(sys.argv[1]), 'agent-1', 'Crash rule.', None, [])\n"
    )
    env = dict(os.environ, PYTHONPATH=KECHUP_SRC)
    proc = subprocess.run([sys.executable, "-c", code, str(new_project)], env=env)
    assert proc.returncode == 9
    assert git(new_project, "status", "--porcelain").stdout.strip() != ""
    assert _add(new_project, "After crash.")["id"] == "L2"
    subjects = git(new_project, "log", "-2", "--format=%s").stdout.splitlines()
    assert subjects == ["Lesson add L2", "Lesson add L1"]
    assert git(new_project, "status", "--porcelain").stdout.strip() == ""
