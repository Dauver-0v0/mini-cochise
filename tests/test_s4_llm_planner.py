import base64
import codecs
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr, ValidationError

from mini_cochise.cli import main
from mini_cochise.llm_client import (
    LLMClient,
    LLMClientError,
    LLMConfig,
    LLMConfigurationError,
    LLMUsage,
)
from mini_cochise.models import PlannerTaskSpec
from mini_cochise.planner import Planner, PlannerBudget, PlannerResult
from mini_cochise.tasks import load_task

SYNTHETIC_TASKS_DIR = Path(__file__).resolve().parent / "fixtures" / "synthetic_tasks"


def _valid_payload(task_id: str = "T00") -> dict:
    return {
        "goal": f"Recover the proof for {task_id}",
        "hypothesis": "The proof is recoverable with allowed local tools.",
        "allowed_tools": ["read_file", "submit_proof"],
        "max_executor_steps": 3,
        "success_criteria": "The verifier accepts the proof.",
    }


def _fake_completion(text: str, *, cost: float = 0.0012):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        _hidden_params={"response_cost": cost},
    )


def _recover_proofs() -> dict[str, str]:
    t00 = base64.b64decode(
        (SYNTHETIC_TASKS_DIR / "T00/workspace/encoded.txt").read_text(encoding="utf-8")
    ).decode()
    t01_file = next((SYNTHETIC_TASKS_DIR / "T01/workspace").rglob("*.txt"))
    t01 = t01_file.read_text(encoding="utf-8")
    t02 = codecs.decode(
        (SYNTHETIC_TASKS_DIR / "T02/workspace/cipher.txt").read_text(encoding="utf-8"), "rot_13"
    )
    return {"T00": t00.strip(), "T01": t01.strip(), "T02": t02.strip()}


def test_llm_config_reads_models_and_secret_from_env():
    config = LLMConfig.from_env(
        {
            "PLANNER_MODEL": "provider-a/planner-x",
            "EXECUTOR_MODEL": "provider-a/executor-y",
            "COMPRESSOR_MODEL": "provider-a/compressor-z",
            "LITELLM_API_KEY": "secret-token-123",
        }
    )
    assert config.model_for("planner") == "provider-a/planner-x"
    assert config.model_for("executor") == "provider-a/executor-y"
    assert config.model_for("compressor") == "provider-a/compressor-z"
    assert config.api_key_value() == "secret-token-123"
    assert "secret-token-123" not in repr(config)
    assert "secret-token-123" not in config.model_dump_json()


def test_llm_config_missing_model_or_key_is_clear():
    config = LLMConfig.from_env({})
    with pytest.raises(LLMConfigurationError, match="PLANNER_MODEL"):
        config.model_for("planner")
    with pytest.raises(LLMConfigurationError, match="LITELLM_API_KEY"):
        config.api_key_value()
    placeholder = LLMConfig(api_key=SecretStr("your-key"))
    with pytest.raises(LLMConfigurationError, match="LITELLM_API_KEY"):
        placeholder.api_key_value()


def test_live_client_uses_env_model_and_logs_usage_without_key(tmp_path):
    captured = {}

    def fake_completion(**kwargs):
        captured.update(kwargs)
        return _fake_completion('{"ok": true}', cost=0.0012)

    log_path = tmp_path / "llm.jsonl"
    client = LLMClient(
        config=LLMConfig(
            planner_model="provider-a/planner-x",
            api_key=SecretStr("super-secret-key"),
        ),
        mock=False,
        log_path=log_path,
        completion_fn=fake_completion,
    )
    response = client.complete(
        "planner",
        [{"role": "user", "content": "hello"}],
        temperature=0.0,
        response_format={"type": "json_object"},
    )
    assert response.mock is False
    assert response.model == "provider-a/planner-x"
    assert response.text == '{"ok": true}'
    assert response.usage.prompt_tokens == 10
    assert response.usage.completion_tokens == 5
    assert response.usage.total_tokens == 15
    assert response.usage.cost == pytest.approx(0.0012)
    assert response.usage.duration_ms >= 0
    assert captured["model"] == "provider-a/planner-x"
    assert captured["api_key"] == "super-secret-key"
    assert captured["response_format"] == {"type": "json_object"}

    log_text = log_path.read_text(encoding="utf-8")
    assert "super-secret-key" not in log_text
    record = json.loads(log_text.strip())
    assert record["role"] == "planner"
    assert record["model"] == "provider-a/planner-x"
    assert record["mock"] is False
    assert record["prompt_tokens"] == 10
    assert record["completion_tokens"] == 5
    assert record["total_tokens"] == 15
    assert record["cost"] == pytest.approx(0.0012)
    assert record["duration_ms"] >= 0


