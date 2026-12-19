"""#279: ``lemely.app.cli.main`` returns the exit status a subcommand asked for.

In non-standalone mode Click returns the code of a raised
``click.exceptions.Exit`` instead of raising it, so a ``main()`` that ignored
``cli.main``'s return value reported 0 for a ``measure-accuracy`` run that
printed "Targets missed". Every other test of the exit status calls the Click
group directly and never sees ``main()``, so these go through ``main()``.

Nothing here makes a model call: ``measure_accuracy`` and ``save_result`` are
mocked, as in ``tests/test_cli_review_rate_gate.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import click
import pytest

from lemely.app import cli as cli_module
from tests.test_cli_review_rate_gate import _fake_result

_THROWAWAY = "zz-exit-status-probe"


@pytest.fixture
def probe_command() -> Iterator[click.Group]:
    """Register a throwaway command on the real ``cli`` group, then remove it."""

    @cli_module.cli.command(_THROWAWAY)
    @click.option("--code", type=int, default=0)
    @click.option("--via", type=click.Choice(["raise", "ctx", "return"]), default="raise")
    @click.pass_context
    def _probe(ctx: click.Context, code: int, via: str) -> None:
        if via == "raise":
            raise click.exceptions.Exit(code)
        if via == "ctx":
            ctx.exit(code)

    try:
        yield cli_module.cli
    finally:
        cli_module.cli.commands.pop(_THROWAWAY, None)


@pytest.mark.parametrize("code", [1, 3, 10])
def test_an_exit_raised_in_a_command_is_main_s_status(
    probe_command: click.Group, code: int
) -> None:
    assert cli_module.main([_THROWAWAY, "--code", str(code)]) == code


def test_ctx_exit_in_a_command_is_main_s_status(probe_command: click.Group) -> None:
    assert cli_module.main([_THROWAWAY, "--via", "ctx", "--code", "4"]) == 4


def test_an_explicit_exit_zero_is_zero(probe_command: click.Group) -> None:
    assert cli_module.main([_THROWAWAY, "--code", "0"]) == 0


def test_a_command_that_returns_normally_is_zero(probe_command: click.Group) -> None:
    assert cli_module.main([_THROWAWAY, "--via", "return"]) == 0


def test_help_is_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_module.main(["--help"]) == 0
    assert "Usage" in capsys.readouterr().out


def _measure_accuracy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **result: object) -> int:
    monkeypatch.setenv("LEMELY_ACCURACY_EVAL__REVIEW_RATE_RATCHET_ARMED", "false")
    monkeypatch.setenv("LEMELY_ACCURACY_EVAL__REVIEW_RATE_LAST_MERGED", "0.5")
    with (
        patch("lemely.accuracy.harness.measure_accuracy", return_value=_fake_result(**result)),  # type: ignore[arg-type]
        patch("lemely.accuracy.harness.save_result", return_value=f"{tmp_path}/fake.json"),
        patch("lemely.io.gemini.GeminiClient"),
    ):
        return cli_module.main(
            ["measure-accuracy", "--golden", "tests/golden", "--results-dir", str(tmp_path)]
        )


def test_measure_accuracy_missing_a_target_exits_non_zero_through_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _measure_accuracy(tmp_path, monkeypatch, n_reviewed=0, mark_accuracy=0.5)

    assert "Targets missed" in capsys.readouterr().err
    assert code == 1


def test_measure_accuracy_meeting_every_target_exits_zero_through_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _measure_accuracy(tmp_path, monkeypatch, n_reviewed=0)

    assert "Targets missed" not in capsys.readouterr().err
    assert code == 0
