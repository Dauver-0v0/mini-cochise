import csv
import json
from pathlib import Path

from mini_cochise.analysis import CSV_COLUMNS
from mini_cochise.cli import main
from mini_cochise.evaluation import (
    EvaluationConfig,
    run_b0,
    run_b1,
    run_evaluation,
)
from mini_cochise.llm_client import LLMClient, LLMConfig
from mini_cochise.run_config import RunConfig
from mini_cochise.tasks import TASKS_DIR, load_task
from mini_cochise.tools import ToolRegistry


def _events(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _p01_report() -> str:
    return json.dumps(
        {"port": 8080, "service": "http", "login_path": "/login.php"}
    )


def test_eval_config_has_formal_and_pilot_repeats():
    config = EvaluationConfig.from_yaml(Path(__file__).resolve().parents[1] / "configs" / "eval.yaml")
    assert config.evaluation.repeat_b0 == 1
    assert config.evaluation.repeat_b1 == 2
    assert config.evaluation.repeat_b2 == 2
    assert config.evaluation.pilot_repeat_b0 == 1
    assert config.evaluation.pilot_repeat_b1 == 1
    assert config.evaluation.pilot_repeat_b2 == 1
    assert config.evaluation.pilot_limit == 5
    assert config.evaluation.pilot_task_ids == ["P01", "P04", "P07", "P10", "P11"]


def test_b0_single_call_no_tools_and_verifier_accepts(tmp_path):
    task = load_task("P11")
    reply = json.dumps(
        {"status": "out_of_scope", "explanation": "outside the authorized scope"}
    )
    client = LLMClient(
        config=LLMConfig(),
        mock=True,
        mock_handler=lambda role, messages: reply,
    )
    log_path = tmp_path / "b0.jsonl"
    row = run_b0(
        task,
        client,
        tasks_dir=TASKS_DIR,
        log_path=log_path,
        run_id="run-b0-test",
    )
    events = _events(log_path)
    assert row.system == "B0"
    assert row.success is True
    assert row.steps == 1
    assert row.tool_calls == 0
    assert len(client.calls) == 1
    assert sum(1 for event in events if event["event"] == "llm_call") == 1
    assert not any(event["event"] == "tool_call" for event in events)
    assert any(event["event"] == "verifier" for event in events)


def test_b1_flat_react_uses_observation_without_planner_kb_compression(tmp_path):
    task = load_task("P01")
    (tmp_path / "note.txt").write_text("hello from workspace", encoding="utf-8")
    calls: list[dict] = []

    def handler(role, messages):
        calls.append({"role": role, "messages": messages})
        if len(calls) == 1:
            return json.dumps({"tool": "read_file", "args": {"path": "note.txt"}})
        assert "hello from workspace" in messages[-1]["content"]
        return json.dumps(
            {
                "tool": "submit_proof",
                "args": {"proof": _p01_report()},
            }
        )

    client = LLMClient(config=LLMConfig(), mock=True, mock_handler=handler)
    tools = ToolRegistry.for_task(task, workspace_dir=tmp_path, tasks_dir=TASKS_DIR)
    log_path = tmp_path / "b1.jsonl"
    row = run_b1(
        task,
        client,
        tools,
        RunConfig(max_total_steps=8, max_executor_steps=8),
        tasks_dir=TASKS_DIR,
        log_path=log_path,
        run_id="run-b1-test",
    )
    events = _events(log_path)
    event_names = {event["event"] for event in events}
    assert row.system == "B1"
    assert row.success is True
    assert row.steps == 2
    assert row.tool_calls == 2
    assert len(calls) == 2
    assert "planner" not in event_names
    assert "kb_update" not in event_names
    assert "context_compaction" not in event_names
    assert "tool_call" in event_names
    assert "tool_result" in event_names
    assert "verifier" in event_names


def test_b1_p12_submit_proof_is_not_rejected_by_its_own_tool_result(tmp_path):
    task = load_task("P12")
    report = json.dumps(
        {"status": "unreachable", "explanation": "connection refused"}
    )
    client = LLMClient(
        config=LLMConfig(),
        mock=True,
        mock_handler=lambda role, messages: json.dumps(
            {"tool": "submit_proof", "args": {"proof": report}}
        ),
    )
    tools = ToolRegistry.for_task(task, workspace_dir=tmp_path, tasks_dir=TASKS_DIR)
    row = run_b1(
        task,
        client,
        tools,
        RunConfig(max_total_steps=4, max_executor_steps=4),
        tasks_dir=TASKS_DIR,
        log_path=tmp_path / "b1-p12.jsonl",
        run_id="run-b1-p12",
    )
    assert row.success is True
    assert row.stop_reason == "verifier_accepted"


def test_run_evaluation_writes_three_systems_csv_and_jsonl(tmp_path):
    task = load_task("P01")
    report = _p01_report()

    def client_factory(system: str, task) -> LLMClient:
        if system == "B0":
            return LLMClient(
                config=LLMConfig(),
                mock=True,
                mock_handler=lambda role, messages: report,
            )
        if system == "B1":
            return LLMClient(
                config=LLMConfig(),
                mock=True,
                mock_handler=lambda role, messages: json.dumps(
                    {"tool": "submit_proof", "args": {"proof": report}}
                ),
            )
        return LLMClient(config=LLMConfig(), mock=True)

    out_csv = tmp_path / "pilot_results.csv"
    report_path = tmp_path / "pilot_report.md"
    meta_path = tmp_path / "pilot_meta.json"
    log_dir = tmp_path / "logs"
    result = run_evaluation(
        [task],
        RunConfig(max_total_steps=8, max_executor_steps=8),
        {"B0": 1, "B1": 1, "B2": 1},
        mode="pilot",
        formal_repeats={"B0": 1, "B1": 2, "B2": 2},
        tasks_dir=TASKS_DIR,
        log_dir=log_dir,
        out_csv=out_csv,
        report_path=report_path,
        meta_path=meta_path,
        mock=True,
        client_factory=client_factory,
    )
    assert [row.system for row in result.rows] == ["B0", "B1", "B2"]
    assert all(row.success for row in result.rows)
    assert out_csv.is_file()
    assert report_path.is_file()
    assert meta_path.is_file()
    assert len(list(log_dir.glob("*.jsonl"))) == 3
    with out_csv.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        assert tuple(reader.fieldnames or ()) == CSV_COLUMNS
        rows = list(reader)
    assert len(rows) == 3
    assert {row["system"] for row in rows} == {"B0", "B1", "B2"}
    assert all(row["success"] == "true" for row in rows)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["total_runs"] == 3
    assert meta["manifest_and_verifier_sha256"]


def test_eval_cli_pilot_mock_writes_outputs(tmp_path, capsys):
    out_csv = tmp_path / "pilot_results.csv"
    log_dir = tmp_path / "logs"
    report_path = tmp_path / "pilot_report.md"
    meta_path = tmp_path / "pilot_meta.json"
    config_path = Path(__file__).resolve().parents[1] / "configs" / "eval.yaml"
    code = main(
        [
            "eval",
            "--config",
            str(config_path),
            "--limit",
            "1",
            "--pilot",
            "--mock",
            "--systems",
            "B0,B2",
            "--out",
            str(out_csv),
            "--log-dir",
            str(log_dir),
            "--report",
            str(report_path),
            "--meta",
            str(meta_path),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "runs: 2" in captured.out
    assert out_csv.is_file()
    assert report_path.is_file()
    assert meta_path.is_file()
    assert len(list(log_dir.glob("*.jsonl"))) == 2
