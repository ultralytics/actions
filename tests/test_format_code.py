# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from pathlib import Path
from unittest.mock import call, patch

from actions import format_code

ACTION_YML = Path(__file__).parents[1] / "action.yml"


def test_format_commands_match_action_yml():
    """Test packaged formatter commands stay aligned with the composite action steps."""
    text = ACTION_YML.read_text(encoding="utf-8")
    ruff_args = [*format_code.RUFF_CHECK[1:], format_code.RUFF_TARGET, *format_code.RUFF_FORMAT[1:]]
    for arg in [*ruff_args, format_code.DOCSTRINGS[0]]:
        assert arg == "." or arg.replace("=", " ") in text, f"ruff arg not in action.yml: {arg}"
    for line in format_code.PRETTIER.strip().splitlines():
        assert line.strip() in text, f"prettier line not in action.yml: {line.strip()}"
    for arg in format_code.CODESPELL[1:]:
        assert arg == "*" or arg in text, f"codespell arg not in action.yml: {arg}"


def test_action_yml_groups_close_on_exit():
    """Test every run step opens a log group that closes even when a command fails."""
    lines = ACTION_YML.read_text(encoding="utf-8").splitlines()
    run_lines = [i for i, line in enumerate(lines) if line.strip().startswith("run:")]

    assert run_lines
    for i in run_lines:
        assert lines[i].strip() == "run: |", f"line {i + 1}: run step must be a block opening a log group"
        assert lines[i + 1].strip().startswith('echo "::group::'), f"line {i + 2}: run step must open a log group"
        assert lines[i + 2].strip() == "trap 'echo \"::endgroup::\"' EXIT", f"line {i + 3}: missing EXIT trap"
    assert not any(line.strip() == 'echo "::endgroup::"' for line in lines)


def test_markdown_prettier_skips_symlinks():
    """Test Markdown formatting only targets regular files because Prettier rejects explicit symlink paths."""
    assert 'find . -name "*.md" -type f' in format_code.PRETTIER
    assert 'find ./docs -name "*.md" -type f' in format_code.PRETTIER


def test_ruff_targets_the_python_version_a_repository_declares(tmp_path, monkeypatch):
    """Test ruff checks as Python 3.8 only when the repository declares no version of its own."""
    monkeypatch.chdir(tmp_path)
    py38 = [*format_code.RUFF_CHECK[:-1], "--target-version=py38", "."]
    assert format_code._ruff_check() == py38
    (tmp_path / "pyproject.toml").write_text('[tool.black]\ntarget-version = ["py38"]\n', encoding="utf-8")
    assert format_code._ruff_check() == py38  # Black's list is not a declared Python version
    (tmp_path / "pyproject.toml").write_text('[project]\nrequires-python = ">=3.11"\n', encoding="utf-8")
    assert format_code._ruff_check() == format_code.RUFF_CHECK
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n', encoding="utf-8")
    (tmp_path / "ruff.toml").write_text('target-version = "py310"\n', encoding="utf-8")
    assert format_code._ruff_check() == format_code.RUFF_CHECK


@patch("actions.format_code.subprocess.run")
def test_format_main_runs_all_formatters(mock_run, monkeypatch, capsys):
    """Test format CLI runs every formatter by default, respects INPUTS_* opt-outs, and continues on failure."""
    format_code.main()
    assert mock_run.call_args_list == [
        call(format_code._ruff_check(), shell=False, check=True),
        call(format_code.RUFF_FORMAT, shell=False, check=True),
        call(format_code.DOCSTRINGS, shell=False, check=True),
        call(format_code.PRETTIER, shell=True, check=True),
        call(format_code.CODESPELL, shell=False, check=True),
    ]

    mock_run.reset_mock()
    monkeypatch.setenv("INPUTS_PYTHON", "false")
    monkeypatch.setenv("INPUTS_SPELLING", "false")
    format_code.main()
    assert mock_run.call_args_list == [call(format_code.PRETTIER, shell=True, check=True)]

    mock_run.reset_mock()
    mock_run.side_effect = RuntimeError("boom")
    monkeypatch.setenv("INPUTS_SPELLING", "true")
    format_code.main()
    assert mock_run.call_count == 2
    assert "Formatter script failed but continuing: boom" in capsys.readouterr().out
