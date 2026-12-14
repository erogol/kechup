"""`kechup search`: read-only BM25 over tasks, lessons, and REPORT.md sections."""

from __future__ import annotations

from pathlib import Path

from conftest import git, run_kechup

from kechup.search import TABLE_SNIPPET_CHARS, make_snippet, tokenize


def _fixture(project: Path) -> None:
    run_kechup(["add", "task", "Tune the vocoder sample rate"], cwd=project, agent="agent-1")
    run_kechup(["add", "task", "Speed up decode with CUDA graphs"], cwd=project, agent="agent-1")
    run_kechup(["claim", "T2"], cwd=project, agent="agent-1")
    run_kechup(["note", "T2", "graph capture cut decode time by 9 ms"], cwd=project, agent="agent-1")
    run_kechup(
        ["lesson", "add", "Never compile the phrase encoder with dynamic shapes.", "--tag", "compile"],
        cwd=project,
        agent="agent-1",
    )
    report = project / "tasks" / "T1-tune-the-vocoder-sample-rate" / "REPORT.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    rows = "\n".join(f"| arm{i} | {40 + i}.1 ms | {i}.25 | pass |" for i in range(30))
    report.write_text(
        "# T1 report\n\nIntro text.\n\n## Verdict\n\nKeep 24 kHz for the vocoder.\n\n"
        "## Latency table\n\n| arm | TTFA | delta | gate |\n|---|---|---|---|\n" + rows + "\n",
        encoding="utf-8",
    )
    git(project, "add", "tasks")
    git(project, "commit", "-m", "report")


def test_search_ranks_and_json_shape(new_project: Path) -> None:
    _fixture(new_project)
    head = git(new_project, "rev-parse", "HEAD").stdout
    result = run_kechup(["search", "phrase encoder compile"], cwd=new_project)
    assert result.exit_code == 0, result.stderr
    data = result.json["data"]
    assert set(data) == {"query", "doc_count", "latency_ms", "results"}
    top = data["results"][0]
    assert set(top) == {"rank", "kind", "source", "score", "snippet"}
    assert (top["rank"], top["kind"], top["source"]) == (1, "lesson", "L1")
    assert "dynamic shapes" in top["snippet"]

    task_hit = run_kechup(["search", "graph capture decode"], cwd=new_project).json["data"]
    assert task_hit["results"][0]["source"] == "T2"

    report_hit = run_kechup(["search", "vocoder verdict 24 kHz"], cwd=new_project).json["data"]
    first = report_hit["results"][0]
    assert first["kind"] == "report"
    assert first["source"] == "tasks/T1-tune-the-vocoder-sample-rate/REPORT.md:5 # Verdict"
    assert git(new_project, "rev-parse", "HEAD").stdout == head


def test_search_limit_and_human_output(new_project: Path) -> None:
    _fixture(new_project)
    data = run_kechup(["search", "vocoder", "--limit", "1"], cwd=new_project).json["data"]
    assert len(data["results"]) == 1
    human = run_kechup(["search", "vocoder"], cwd=new_project, as_json=False)
    assert human.exit_code == 0
    assert human.stdout.startswith("1. ")
    bad = run_kechup(["search", "vocoder", "--limit", "0"], cwd=new_project)
    assert bad.exit_code == 1
    assert bad.json["error"]["code"] == "bad_limit"


def test_table_snippet_keeps_header_and_long_budget(new_project: Path) -> None:
    _fixture(new_project)
    data = run_kechup(["search", "TTFA latency table arm29"], cwd=new_project).json["data"]
    hit = next(r for r in data["results"] if r["source"].endswith("# Latency table"))
    assert hit["snippet"].startswith("| arm | TTFA | delta | gate |")
    assert 480 < len(hit["snippet"]) <= TABLE_SNIPPET_CHARS


def test_plain_snippet_budget() -> None:
    body = "\n".join(f"line {i} " + "word " * 20 for i in range(20))
    assert len(make_snippet(body, {"line"})) <= 480


def test_search_empty_project(new_project: Path) -> None:
    result = run_kechup(["search", "anything"], cwd=new_project)
    assert result.exit_code == 0, result.stderr
    assert result.json["data"]["results"] == []
    human = run_kechup(["search", "anything"], cwd=new_project, as_json=False)
    assert human.stdout.strip() == "no match"


def test_search_needs_no_agent_id(new_project: Path) -> None:
    _fixture(new_project)
    assert run_kechup(["search", "vocoder"], cwd=new_project, agent=None).exit_code == 0


def test_tokenize_splits_compound_terms() -> None:
    terms = tokenize("cfg_batch_mult flashAttn v220 graphs")
    assert {"cfg_batch_mult", "cfg", "batch", "mult", "flashattn", "flash", "attn", "v220", "graph"} <= set(terms)
