"""Command-line entry point for Mini Cochise."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from dotenv import load_dotenv

from . import __version__
from .analysis import AnalysisError, analyze_paths, replay_file
from .controller import make_run_id, run_task
from .evaluation import (
    EVAL_DIR,
    EvaluationConfig,
    EvaluationError,
    format_evaluation,
    run_evaluation,
)
from .executor import ExecutorError
from .lab import (
    ATTACKER_WORKSPACE,
    PROJECT_ROOT,
    CommandTimeout,
    LabError,
    LabLog,
    VmLabConfig,
    VmLabEnvironment,
)
from .lab_smoke import format_lab_smoke, run_lab_smoke
from .llm_client import LLMClient, LLMConfig, LLMConfigurationError
from .planner import Planner, PlannerBudget, PlannerError
from .run_config import RunConfig, RunConfigError
from .tasks import TASKS_DIR, ManifestError, load_task, load_tasks
from .tools import ToolRegistry
from .tool_onboarding import GitHubToolService

SUBCOMMANDS = (
    ("list-tasks", "List tasks in tasks/manifest.json"),
    ("lab-smoke", "Smoke-test the target VM, attacker container and isolation"),
    ("plan", "Ask the planner for the next task spec"),
    ("run", "Run one task"),
    ("replay", "Replay a run log"),
    ("analyze", "Analyze run logs"),
    ("serve", "Serve the local web API"),
    ("eval", "Run evaluation"),
)


def _not_implemented(args: argparse.Namespace) -> int:
    print(f"{args.name}: not implemented")
    return 0


def _serve(args: argparse.Namespace) -> int:
    load_dotenv(dotenv_path=Path.cwd() / ".env", override=False)
    try:
        import uvicorn

        from .api import app

        uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
    except (ImportError, OSError) as exc:
        print(f"serve: {exc}", file=sys.stderr)
        return 1
    return 0


def _list_tasks(args: argparse.Namespace) -> int:
    try:
        tasks = load_tasks()
    except ManifestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for task in tasks:
        print(f"{task.id}\t{task.difficulty}\t{task.title}")
    return 0


def _lab_smoke(args: argparse.Namespace) -> int:
    load_dotenv(dotenv_path=Path.cwd() / ".env", override=False)
    try:
        config = VmLabConfig.from_env()
    except LabError as exc:
        print(f"lab-smoke: {exc}", file=sys.stderr)
        return 2
    if args.timeout is not None and args.timeout < 0:
        print("lab-smoke: --timeout must be >= 0", file=sys.stderr)
        return 2
    log = LabLog(Path(args.log_file))
    env = VmLabEnvironment(config, logger=log)
    try:
        report = run_lab_smoke(env, timeout_s=args.timeout)
    except (LabError, CommandTimeout, ValueError) as exc:
        log.write(
            "lab_smoke",
            network="attacker->target",
            result="error",
            detail={"error": str(exc)},
        )
        print(f"lab-smoke: {exc}", file=sys.stderr)
        return 1
    print(format_lab_smoke(report))
    return 0 if report.healthy else 1


def _plan(args: argparse.Namespace) -> int:
    load_dotenv(dotenv_path=Path.cwd() / ".env", override=False)
    try:
        task = load_task(args.task)
    except ManifestError as exc:
        print(f"plan: {exc}", file=sys.stderr)
        return 1
    config = LLMConfig.from_env()
    if args.live:
        try:
            config.model_for("planner")
            config.api_key_value()
        except LLMConfigurationError as exc:
            print(f"plan: {exc}", file=sys.stderr)
            return 2
    client = LLMClient(
        config=config,
        mock=args.mock,
        log_path=Path(args.log_file),
    )
    try:
        planner = Planner(client)
    except PlannerError as exc:
        print(f"plan: {exc}", file=sys.stderr)
        return 1
    try:
        budget = PlannerBudget(
            remaining_steps=_env_int("MAX_TOTAL_STEPS", 25),
            remaining_tokens=_env_int("MAX_RUN_TOKENS", 120000),
            remaining_seconds=_env_float("MAX_RUN_SECONDS", 900.0),
        )
    except LLMConfigurationError as exc:
        print(f"plan: {exc}", file=sys.stderr)
        return 2
    try:
        service = GitHubToolService()
        result = planner.plan(
            task,
            kb_summary="No prior attempts.",
            budget=budget,
            external_tools=service.planner_capabilities(),
        )
    except LLMConfigurationError as exc:
        print(f"plan: {exc}", file=sys.stderr)
        return 2
    if result.status != "ok" or result.task_spec is None:
        print(f"plan: {result.status}: {result.error or 'unknown error'}", file=sys.stderr)
        return 1
    print(result.task_spec.model_dump_json(indent=2))
    return 0


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(0, int(raw))
    except ValueError as exc:
        raise LLMConfigurationError(f"{name} must be an integer") from exc


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(0.0, float(raw))
    except ValueError as exc:
        raise LLMConfigurationError(f"{name} must be a number") from exc


def _run(args: argparse.Namespace) -> int:
    load_dotenv(dotenv_path=Path.cwd() / ".env", override=False)
    try:
        task = load_task(args.task)
        config = RunConfig.from_yaml(args.config).with_max_steps(args.max_steps)
    except (ManifestError, RunConfigError) as exc:
        print(f"run: {exc}", file=sys.stderr)
        return 1
    llm_config = LLMConfig.from_env()
    if args.live:
        try:
            llm_config.model_for("planner")
            llm_config.model_for("executor")
            llm_config.api_key_value()
        except LLMConfigurationError as exc:
            print(f"run: {exc}", file=sys.stderr)
            return 2
    if args.reset:
        try:
            lab = VmLabEnvironment(
                VmLabConfig.from_env(),
                logger=LabLog(PROJECT_ROOT / "logs" / "lab.jsonl"),
            )
            lab.reset()
        except (LabError, CommandTimeout) as exc:
            print(f"run: lab reset failed: {exc}", file=sys.stderr)
            return 1
    client = LLMClient(config=llm_config, mock=args.mock, log_path=None)
    run_id = make_run_id()
    staged_run_dir: Path | None = None
    if task.target is None:
        staged_run_dir = ATTACKER_WORKSPACE / "runs" / run_id
        if staged_run_dir.exists():
            shutil.rmtree(staged_run_dir, ignore_errors=True)
        staged_run_dir.mkdir(parents=True, exist_ok=True)
        task_workspace = TASKS_DIR / task.id / "workspace"
        if task_workspace.is_dir():
            shutil.copytree(task_workspace, staged_run_dir, dirs_exist_ok=True)
        workspace_dir = staged_run_dir
        container_workspace: str | None = f"/workspace/runs/{run_id}"
    else:
        workspace_dir = ATTACKER_WORKSPACE
        container_workspace = None
    tools = ToolRegistry.for_task(
        task,
        workspace_dir=workspace_dir,
        tasks_dir=TASKS_DIR,
        container_workspace=container_workspace,
        external_service=GitHubToolService(),
    )
    try:
        report = run_task(
            task,
            config,
            client,
            tools,
            tasks_dir=TASKS_DIR,
            log_file=args.log_file,
            run_id=run_id,
        )
    except (
        PlannerError,
        ExecutorError,
        LLMConfigurationError,
        RunConfigError,
        ManifestError,
    ) as exc:
        print(f"run: {exc}", file=sys.stderr)
        return 1
    finally:
        if staged_run_dir is not None:
            shutil.rmtree(staged_run_dir, ignore_errors=True)
    print(f"run_id: {report.run_id}")
    print(f"task: {report.task_id}  mode: {'mock' if args.mock else 'live'}")
    print(f"success: {report.success}")
    print(f"stop_reason: {report.stop_reason}")
    print(f"planner_rounds: {report.planner_rounds}")
    print(f"steps_used: {report.steps_used}  tool_calls: {report.tool_calls}")
    print(
        "tokens: "
        f"prompt={report.prompt_tokens} completion={report.completion_tokens} "
        f"total={report.total_tokens} cost={report.cost:.6f}"
    )
    print(f"duration_s: {report.duration_s}")
    print(f"log_file: {report.log_file}")
    if report.summary:
        print(f"summary: {report.summary}")
    return 0 if report.success else 1


def _replay(args: argparse.Namespace) -> int:
    try:
        output = replay_file(args.log_file)
    except AnalysisError as exc:
        print(f"replay: {exc}", file=sys.stderr)
        return 1
    print(output)
    return 0


def _analyze(args: argparse.Namespace) -> int:
    try:
        summary = analyze_paths(args.input, out_csv=args.out)
    except AnalysisError as exc:
        print(f"analyze: {exc}", file=sys.stderr)
        return 1
    print(f"runs: {summary.runs}")
    print(f"success_count: {summary.success_count}")
    print(f"success_rate: {summary.success_rate:.4f}")
    print(f"avg_steps: {summary.avg_steps}")
    print(f"avg_tool_calls: {summary.avg_tool_calls}")
    print(f"avg_tokens: {summary.avg_tokens}")
    print(f"avg_duration: {summary.avg_duration}")
    print(f"estimated_cost: {summary.estimated_cost:.8f}")
    print(f"avg_cost: {summary.avg_cost:.8f}")
    print(f"human_interventions: {summary.human_interventions}")
    print(f"human_intervention_rate: {summary.human_intervention_rate:.4f}")
    print(f"failure_types: {json.dumps(summary.failure_types, ensure_ascii=False)}")
    if summary.csv_path:
        print(f"csv: {summary.csv_path}")
    return 0


def _eval(args: argparse.Namespace) -> int:
    load_dotenv(dotenv_path=Path.cwd() / ".env", override=False)
    try:
        eval_config = EvaluationConfig.from_yaml(args.config)
        all_tasks = load_tasks(TASKS_DIR)
    except (EvaluationError, ManifestError) as exc:
        print(f"eval: {exc}", file=sys.stderr)
        return 2
    settings = eval_config.evaluation
    pilot = bool(args.pilot)
    mode = "pilot" if pilot else "formal"
    if pilot:
        by_id = {task.id: task for task in all_tasks}
        missing = [task_id for task_id in settings.pilot_task_ids if task_id not in by_id]
        if missing:
            print(f"eval: unknown pilot task ids: {', '.join(missing)}", file=sys.stderr)
            return 2
        pilot_tasks = [by_id[task_id] for task_id in settings.pilot_task_ids]
        limit = (
            args.limit
            if args.limit is not None
            else min(settings.pilot_limit, len(pilot_tasks))
        )
        if limit < 1 or limit > len(pilot_tasks):
            print(
                f"eval: pilot --limit must be between 1 and {len(pilot_tasks)}",
                file=sys.stderr,
            )
            return 2
        tasks = pilot_tasks[:limit]
    else:
        limit = args.limit if args.limit is not None else len(all_tasks)
        if limit < 1 or limit > len(all_tasks):
            print(
                f"eval: --limit must be between 1 and {len(all_tasks)}",
                file=sys.stderr,
            )
            return 2
        tasks = all_tasks[:limit]
    formal_repeats = {
        "B0": settings.repeat_b0,
        "B1": settings.repeat_b1,
        "B2": settings.repeat_b2,
    }
    if pilot:
        repeats = {
            "B0": settings.pilot_repeat_b0,
            "B1": settings.pilot_repeat_b1,
            "B2": settings.pilot_repeat_b2,
        }
    else:
        repeats = dict(formal_repeats)
    for system, value in (
        ("B0", args.repeat_b0),
        ("B1", args.repeat_b1),
        ("B2", args.repeat_b2),
    ):
        if value is not None:
            repeats[system] = value
    systems = tuple(part.strip() for part in args.systems.split(",") if part.strip())
    if not systems:
        print("eval: --systems must select at least one system", file=sys.stderr)
        return 2
    models_for_meta: dict[str, str] = {"all": "mock"} if args.mock else {}
    if not args.mock:
        try:
            llm_config = LLMConfig.from_env()
            required_roles = {"executor"}
            if "B2" in systems:
                required_roles.update({"planner", "compressor"})
            for role in sorted(required_roles):
                llm_config.model_for(role)  # type: ignore[arg-type]
            llm_config.api_key_value()
        except LLMConfigurationError as exc:
            print(f"eval: {exc}", file=sys.stderr)
            return 2
        models_for_meta = {
            role: llm_config.model_for(role)  # type: ignore[arg-type]
            for role in sorted(required_roles)
        }
        if (
            "B2" in systems
            and len(set(models_for_meta.values())) > 1
            and not args.allow_model_differences
        ):
            print(
                "eval: PLANNER_MODEL, EXECUTOR_MODEL and COMPRESSOR_MODEL must "
                "be the same model for an architecture-only comparison; "
                "use --allow-model-differences to override",
                file=sys.stderr,
            )
            return 2

    out_csv = (
        Path(args.out)
        if args.out
        else EVAL_DIR / ("pilot_results.csv" if pilot else "results.csv")
    )
    log_dir = (
        Path(args.log_dir)
        if args.log_dir
        else PROJECT_ROOT / "logs" / "eval" / mode
    )
    report_path = (
        Path(args.report)
        if args.report
        else EVAL_DIR / ("pilot_report.md" if pilot else "eval_report.md")
    )
    meta_path = (
        Path(args.meta)
        if args.meta
        else EVAL_DIR / ("pilot_meta.json" if pilot else "eval_meta.json")
    )

    reset_each = (
        settings.reset_each_run if args.reset_each is None else bool(args.reset_each)
    )
    if args.mock:
        reset_each = False
    reset_fn = None
    if reset_each:
        try:
            lab = VmLabEnvironment(
                VmLabConfig.from_env(),
                logger=LabLog(PROJECT_ROOT / "logs" / "lab.jsonl"),
            )
        except LabError as exc:
            print(f"eval: lab reset configuration failed: {exc}", file=sys.stderr)
            return 2
        reset_fn = lab.reset

    print(
        f"eval: mode={mode} mock={args.mock} tasks={len(tasks)} "
        f"systems={','.join(systems)} repeats={repeats} reset_each={reset_each}"
    )
    progress_count = [0]

    def _progress(row: object) -> None:
        progress_count[0] += 1
        metrics = row
        print(
            f"[{progress_count[0]}] {getattr(metrics, 'system', '?')} "
            f"{getattr(metrics, 'task_id', '?')} "
            f"success={getattr(metrics, 'success', False)} "
            f"stop={getattr(metrics, 'stop_reason', '?')}"
        )

    try:
        result = run_evaluation(
            tasks,
            eval_config.run,
            repeats,
            mode=mode,
            formal_repeats=formal_repeats,
            tasks_dir=TASKS_DIR,
            log_dir=log_dir,
            out_csv=out_csv,
            report_path=report_path,
            meta_path=meta_path,
            mock=bool(args.mock),
            reset_each=reset_each,
            reset_fn=reset_fn,
            systems=systems,
            models=models_for_meta,
            progress=_progress,
        )
    except (
        EvaluationError,
        LLMConfigurationError,
        ExecutorError,
        PlannerError,
        ManifestError,
    ) as exc:
        print(f"eval: {exc}", file=sys.stderr)
        return 1
    print(format_evaluation(result))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mini-cochise",
        description="Mini Cochise: a lightweight, observable planning-and-execution agent.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", metavar="command")
    for name, help_text in SUBCOMMANDS:
        sub = subparsers.add_parser(name, help=help_text)
        if name == "lab-smoke":
            sub.add_argument(
                "--timeout",
                type=float,
                default=None,
                help="seconds to wait for target web health (default: config value)",
            )
            sub.add_argument(
                "--log-file",
                default=str(PROJECT_ROOT / "logs" / "lab.jsonl"),
                help="JSONL lab event log path",
            )
        if name == "serve":
            sub.add_argument("--host", default="127.0.0.1")
            sub.add_argument("--port", type=int, default=8000)
            sub.add_argument("--log-level", default="info")
        if name == "plan":
            sub.add_argument("--task", required=True, help="task id from tasks/manifest.json")
            plan_mode = sub.add_mutually_exclusive_group(required=True)
            plan_mode.add_argument("--mock", action="store_true", help="offline deterministic planner")
            plan_mode.add_argument("--live", action="store_true", help="call the configured LLM provider")
            sub.add_argument(
                "--log-file",
                default=str(PROJECT_ROOT / "logs" / "llm.jsonl"),
                help="JSONL LLM usage log path",
            )
        if name == "run":
            sub.add_argument("--task", required=True, help="task id from tasks/manifest.json")
            sub.add_argument(
                "--config",
                default=str(PROJECT_ROOT / "configs" / "demo.yaml"),
                help="run budget YAML config",
            )
            run_mode = sub.add_mutually_exclusive_group(required=True)
            run_mode.add_argument("--mock", action="store_true", help="offline mock planner and executor")
            run_mode.add_argument("--live", action="store_true", help="call the configured LLM provider")
            sub.add_argument(
                "--reset",
                action="store_true",
                help="reset the shared target VM lab before running",
            )
            sub.add_argument("--max-steps", type=int, default=None, help="override max_total_steps")
            sub.add_argument("--log-file", default=None, help="run JSONL event log path")
        if name == "replay":
            sub.add_argument("log_file", help="run JSONL log file to replay")
        if name == "analyze":
            sub.add_argument("input", nargs="+", help="JSONL file(s) or log directory")
            sub.add_argument(
                "--out",
                default=str(PROJECT_ROOT / "eval" / "results.csv"),
                help="output metrics CSV path",
            )
        if name == "eval":
            sub.add_argument(
                "--config",
                default=str(PROJECT_ROOT / "configs" / "eval.yaml"),
                help="evaluation YAML config",
            )
            sub.add_argument("--limit", type=int, default=None, help="first N tasks")
            sub.add_argument("--pilot", action="store_true", help="pilot mode")
            eval_mode = sub.add_mutually_exclusive_group()
            eval_mode.add_argument("--mock", action="store_true", help="offline mock run")
            eval_mode.add_argument(
                "--live", dest="mock", action="store_false", help="live LLM run (default)"
            )
            sub.set_defaults(mock=False)
            sub.add_argument(
                "--systems",
                default="B0,B1,B2",
                help="comma-separated systems to run",
            )
            sub.add_argument(
                "--allow-model-differences",
                action="store_true",
                help="allow planner/executor/compressor models to differ",
            )
            sub.add_argument("--repeat-b0", type=int, default=None)
            sub.add_argument("--repeat-b1", type=int, default=None)
            sub.add_argument("--repeat-b2", type=int, default=None)
            sub.add_argument("--out", default=None, help="results CSV path")
            sub.add_argument("--log-dir", default=None, help="per-run JSONL directory")
            sub.add_argument("--report", default=None, help="Markdown report path")
            sub.add_argument("--meta", default=None, help="JSON metadata path")
            reset_group = sub.add_mutually_exclusive_group()
            reset_group.add_argument(
                "--reset-each",
                dest="reset_each",
                action="store_true",
                help="reset the shared lab before each non-B0 run",
            )
            reset_group.add_argument(
                "--no-reset",
                dest="reset_each",
                action="store_false",
                help="do not reset the shared lab between runs",
            )
            sub.set_defaults(reset_each=None)
        if name == "list-tasks":
            handler = _list_tasks
        elif name == "serve":
            handler = _serve
        elif name == "lab-smoke":
            handler = _lab_smoke
        elif name == "plan":
            handler = _plan
        elif name == "run":
            handler = _run
        elif name == "replay":
            handler = _replay
        elif name == "analyze":
            handler = _analyze
        elif name == "eval":
            handler = _eval
        else:
            handler = _not_implemented
        sub.set_defaults(func=handler, name=name)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
