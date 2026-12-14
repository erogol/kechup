"""Project lessons: `.kechup/lessons.json` and `kechup lesson add/list/remove`."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from kechup import gitutil, journal
from kechup.errors import KechupError
from kechup.lock import project_lock
from kechup.model import TASK_ID_RE, atomic_write_text, load_tasks
from kechup.timeutil import now_iso

LESSONS_REL = ".kechup/lessons.json"
LESSONS_SCHEMA_VERSION = 1
LESSON_MAX_CHARS = 300
LESSON_ID_RE = re.compile(r"^L(\d+)$")


def lessons_json_path(project_root: Path) -> Path:
    return project_root / LESSONS_REL


def _bad_file(msg: str) -> KechupError:
    return KechupError(3, "bad_lessons_json", f"lessons.json is invalid: {msg}")


def load_lessons(project_root: Path) -> dict[str, Any]:
    """The lessons file. A missing file means zero lessons."""
    path = lessons_json_path(project_root)
    if not path.exists():
        return {"version": LESSONS_SCHEMA_VERSION, "next_id": 1, "lessons": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise _bad_file(str(exc)) from exc
    if not isinstance(data, dict) or not isinstance(data.get("lessons"), list):
        raise _bad_file("need an object with a lessons list")
    for item in data["lessons"]:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise _bad_file("each lesson needs a string id")
        if not isinstance(item.get("text"), str):
            raise _bad_file(f"lesson {item['id']} needs a string text")
    data.setdefault("version", LESSONS_SCHEMA_VERSION)
    used = [int(m.group(1)) for i in data["lessons"] if (m := LESSON_ID_RE.match(i["id"]))]
    stored = data.get("next_id")
    data["next_id"] = max([stored if isinstance(stored, int) else 1, *(n + 1 for n in used)])
    return data


def serialize_lessons(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def validate_text(text: str) -> str:
    clean = text.strip()
    if not clean:
        raise KechupError(1, "bad_lesson", "lesson text is empty")
    if "\n" in clean or "\r" in clean:
        raise KechupError(1, "bad_lesson", "lesson text must be one line")
    if len(clean) > LESSON_MAX_CHARS:
        raise KechupError(
            1, "bad_lesson", f"lesson text must be 1-{LESSON_MAX_CHARS} chars"
        )
    return clean


def _validate_tags(tags: list[str]) -> list[str]:
    clean: list[str] = []
    for tag in tags:
        value = tag.strip()
        if not value or any(ch.isspace() for ch in value):
            raise KechupError(1, "bad_lesson", f"bad tag: {tag!r} (one word, not empty)")
        if value not in clean:
            clean.append(value)
    return clean


def _write_and_commit(
    project_root: Path, agent_id: str, data: dict[str, Any], message: str
) -> str:
    text = serialize_lessons(data)
    journal.record(project_root, agent_id, message, {LESSONS_REL: text})
    atomic_write_text(lessons_json_path(project_root), text)
    gitutil.git_add(project_root, [LESSONS_REL])
    commit_id = gitutil.commit(project_root, agent_id, message, paths=[LESSONS_REL], only=True)
    journal.clear(project_root)
    return commit_id


def add_lesson(
    project_root: Path, agent_id: str, text: str, task_id: str | None, tags: list[str]
) -> dict[str, Any]:
    from kechup.commands import begin_write

    clean = validate_text(text)
    clean_tags = _validate_tags(tags)
    if task_id is not None and not TASK_ID_RE.match(task_id):
        raise KechupError(1, "unknown_task", f"unknown task id: {task_id}")
    with project_lock(project_root):
        begin_write(project_root)
        if task_id is not None and task_id not in load_tasks(project_root).tasks:
            raise KechupError(1, "unknown_task", f"unknown task id: {task_id}")
        data = load_lessons(project_root)
        lesson_id = f"L{data['next_id']}"
        data["next_id"] += 1
        data["lessons"].append(
            {
                "id": lesson_id,
                "text": clean,
                "tags": clean_tags,
                "task": task_id,
                "by": agent_id,
                "created_at": now_iso(),
            }
        )
        message = f"Lesson add {lesson_id}\n\nTask: {task_id or 'none'}"
        commit_id = _write_and_commit(project_root, agent_id, data, message)
        return {"id": lesson_id, "commit": commit_id}


def list_lessons(project_root: Path, task_id: str | None) -> dict[str, Any]:
    data = load_lessons(project_root)
    rows = [
        {
            "id": item["id"],
            "text": item["text"],
            "tags": list(item.get("tags") or []),
            "task": item.get("task"),
            "by": item.get("by"),
            "created_at": item.get("created_at"),
        }
        for item in data["lessons"]
        if task_id is None or item.get("task") == task_id
    ]
    return {"lessons": rows}


def remove_lesson(project_root: Path, agent_id: str, lesson_id: str) -> dict[str, Any]:
    from kechup.commands import begin_write

    with project_lock(project_root):
        begin_write(project_root)
        data = load_lessons(project_root)
        kept = [item for item in data["lessons"] if item["id"] != lesson_id]
        if len(kept) == len(data["lessons"]):
            raise KechupError(1, "unknown_lesson", f"unknown lesson id: {lesson_id}")
        data["lessons"] = kept
        message = f"Lesson remove {lesson_id}\n\nTask: none"
        commit_id = _write_and_commit(project_root, agent_id, data, message)
        return {"id": lesson_id, "commit": commit_id}
