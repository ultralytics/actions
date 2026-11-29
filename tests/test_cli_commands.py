# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

import sys

import pytest

# Import CLI command modules
from actions import (
    first_interaction,
    format_code,
    format_python_docstrings,
    summarize_pr,
    summarize_release,
    update_markdown_code_blocks,
)


def test_importable_modules():
    """Test that all modules can be imported without errors."""
    # This is a simple test to ensure modules can be imported successfully
    assert hasattr(first_interaction, "main")
    assert hasattr(format_code, "main")
    assert hasattr(summarize_pr, "main")
    assert hasattr(summarize_release, "main")
    assert hasattr(update_markdown_code_blocks, "main")


def test_docstring_formatter_keeps_simple_docstrings_single_line():
    """Test simple docstrings stay single-line to match Ruff D200 fixes."""
    text = "Make the live fp32 EMA genuinely non-finite while the model stays finite (sticky-NaN on a finite-loss run)."

    assert format_python_docstrings.format_docstring(text, 8, 120, '"""', "") == f'"""{text}"""'


def test_docstring_formatter_preserves_identifier_first_words():
    """Test that code identifiers, dotted names, and URLs are not capitalized as first words."""
    for text in (
        "process_mask/process_mask_native/scale_masks must handle 0 detections without crashing.",
        "np.array inputs are converted to tensors.",
        "https://ultralytics.com hosts the docs.",
        "iOS builds are not supported.",
    ):
        assert format_python_docstrings.format_docstring(text, 8, 120, '"""', "") == f'"""{text}"""'
    assert format_python_docstrings.format_docstring("done.", 8, 120, '"""', "") == '"""Done."""'


def test_docstring_formatter_keeps_colons_in_param_continuations():
    """Test that deeper-indented continuation lines containing colons stay in their param and format stably."""
    for text, kept in (
        (
            """Check a requirement.

        Args:
            version (str): Required version. The default range excludes 3.3+, whose oneDNN CPU inference fails
                (https://github.com/PaddlePaddle/Paddle/issues/77340).
            gpu (str): Required GPU version.
        """,
            "(https://github.com/PaddlePaddle/Paddle/issues/77340)",
        ),
        (
            """Load a model.

        Raises:
            Exception: If the model loading fails due to invalid path or incompatible model state, with helpful suggestions
                including a reference to the troubleshooting page:
                https://docs.ultralytics.com/yolov5/tutorials/pytorch-hub-model-loading
        """,
            "https://docs.ultralytics.com/yolov5/tutorials/pytorch-hub-model-loading",
        ),
        (
            """Predict.

        Returns:
            (Iterator[ultralytics.engine.results.Results | torch.Tensor] | list[ultralytics.engine.results.Results] |
                list[torch.Tensor]): Prediction results or embeddings.
        """,
            "list[torch.Tensor]): Prediction results or embeddings.",
        ),
        (
            """Do it.

        Args:
          x (int): First.
            y (int): Second.
        """,
            "\n            y (int): Second.",
        ),
    ):
        once = format_python_docstrings.format_docstring(text, 8, 120, '"""', "")
        assert kept in once and "|:" not in once
        assert format_python_docstrings.format_docstring(once[3:-3], 8, 120, '"""', "") == once


DOCSTRING_SOURCE = """'''Module docstrings are left alone.'''


class Model:
    '''a model with a long summary line that needs wrapping because it is much too long for the width

    Extra description paragraph that also runs long enough that it must be wrapped onto more lines here.
    - first list item
    - second list item

    ```python
    model = Model()   # fenced code is kept verbatim
    ```
    | col | val |
    |-----|-----|
    root
    └── leaf

    Attributes:
        name (str): The model name, described at length so that the hanging indent has to wrap it.
          ...and an odd continuation line.

    Methods:
        run: Run it.
    '''

    def predict(self, x, *args, **kwargs):
        r'''Predict.

        Arguments:
            x (int): Input.
            *args: Extra args.
            **kwargs (dict): Keyword args.
                - nested bullet

        Return:
            (int): Output.

        Raises:
            ValueError: If bad.

        Usage:
            >>> Model().predict(1)

        Note:
            Keep this.

        Reference:
            https://example.com
        '''

    async def stream(self):
        '''Yields:
        int: Values.
        '''

    def numpy_style(self):
        '''Numpy docstrings are skipped.

        Parameters
        ----------
        x : int
        '''

    def empty(self):
        ''' '''
"""
DOCSTRING_CHANGES = (  # (before, after) for every docstring the formatter rewrites at --line-width=80
    ("much too long for the width\n", "much\n    too long for the width.\n"),
    ("it must be wrapped onto", "it must be\n    wrapped onto"),
    ("hanging indent has to wrap it.\n          ...and", "hanging\n            indent has to wrap it. ...and"),
    ("Arguments:", "Args:"),
    ("Return:", "Returns:"),
    ("Usage:", "Examples:"),
    ("Note:", "Notes:"),
    ("Reference:", "References:"),
    ("'''Yields:\n        int: Values.\n", "'''\n        Yields:\n            int: Values.\n"),
    ("''' '''", "''''''"),
)


def test_docstring_formatter_cli_checks_then_formats_tree(tmp_path, monkeypatch, capsys):
    """Test the CLI finds Python files, reports them in --check mode, rewrites them, and then checks clean."""
    file = tmp_path / "pkg" / "mod.py"
    (tmp_path / "pkg" / "__pycache__").mkdir(parents=True)
    (tmp_path / "pkg" / "__pycache__" / "skip.py").write_text(DOCSTRING_SOURCE)
    (tmp_path / "pkg" / "notes.txt").write_text(DOCSTRING_SOURCE)
    file.write_text(DOCSTRING_SOURCE)
    expected = DOCSTRING_SOURCE
    for before, after in DOCSTRING_CHANGES:
        assert before in expected
        expected = expected.replace(before, after)

    def cli(*args):
        """Run the console script in-process and return its output."""
        monkeypatch.setattr(sys, "argv", ["ultralytics-actions-format-python-docstrings", *args])
        format_python_docstrings.main()
        return capsys.readouterr().out

    with pytest.raises(SystemExit):
        cli("--check", "--line-width=80", str(tmp_path))
    assert file.read_text() == DOCSTRING_SOURCE
    assert "1 file reformatted" in cli("--line-width=80", str(tmp_path))
    assert file.read_text() == expected
    assert (tmp_path / "pkg" / "__pycache__" / "skip.py").read_text() == DOCSTRING_SOURCE
    assert "1 file left unchanged" in cli("--check", "--line-width=80", str(file))
    assert "No Python files found" in cli(str(tmp_path / "pkg" / "notes.txt"))
