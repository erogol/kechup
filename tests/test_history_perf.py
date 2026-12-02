"""Equivalence and spawn-count guard tests for batched git history scanning."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from conftest import git, git_as, run_kechup
from kechup import commands, gitutil, state as state_mod
from kechup.model import load_tasks


def _add_task(project: Path, title: str) -> str:
    result = run_kechup(["add", "task", title], cwd=project, agent="boss")
    assert result.exit_code == 0, result.stderr
    return result.json["data"]["id"]


def _complete_task(project: Path, task_id: str) -> str:
    show = run_kechup(["show", task_id], cwd=project, agent="a")
    folder = show.json["data"]["folder"]
    (project / folder / "REPORT.md").write_text(f"report for {task_id}\n", encoding="utf-8")
    res = run_kechup(
        ["commit", f"{folder}/REPORT.md", "-m", f"add report {task_id}", "--task", task_id],
        cwd=project,
        agent="a",
    )
    assert res.exit_code == 0, res.stderr
    done = run_kechup(["done", task_id, "--evidence", "ev"], cwd=project, agent="boss")
    assert done.exit_code == 0, done.stderr
    return done.json["data"]["done_commit"]


def test_batched_revert_index_and_ancestry_match_per_commit_path_with_merge(
    new_project: Path,
) -> None:
    """Batched history_snapshot must match the per-commit path across:
    standard reverts, revert of revert, Kechup-Reverts trailer, and a merge commit."""
    t1 = _add_task(new_project, "Standard revert and reapply")
    done1 = _complete_task(new_project, t1)

    t2 = _add_task(new_project, "Trailer revert")
    done2 = _complete_task(new_project, t2)

    t3 = _add_task(new_project, "Branch work merged")
    # Create a side branch from HEAD, do a commit there, then merge --no-ff
    default_branch = git(new_project, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    git(new_project, "checkout", "-b", "side-work")
    (new_project / "side.txt").write_text("from side branch\n", encoding="utf-8")
    git(new_project, "add", "side.txt")
    git_as(new_project, "dev", "commit", "-m", f"Side work\n\nTask: {t3}")
    side_commit = git(new_project, "rev-parse", "HEAD").stdout.strip()

    git(new_project, "checkout", default_branch)
    # Standard revert of done1, then revert of that revert
    git_as(new_project, "reverter", "revert", "--no-edit", done1)
    r1 = git(new_project, "rev-parse", "HEAD").stdout.strip()
    git_as(new_project, "reverter", "revert", "--no-edit", r1)

    # Kechup-Reverts trailer revert of done2 (via hook)
    rev_res = git_as(
        new_project, "reverter", "revert", "--no-commit", done2, check=False
    )
    assert rev_res.returncode == 0, rev_res.stderr
    env = dict(os.environ)
    env["GIT_AUTHOR_NAME"] = "reverter"
    env["GIT_AUTHOR_EMAIL"] = "reverter@test.local"
    env["GIT_COMMITTER_NAME"] = "reverter"
    env["GIT_COMMITTER_EMAIL"] = "reverter@test.local"
    commit_res = subprocess.run(
        ["git", "commit", "-m", "handwritten trailer revert"],
        cwd=str(new_project),
        capture_output=True,
        text=True,
        env=env,
    )
    assert commit_res.returncode == 0, commit_res.stderr
    r2_trailer = git(new_project, "rev-parse", "HEAD").stdout.strip()
    assert "Kechup-Reverts:" in git(new_project, "show", "-s", "--format=%B", r2_trailer).stdout

    # Merge side branch with --no-ff so history is non-linear
    git_as(new_project, "dev", "merge", "--no-ff", "side-work", "-m", "Merge side-work")
    merge_commit = git(new_project, "rev-parse", "HEAD").stdout.strip()

    gitutil.clear_history_cache()
    snapshot = gitutil.history_snapshot(new_project)
    assert snapshot.has_merges is True

    # 1. Revert index matches old per-commit _build_revert_index exactly
    reachable_oldest_first = list(reversed(gitutil.commits_reachable_from_head(new_project)))
    old_revert_index = state_mod._build_revert_index(new_project, reachable_oldest_first)
    assert snapshot.reachable_oldest_first == reachable_oldest_first
    assert snapshot.revert_by_target == old_revert_index
    assert done1 in snapshot.revert_by_target
    assert r1 in snapshot.revert_by_target
    assert done2 in snapshot.revert_by_target

    # 2. DAG ancestry matches git merge-base --is-ancestor for key pairs (incl. non-ancestors across merge)
    check_commits = [done1, done2, side_commit, r1, r2_trailer, merge_commit]
    for a in check_commits:
        for b in check_commits:
            assert snapshot.is_ancestor(a, b) == gitutil.is_ancestor(new_project, a, b), (
                f"is_ancestor mismatch for ({a[:7]}, {b[:7]})"
            )
    # Specifically verify side_commit is NOT an ancestor of r2_trailer, and IS an ancestor of merge_commit
    assert snapshot.is_ancestor(side_commit, r2_trailer) is False
    assert snapshot.is_ancestor(r2_trailer, side_commit) is False
    assert snapshot.is_ancestor(side_commit, merge_commit) is True

    # 3. Done flags: t1 was reverted then reinstated -> clean; t2 was trailer-reverted -> WORK REVERTED
    tasks_file = load_tasks(new_project)
    assert state_mod.compute_done_flag(new_project, tasks_file, tasks_file.tasks[t1]).text is None
    t2_flag = state_mod.compute_done_flag(new_project, tasks_file, tasks_file.tasks[t2]).text
    r2_short = gitutil.short_id(new_project, r2_trailer)
    assert t2_flag == f"WORK REVERTED by {r2_short} (reverter)"


def _build_synthetic_large_repo(repo: Path, n_done: int = 60, n_commits: int = 300) -> None:
    """Create a synthetic kechup repo with `n_done` done tasks and `n_commits` commits
    quickly via `git fast-import`."""
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "--initial-branch=main")

    # Build fast-import stream for n_commits commits on refs/heads/main.
    # Commits 1..n_done create tasks/T<i>/REPORT.md with `Task: T<i>` in the message.
    # Remaining commits touch a filler file so total commits == n_commits.
    lines: list[str] = []
    ts = 1700000000
    for idx in range(1, n_commits + 1):
        lines.append("commit refs/heads/main")
        lines.append(f"mark :{idx}")
        lines.append(f"author dev <dev@kechup.local> {ts + idx} +0000")
        lines.append(f"committer dev <dev@kechup.local> {ts + idx} +0000")
        if idx <= n_done:
            msg = f"Work for T{idx}\n\nTask: T{idx}\n"
            body_bytes = f"report for T{idx}\n".encode("utf-8")
            rel_path = f"tasks/T{idx}/REPORT.md"
        else:
            msg = f"Chore commit {idx}\n"
            body_bytes = f"filler {idx}\n".encode("utf-8")
            rel_path = "filler.txt"
        msg_bytes = msg.encode("utf-8")
        lines.append(f"data {len(msg_bytes)}")
        lines.append(msg)
        if idx > 1:
            lines.append(f"from :{idx - 1}")
        lines.append(f"M 100644 inline {rel_path}")
        lines.append(f"data {len(body_bytes)}")
        lines.append(body_bytes.decode("utf-8"))

    stream = "\n".join(lines) + "\n"
    res = subprocess.run(
        ["git", "fast-import", "--quiet"],
        cwd=str(repo),
        input=stream,
        text=True,
        capture_output=True,
    )
    assert res.returncode == 0, res.stderr
    git(repo, "checkout", "-q", "main")

    # Map commit hashes oldest-first
    commits_oldest = list(reversed(git(repo, "rev-list", "HEAD").stdout.splitlines()))
    assert len(commits_oldest) == n_commits

    # Write .kechup/tasks.json via kechup.model.save_tasks
    from kechup.model import Task, TasksFile, save_tasks

    (repo / ".kechup").mkdir(parents=True, exist_ok=True)
    tasks = {}
    for idx in range(1, n_done + 1):
        tid = f"T{idx}"
        tasks[tid] = Task(
            id=tid,
            title=f"Task {idx}",
            state="done",
            priority=2,
            owner=None,
            claimed_at=None,
            done_at="2026-11-01T00:00:00Z",
            done_commit=commits_oldest[idx - 1],
            evidence="ok",
            folder=f"tasks/{tid}",
        )
    save_tasks(repo, TasksFile(version=1, next_id=n_done + 1, tasks=tasks))
    (repo / "keche.md").write_text("# Synthetic\n", encoding="utf-8")


def test_list_and_log_git_spawn_count_bounded(tmp_path: Path, monkeypatch) -> None:
    """Performance guard: 60 done tasks and 300 commits must run `list` and `log`
    with a small, constant number of git subprocess spawns."""
    repo = tmp_path / "large_proj"
    _build_synthetic_large_repo(repo, n_done=60, n_commits=300)

    git_spawns: list[list[str]] = []
    real_run = subprocess.run

    def counting_run(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "git":
            git_spawns.append(list(cmd))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counting_run)

    # Cold `list` (empty cache)
    gitutil.clear_history_cache()
    git_spawns.clear()
    list_res = commands.list_tasks(repo, state_filter=None)
    assert len(list_res["tasks"]) == 60
    assert all(row["state"] == "done" for row in list_res["tasks"])
    assert len(git_spawns) <= 10, f"expected <= 10 git spawns for list, got {len(git_spawns)}: {git_spawns}"

    # Cold `log` (empty cache)
    gitutil.clear_history_cache()
    git_spawns.clear()
    log_res = commands.log(repo, "T30")
    assert len(log_res["entries"]) == 1
    assert len(git_spawns) <= 5, f"expected <= 5 git spawns for log, got {len(git_spawns)}: {git_spawns}"
