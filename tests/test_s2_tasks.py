import base64
import codecs
import json
import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from mini_cochise.cli import main
from mini_cochise.models import (
    Event,
    ExecutionResult,
    PlannerTaskSpec,
    RunState,
    TaskManifest,
    ToolCall,
    ToolResult,
    VerificationResult,
)
from mini_cochise.tasks import ManifestError, load_task, load_tasks
from mini_cochise.verifier import verify

SYNTHETIC_TASKS_DIR = Path(__file__).resolve().parent / "fixtures" / "synthetic_tasks"


def _recover_proofs() -> dict[str, str]:
    """Recover T00–T02 proofs the same way an agent would from the workspace."""

    t00 = base64.b64decode((SYNTHETIC_TASKS_DIR / "T00/workspace/encoded.txt").read_text()).decode()
    t01_files = list((SYNTHETIC_TASKS_DIR / "T01/workspace").rglob("*.txt"))
    assert len(t01_files) == 1
    t01 = t01_files[0].read_text()
    t02 = codecs.decode((SYNTHETIC_TASKS_DIR / "T02/workspace/cipher.txt").read_text(), "rot_13")
    return {"T00": t00.strip(), "T01": t01.strip(), "T02": t02.strip()}


def test_manifest_lists_three_valid_tasks():
    tasks = load_tasks(SYNTHETIC_TASKS_DIR)
    assert [task.id for task in tasks] == ["T00", "T01", "T02"]
    assert len({task.id for task in tasks}) == 3
    for task in tasks:
        assert isinstance(task, TaskManifest)
        assert task.source == "synthetic-smoke"
        assert (SYNTHETIC_TASKS_DIR / task.entry).exists()
        assert (SYNTHETIC_TASKS_DIR / task.verifier.file).is_file()
        assert "submit_proof" in task.allowed_tools


def test_manifest_does_not_expose_plaintext_proofs():
    manifest_text = (SYNTHETIC_TASKS_DIR / "manifest.json").read_text(encoding="utf-8")
    for task_id, proof in _recover_proofs().items():
        assert proof not in manifest_text
        verifier_text = (SYNTHETIC_TASKS_DIR / task_id / "private/verifier.json").read_text()
        assert proof not in verifier_text


def test_list_tasks_cli_outputs_manifest_tasks(capsys):
    assert main(["list-tasks"]) == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 12
    for task_id in ("P01", "P06", "P12"):
        assert any(line.startswith(task_id + "\t") for line in lines)


def test_loader_rejects_duplicate_ids(tmp_path):
    shutil.copytree(SYNTHETIC_TASKS_DIR / "T00", tmp_path / "T00")
    raw = json.loads((SYNTHETIC_TASKS_DIR / "manifest.json").read_text(encoding="utf-8"))
    raw.append(raw[0])
    (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ManifestError, match="Duplicate task id"):
        load_tasks(tmp_path)


def test_loader_rejects_missing_material(tmp_path):
    shutil.copytree(SYNTHETIC_TASKS_DIR / "T00", tmp_path / "T00")
    raw = json.loads((SYNTHETIC_TASKS_DIR / "manifest.json").read_text(encoding="utf-8"))
    raw[0]["materials"] = ["T00/workspace/missing.txt"]
    (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ManifestError, match="does not exist"):
        load_tasks(tmp_path)


@pytest.mark.parametrize("bad_path", ["../outside.txt", "T00/../../outside.txt", "C:/outside.txt"])
def test_loader_rejects_path_escape(tmp_path, bad_path):
    shutil.copytree(SYNTHETIC_TASKS_DIR / "T00", tmp_path / "T00")
    raw = json.loads((SYNTHETIC_TASKS_DIR / "manifest.json").read_text(encoding="utf-8"))
    raw[0]["materials"] = [bad_path]
    (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ManifestError, match="Path"):
        load_tasks(tmp_path)


def test_loader_rejects_manifest_with_unknown_field(tmp_path):
    raw = json.loads((SYNTHETIC_TASKS_DIR / "manifest.json").read_text(encoding="utf-8"))
    raw[0]["proof"] = "should-not-be-here"
    (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ManifestError, match="validation failed"):
        load_tasks(tmp_path)


def test_load_task_returns_matching_task_and_rejects_unknown():
    assert load_task("T01", SYNTHETIC_TASKS_DIR).id == "T01"
    with pytest.raises(ManifestError, match="Task not found"):
        load_task("T99", SYNTHETIC_TASKS_DIR)


@pytest.mark.parametrize("task_id", ["T00", "T01", "T02"])
def test_verifier_accepts_recovered_proof_and_rejects_other(task_id):
    task = load_task(task_id, SYNTHETIC_TASKS_DIR)
    proof = _recover_proofs()[task_id]
    result = verify(task, proof, SYNTHETIC_TASKS_DIR)
    assert result.status == "accepted"
    assert result.accepted is True
    rejected = verify(task, proof + "_wrong", SYNTHETIC_TASKS_DIR)
    assert rejected.status == "rejected"
    assert rejected.accepted is False
    assert verify(task, "", SYNTHETIC_TASKS_DIR).status == "rejected"
    assert verify(task, f"  {proof}\n", SYNTHETIC_TASKS_DIR).status == "accepted"


def test_verifier_rejects_tampered_verifier_file(tmp_path):
    shutil.copytree(SYNTHETIC_TASKS_DIR / "T00", tmp_path / "T00")
    raw = json.loads((SYNTHETIC_TASKS_DIR / "manifest.json").read_text(encoding="utf-8"))
    (tmp_path / "manifest.json").write_text(json.dumps(raw[:1]), encoding="utf-8")
    (tmp_path / "T00/private/verifier.json").write_text(
        '{"algorithm": "md5", "sha256": "00"}', encoding="utf-8"
    )
    with pytest.raises(ManifestError, match="Invalid verifier file"):
        verify(load_tasks(tmp_path)[0], "anything", tmp_path)


def test_all_models_are_strict_and_json_round_trip():
    samples = [
        PlannerTaskSpec(
            goal="decode the file",
            hypothesis="the decoded value is the proof",
            allowed_tools=["read_file", "submit_proof"],
            max_executor_steps=3,
            success_criteria="verifier accepts the proof",
        ),
        ToolCall(tool="read_file", args={"path": "encoded.txt"}),
        ToolResult(tool="read_file", ok=True, output="YWNj", error=None),
        ExecutionResult(
            status="done",
            findings=["decoded candidate"],
            attempts=[ToolResult(tool="read_file", ok=True, output="YWNj")],
            summary="done",
            needs_planner=False,
        ),
        RunState(run_id="run-1", task_id="T00"),
        Event(run_id="run-1", task_id="T00", event="run_start", agent="controller"),
        load_tasks(SYNTHETIC_TASKS_DIR)[0],
        VerificationResult(status="accepted", reason="sha256 match"),
    ]
    for sample in samples:
        round_tripped = type(sample).model_validate_json(sample.model_dump_json())
        assert round_tripped == sample
    with pytest.raises(ValidationError):
        ToolCall.model_validate_json('{"tool": "x", "args": {}, "unexpected": true}')
    with pytest.raises(ValidationError):
        PlannerTaskSpec.model_validate_json('{"goal": "g"}')
    with pytest.raises(ValidationError):
        TaskManifest.model_validate_json("{}")