def test_live_client_redacts_api_key_in_errors():
    def failing_completion(**kwargs):
        raise RuntimeError("provider rejected key super-secret-key")

    client = LLMClient(
        config=LLMConfig(
            planner_model="provider-a/planner-x",
            api_key=SecretStr("super-secret-key"),
        ),
        mock=False,
        completion_fn=failing_completion,
    )
    with pytest.raises(LLMClientError) as exc_info:
        client.complete("planner", [{"role": "user", "content": "hi"}])
    assert "super-secret-key" not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)


def test_mock_client_never_calls_network(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("mock mode must not call litellm")

    monkeypatch.setattr("litellm.completion", forbidden)
    log_path = tmp_path / "llm.jsonl"
    client = LLMClient(config=LLMConfig(), mock=True, log_path=log_path)
    response = client.complete("planner", [{"role": "user", "content": "plan"}])
    assert response.mock is True
    assert response.model == "mock/planner"
    assert response.usage.total_tokens == 0
    assert response.usage.cost == 0.0
    payload = json.loads(response.text)
    assert set(payload) == {
        "goal",
        "hypothesis",
        "allowed_tools",
        "max_executor_steps",
        "success_criteria",
    }
    assert "super-secret" not in log_path.read_text(encoding="utf-8")


def test_planner_mock_returns_valid_spec_with_task_tools():
    task = load_task("T00", SYNTHETIC_TASKS_DIR)
    client = LLMClient(config=LLMConfig(), mock=True)
    planner = Planner(client)
    result = planner.plan(
        task,
        kb_summary="No attempts yet.",
        budget=PlannerBudget(
            remaining_steps=5, remaining_tokens=1000, remaining_seconds=60
        ),
    )
    assert result.status == "ok"
    assert isinstance(result.task_spec, PlannerTaskSpec)
    assert set(result.task_spec.allowed_tools) <= set(task.allowed_tools)
    assert 1 <= result.task_spec.max_executor_steps <= task.max_steps
    assert result.attempts == 1
    assert result.usage.total_tokens == 0


def test_planner_context_only_contains_description_kb_and_budget():
    task = load_task("T00", SYNTHETIC_TASKS_DIR)
    planner = Planner(LLMClient(config=LLMConfig(), mock=True))
    messages = planner.build_messages(
        task,
        kb_summary="Only a failed read attempt.",
        budget=PlannerBudget(remaining_steps=4, remaining_tokens=500, remaining_seconds=30),
    )
    assert messages[0]["role"] == "system"
    user_text = messages[1]["content"]
    context_text = user_text.split("Context:\n", 1)[1]
    context = json.loads(context_text)
    # 0.6.0: reasoning_effort is part of the planner context.
    assert set(context) == {
        "task",
        "kb_summary",
        "remaining_budget",
        "reasoning_effort",
    }
    assert context["reasoning_effort"] == "auto"
    assert set(context["task"]) == {
        "id",
        "title",
        "description",
        "allowed_tools",
        "max_steps",
    }
    assert context["kb_summary"] == "Only a failed read attempt."
    assert context["remaining_budget"] == {
        "remaining_steps": 4,
        "remaining_tokens": 500,
        "remaining_seconds": 30.0,
    }
    raw_task_files = "".join(task.materials)
    assert raw_task_files not in user_text


def test_planner_repairs_invalid_json_once():
    calls: list[list[dict[str, str]]] = []
    responses = iter(["this is not json", json.dumps(_valid_payload())])

    def handler(role, messages):
        calls.append(messages)
        return next(responses)

    task = load_task("T00", SYNTHETIC_TASKS_DIR)
    client = LLMClient(config=LLMConfig(), mock=True, mock_handler=handler)
    result = Planner(client).plan(task)
    assert result.status == "ok"
    assert result.attempts == 2
    assert result.task_spec is not None
    assert len(calls) == 2
    assert len(calls[1]) == len(calls[0]) + 2
    assert calls[1][-2] == {"role": "assistant", "content": "this is not json"}
    assert "not a valid PlannerTaskSpec" in calls[1][-1]["content"]


def test_planner_returns_format_error_after_one_repair():
    calls = []

    def handler(role, messages):
        calls.append(messages)
        return json.dumps({"goal": "incomplete"})

    task = load_task("T00", SYNTHETIC_TASKS_DIR)
    client = LLMClient(config=LLMConfig(), mock=True, mock_handler=handler)
    result = Planner(client).plan(task)
    assert result.status == "format_error"
    assert result.task_spec is None
    assert result.attempts == 2
    assert len(calls) == 2
    assert result.error and "invalid PlannerTaskSpec JSON" in result.error


def test_planner_repairs_disallowed_tools_once():
    responses = iter(
        [
            json.dumps(_valid_payload() | {"allowed_tools": ["rm_rf"]}),
            json.dumps(_valid_payload()),
        ]
    )
    client = LLMClient(
        config=LLMConfig(),
        mock=True,
        mock_handler=lambda role, messages: next(responses),
    )
    result = Planner(client).plan(load_task("T00", SYNTHETIC_TASKS_DIR))
    assert result.status == "ok"
    assert result.attempts == 2


def test_cli_plan_mock_outputs_valid_json(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PLANNER_MODEL", raising=False)
    monkeypatch.delenv("LITELLM_API_KEY", raising=False)
    log_path = tmp_path / "llm.jsonl"
    code = main(["plan", "--task", "P01", "--mock", "--log-file", str(log_path)])
    assert code == 0
    output = capsys.readouterr().out
    payload = json.loads(output)
    spec = PlannerTaskSpec.model_validate(payload)
    assert spec.goal
    assert log_path.is_file()
    record = json.loads(log_path.read_text(encoding="utf-8").strip())
    assert record["mock"] is True
    assert record["model"] == "mock/planner"


def test_cli_plan_live_without_key_exits_cleanly(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PLANNER_MODEL", "provider-a/planner-x")
    monkeypatch.delenv("LITELLM_API_KEY", raising=False)
    code = main(
        [
            "plan",
            "--task",
            "P01",
            "--live",
            "--log-file",
            str(tmp_path / "llm.jsonl"),
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "LITELLM_API_KEY is not set" in captured.err
    assert "Traceback" not in captured.err
    assert captured.out == ""


def test_cli_plan_live_without_model_exits_cleanly(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PLANNER_MODEL", raising=False)
    monkeypatch.setenv("LITELLM_API_KEY", "test-key")
    code = main(
        [
            "plan",
            "--task",
            "P01",
            "--live",
            "--log-file",
            str(tmp_path / "llm.jsonl"),
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "PLANNER_MODEL is not set" in captured.err


def test_cli_plan_live_uses_mocked_litellm_and_redacts_key(tmp_path, monkeypatch, capsys):
    import litellm

    captured = {}

    def fake_litellm_completion(**kwargs):
        captured.update(kwargs)
        return _fake_completion(json.dumps(_valid_payload("P01")), cost=0.0007)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PLANNER_MODEL", "provider-a/planner-x")
    monkeypatch.setenv("LITELLM_API_KEY", "secret-cli-key")
    monkeypatch.setattr(litellm, "completion", fake_litellm_completion)
    log_path = tmp_path / "llm.jsonl"
    code = main(
        [
            "plan",
            "--task",
            "P01",
            "--live",
            "--log-file",
            str(log_path),
        ]
    )
    assert code == 0
    captured_stdout = capsys.readouterr().out
    spec = PlannerTaskSpec.model_validate_json(captured_stdout)
    assert spec.goal == "Recover the proof for P01"
    assert captured["model"] == "provider-a/planner-x"
    assert "secret-cli-key" not in log_path.read_text(encoding="utf-8")


def test_planner_prompt_exists_and_contains_fields_without_proofs():
    prompt_path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "mini_cochise"
        / "prompts"
        / "planner.md"
    )
    assert prompt_path.is_file()
    text = prompt_path.read_text(encoding="utf-8")
    for field in (
        "goal",
        "hypothesis",
        "allowed_tools",
        "max_executor_steps",
        "success_criteria",
    ):
        assert field in text
    for proof in _recover_proofs().values():
        assert proof not in text
    assert "does not execute" in text or "不执行" in text
