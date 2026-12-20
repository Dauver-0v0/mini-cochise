import pytest

from mini_cochise.cli import SUBCOMMANDS, main


def test_cli_help_lists_all_subcommands(capsys):
    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])
    assert exc_info.value.code == 0
    output = capsys.readouterr().out
    for name, _ in SUBCOMMANDS:
        assert name in output
    assert len(SUBCOMMANDS) == 8


def test_placeholder_subcommands_report_not_implemented(capsys):
    for name, _ in SUBCOMMANDS:
        if name in {"list-tasks", "lab-smoke", "plan", "run", "replay", "analyze", "serve", "eval"}:
            continue
        assert main([name]) == 0
        assert capsys.readouterr().out.strip() == f"{name}: not implemented"


def test_no_subcommand_prints_help(capsys):
    assert main([]) == 0
    assert "usage:" in capsys.readouterr().out
