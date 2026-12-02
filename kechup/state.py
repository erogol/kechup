"""Done-flag and displayed-state computation (spec section 4). Computed at
read time, never stored."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from kechup import gitutil
from kechup.model import Task, TasksFile
from kechup.timeutil import now_utc, parse_iso

STORED_STATES = ("todo", "doing", "done", "dropped")
STALE_CLAIM_SECONDS = 24 * 3600


@dataclass
class DoneFlag:
    text: str | None  # None means no flag


def _reopen_commits_for_task(project_root: Path, task_id: str) -> list[str]:
    """Every commit reachable from HEAD with first line `Reopen T<n>`,
    oldest first."""
    return gitutil.commits_matching_subject(project_root, f"^Reopen {task_id}$")


def _revert_chain_odd(
    origin: str, revert_commits_by_target: dict[str, list[str]]
) -> tuple[bool, str | None]:
    """Walk the revert chain starting at `origin`. Returns (is_odd, last_revert_id).
    `revert_commits_by_target` maps a target commit id to the revert commits
    (reachable from HEAD) that target it, oldest first."""
    count = 0
    last_revert: str | None = None
    current = origin
    seen: set[str] = set()
    while True:
        candidates = [
            c for c in revert_commits_by_target.get(current, []) if c not in seen
        ]
        if not candidates:
            break
        revert_commit = candidates[0]
        seen.add(revert_commit)
        count += 1
        last_revert = revert_commit
        current = revert_commit
    return (count % 2 == 1), last_revert


def _build_revert_index(
    project_root: Path, reachable_oldest_first: list[str]
) -> dict[str, list[str]]:
    """Map target commit id -> revert commits (reachable from HEAD) that
    target it, oldest first."""
    position = {c: i for i, c in enumerate(reachable_oldest_first)}
    revert_by_target: dict[str, list[str]] = {}
    for rc in reachable_oldest_first:
        target = gitutil.revert_target(project_root, rc)
        if target is None:
            continue
        revert_by_target.setdefault(target, []).append(rc)
    for target_list in revert_by_target.values():
        target_list.sort(key=lambda c: position[c])
    return revert_by_target


def compute_done_flag(
    project_root: Path,
    tasks_file: TasksFile,
    task: Task,
    history: gitutil.HistorySnapshot | None = None,
) -> DoneFlag:
    """Spec section 4: computes the done_flag for a stored-`done` task."""
    if task.state != "done":
        return DoneFlag(None)
    done_commit = task.done_commit
    if not done_commit:
        return DoneFlag(None)
    snapshot = history if history is not None else gitutil.history_snapshot(project_root)
    if done_commit not in snapshot.commits_by_hash:
        return DoneFlag("done commit not in history")

    reopen_commits = snapshot.reopen_commits_by_task.get(task.id, ())
    reopen_ancestors = [
        c for c in reopen_commits if snapshot.is_ancestor(c, done_commit)
    ]
    reopen_boundary = reopen_ancestors[-1] if reopen_ancestors else None

    task_commits = snapshot.commits_by_task.get(task.id, ())
    candidate_commits = [
        c for c in task_commits if snapshot.is_ancestor(c, done_commit)
    ]
    if reopen_boundary is not None:
        candidate_commits = [
            c
            for c in candidate_commits
            if not snapshot.is_ancestor(c, reopen_boundary)
        ]

    revert_by_target = snapshot.revert_by_target

    for candidate in candidate_commits:
        is_odd, last_revert = _revert_chain_odd(candidate, revert_by_target)
        if is_odd and last_revert is not None:
            author = snapshot.commits_by_hash[last_revert].author
            short = gitutil.short_id(project_root, last_revert)
            return DoneFlag(f"WORK REVERTED by {short} ({author})")

    report_path = f"{task.folder}/REPORT.md"
    if not snapshot.file_in_head(report_path):
        return DoneFlag("REPORT.md missing")

    return DoneFlag(None)


@dataclass
class DisplayedState:
    state: str
    cause: str | None = None


def _claim_is_stale(task: Task) -> bool:
    if task.claimed_at is None:
        return False
    claimed = parse_iso(task.claimed_at)
    age = (now_utc() - claimed).total_seconds()
    return age > STALE_CLAIM_SECONDS


def compute_displayed_state(
    project_root: Path,
    tasks_file: TasksFile,
    task: Task,
    history: gitutil.HistorySnapshot | None = None,
) -> DisplayedState:
    """Spec section 4, checked in order."""
    if task.state == "dropped":
        return DisplayedState("dropped")

    if task.state == "done":
        flag = compute_done_flag(project_root, tasks_file, task, history=history)
        if flag.text is None:
            return DisplayedState("done")
        return DisplayedState(f"done — {flag.text}", flag.text)

    if task.block_reason:
        return DisplayedState("blocked", task.block_reason)

    if task.after:
        causes = []
        for dep_id in task.after:
            dep = tasks_file.tasks.get(dep_id)
            if dep is None:
                causes.append(f"waits for {dep_id}")
                continue
            if dep.state == "dropped":
                causes.append(f"waits for dropped {dep_id}")
            elif dep.state != "done":
                causes.append(f"waits for {dep_id}")
            else:
                dep_flag = compute_done_flag(project_root, tasks_file, dep, history=history)
                if dep_flag.text is not None:
                    causes.append(f"waits for {dep_id} (work reverted)")
        if causes:
            return DisplayedState("blocked", "; ".join(causes))

    if task.state == "doing":
        if _claim_is_stale(task):
            return DisplayedState("doing (stale)")

    return DisplayedState(task.state)


def is_displayed_blocked(project_root: Path, tasks_file: TasksFile, task: Task) -> bool:
    return compute_displayed_state(project_root, tasks_file, task).state == "blocked"
