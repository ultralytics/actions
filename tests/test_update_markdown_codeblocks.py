# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from pathlib import Path
from unittest.mock import mock_open, patch

from actions.update_markdown_code_blocks import (
    add_indentation,
    extract_code_blocks,
    format_bash_with_shfmt,
    format_markdown_tables,
    generate_temp_filename,
    main,
    process_markdown_file,
    remove_indentation,
)


def test_nested_markdown_tables():
    """Test nested tables align while ordinary and fenced code stays untouched."""
    table = "    | Name | Result |\n    |---|---|\n    | 中文 | ✅ |\n"
    aligned = "    | Name | Result |\n    | ---- | ------ |\n    | 中文 | ✅     |\n"
    assert format_markdown_tables("!!! note\n\n" + table) == "!!! note\n\n" + aligned
    assert format_markdown_tables("text\n\n" + table) == "text\n\n" + table
    assert format_markdown_tables("````\n```\n" + table + "    ````\n") == "````\n```\n" + table + "    ````\n"
    centered = '=== "Tab"\n    | Name |\n    |:---:|\n    | x |\n'
    assert format_markdown_tables(centered) == '=== "Tab"\n    | Name |\n    | :--: |\n    |  x   |\n'
    escaped = "!!! note\n    | A | B | C |\n    |---|---|---|\n    | a\\\\| b | c |\n"
    assert format_markdown_tables(escaped).endswith("    | a\\\\ | b   | c   |\n")
    invalid_fence = "!!! note\n    ```python``` inline\n" + table
    assert format_markdown_tables(invalid_fence).endswith(aligned)


def test_extract_code_blocks():
    """Test extracting code blocks from Markdown content."""
    # Test with Python and Bash code blocks
    markdown_content = """
# Test Markdown

```python
def test():
    return True
```

And some bash code:

```bash
echo "Hello World"
```
"""
    code_blocks = extract_code_blocks(markdown_content)

    assert len(code_blocks["python"]) == 1
    assert code_blocks["python"][0][1] == "def test():\n    return True"

    assert len(code_blocks["bash"]) == 1
    assert code_blocks["bash"][0][1] == 'echo "Hello World"'


def test_remove_indentation():
    """Test removing indentation from code blocks."""
    code_block = "    line 1\n    line 2\n    line 3"
    result = remove_indentation(code_block, 4)

    assert result == "line 1\nline 2\nline 3"

    # Test with mixed indentation
    code_block = "    line 1\n  line 2\n    line 3"
    result = remove_indentation(code_block, 2)

    assert result == "  line 1\nline 2\n  line 3"


def test_add_indentation():
    """Test adding indentation to code blocks."""
    code_block = "line 1\nline 2\nline 3"
    result = add_indentation(code_block, 4)

    assert result == "    line 1\n    line 2\n    line 3"

    # Test with empty lines
    code_block = "line 1\n\nline 3"
    result = add_indentation(code_block, 2)

    assert result == "  line 1\n\n  line 3"


def test_generate_temp_filename():
    """Test generating temporary filenames."""
    file_path = Path("docs/guide.md")

    filename = generate_temp_filename(file_path, 0, "python")

    assert "guide_docs_p0_" in filename
    assert filename.endswith(".py")

    filename = generate_temp_filename(file_path, 1, "bash")

    assert "guide_docs_b1_" in filename
    assert filename.endswith(".sh")


@patch("pathlib.Path.read_text")
@patch("pathlib.Path.write_text")
@patch("builtins.open", new_callable=mock_open)
def test_process_markdown_file(mock_file, mock_write, mock_read_text):
    """Test processing Markdown files."""
    mock_read_text.return_value = """
# Test

```python
def test():
    return True
```
"""

    file_path = Path("test.md")
    temp_dir = Path("temp")

    markdown_content, temp_files = process_markdown_file(file_path, temp_dir)

    assert markdown_content is not None
    assert len(temp_files) == 1
    assert temp_files[0][1] == "def test():\n    return True"
    mock_file.assert_called_once()
    mock_file().write.assert_called_once_with("def test():\n    return True\n")


def test_format_bash_skips_when_no_shell_files(tmp_path):
    """Test bash formatter skips shfmt when no shell snippets were extracted."""
    (tmp_path / "snippet.py").write_text("print('ok')", encoding="utf-8")

    with patch("subprocess.run") as mock_run:
        format_bash_with_shfmt(tmp_path)

    mock_run.assert_not_called()


def test_main_skips_symlinked_markdown(tmp_path):
    """Test Markdown formatter skips symlinks to avoid formatting the same content twice."""
    target = tmp_path / "AGENTS.md"
    target.write_text("# Guide\n", encoding="utf-8")
    (tmp_path / "CLAUDE.md").symlink_to(target)

    with patch("actions.update_markdown_code_blocks.process_markdown_file", return_value=("", [])) as mock_process:
        main(root_dir=tmp_path, process_python=False, process_bash=False)

    mock_process.assert_called_once()
    assert mock_process.call_args.args[0] == target


def test_main_formats_code_blocks_and_tables(tmp_path, monkeypatch):
    """Test the CLI formats Python blocks with ruff and the docstring formatter, then removes its temp files."""
    monkeypatch.chdir(tmp_path)  # temp_code_blocks is created in the working directory
    doc = tmp_path / "docs" / "guide.md"
    doc.parent.mkdir()
    doc.write_text(
        "# Guide\n\n"
        "```python\nimport os,sys\ndef f( x ):\n    '''do it'''\n    return x\n```\n\n"
        "```bash\necho  hi\n```\n",
        encoding="utf-8",
    )

    main(root_dir=tmp_path)

    text = doc.read_text(encoding="utf-8")
    assert '```python\nimport os\nimport sys\n\n\ndef f(x):\n    """Do it."""\n    return x\n```' in text
    assert "```bash\necho" in text
    assert not (tmp_path / "temp_code_blocks").exists()
