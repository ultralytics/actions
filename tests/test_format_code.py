# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from pathlib import Path
from unittest.mock import call, patch

from actions import format_code

ACTION_YML = Path(__file__).parents[1] / "action.yml"


def test_action_yml_groups_close_on_exit():
    """Test every run step opens a log group that closes even when a command fails."""
    lines = ACTION_YML.read_text(encoding="utf-8").splitlines()
    run_lines = [i for i, line in enumerate(lines) if line.strip().startswith("run:")]

    assert run_lines
    for i in run_lines:
        if lines[i].strip().startswith("run: ultralytics-actions-format "):  # opens one group per tool itself
            continue
        assert lines[i].strip() == "run: |", f"line {i + 1}: run step must be a block opening a log group"
        assert lines[i + 1].strip().startswith('echo "::group::'), f"line {i + 2}: run step must open a log group"
        assert lines[i + 2].strip() == "trap 'echo \"::endgroup::\"' EXIT", f"line {i + 3}: missing EXIT trap"
    assert not any(line.strip() == 'echo "::endgroup::"' for line in lines)


def test_markdown_prettier_skips_symlinks():
    """Test Markdown formatting only targets regular files because Prettier rejects explicit symlink paths."""
    assert 'find . -name "*.md" -type f' in format_code.PRETTIER
    assert 'find ./docs -name "*.md" -type f' in format_code.PRETTIER


@patch("actions.format_code.subprocess.call", return_value=0)
def test_format_main_runs_all_formatters(mock_call, monkeypatch, capsys, tmp_path):
    """Test format CLI runs every formatter by default, respects INPUTS_* opt-outs, and continues on failure."""
    monkeypatch.chdir(tmp_path)
    prettier = call(["bash", "-e", "-c", format_code.PRETTIER], shell=False)
    format_code.main()
    assert mock_call.call_args_list == [
        call(format_code.RUFF_CHECK, shell=False),
        call(format_code.RUFF_FORMAT, shell=False),
        call(format_code.DOCSTRINGS, shell=False),
        prettier,
        call(format_code.CODESPELL, shell=False),
    ]

    mock_call.reset_mock()
    monkeypatch.setenv("INPUTS_PYTHON", "false")
    monkeypatch.setenv("INPUTS_SPELLING", "false")
    monkeypatch.setenv("INPUTS_BIOME", "true")
    monkeypatch.setenv("INPUTS_DART", "true")
    format_code.main()
    assert mock_call.call_args_list == [call(["dart", "format", "."], shell=False), prettier]
    assert "No biome.json found" in capsys.readouterr().out

    mock_call.reset_mock()
    mock_call.side_effect = [1, OSError("boom")]
    monkeypatch.setenv("INPUTS_DART", "false")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    (tmp_path / "biome.json").touch()
    format_code.main()
    biome = "npm install -g @biomejs/biome@latest && npx biome --version && npx biome"
    assert mock_call.call_args_list == [call(f"{biome} {format_code.BIOME_CHECK}", shell=True), prettier]
    out = capsys.readouterr().out
    assert "::error::Biome failed but continuing: 1\n::endgroup::\n::group::Run Prettier" in out
    assert "::error::Prettier failed but continuing: boom" in out
