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


EDGE_SOURCE = '''x = 1  # a form feed\f and a Unicode line\u2028separator in comments must not shift docstring lines


class Model:
    """summary on the opener line moves down with --start-newline

    Args:
        source (str): https://docs.ultralytics.com/modes/predict/#inference-sources-are-listed-on-this-long-page
        verbose_flag_with_a_very_long_name (bool): Reconfigure_everything_about_this_model_and_its_predictors carefully.
            Then continue with additional_words_that_wrap here.
        cfg (str): Config such as ultralytics/cfg/trackers/botsort.yaml, ultralytics/cfg/models/26/yolo26n.yaml or
            ultralytics/cfg/datasets/coco8.yaml, ultralytics/cfg/default.yaml here.

    Returns:
        The predictions for every image in the batch.

    References:
        https://example.com

    Notes:
        Keep this.
    """

    def name(self):
        """return the café name"""  # trailing comment survives

    def numpy_style(self):
        """Indented NumPy docstrings are skipped, so their doctest lines are never joined.

        Parameters
        ----------
        x : int
            Input.

        Examples
        --------
        >>> f(1)
        2
        """

    def rest_style(self, x):
        """ReST docstrings are skipped.

        :param x: the x
        """

    def epydoc_style(self, x):
        """Epydoc docstrings are skipped.

        @param x: the x
        """
'''
EDGE_CHANGES = (  # (before, after) for every docstring change at --start-newline --line-width=80
    ('"""summary', '"""\n    summary'),
    ("--start-newline\n", "--start-newline.\n"),
    ("(str): https", "(str):\n            https"),
    (
        "(bool): Reconfigure_everything_about_this_model_and_its_predictors carefully.\n            Then",
        "(bool):\n            Reconfigure_everything_about_this_model_and_its_predictors\n            carefully. Then",
    ),
    (
        "botsort.yaml, ultralytics/cfg/models/26/yolo26n.yaml or\n            ultralytics/cfg/datasets/coco8.yaml, ",
        "botsort.yaml,\n            ultralytics/cfg/models/26/yolo26n.yaml\n            or ultralytics/cfg/datasets/coco8.yaml,\n            ",
    ),
    (
        "    References:\n        https://example.com\n\n    Notes:\n        Keep this.\n",
        "    Notes:\n        Keep this.\n\n    References:\n        https://example.com\n",
    ),
    ('"""return the café name"""', '"""Return the café name."""'),
)


def test_docstring_formatter_cli_skips_and_reports_files_it_cannot_format(tmp_path, monkeypatch, capsys):
    """Test the CLI on a tree with undecodable, unparsable, and non-Google-style sources, in parallel and serially."""
    mod, latin1, plain = tmp_path / "mod.py", tmp_path / "latin1.py", tmp_path / "plain.py"
    mod.write_text(EDGE_SOURCE, encoding="utf-8")
    latin1.write_bytes(b'def f():\n    """calf\xe9"""\n')
    plain.write_text("x = 1\n")
    expected = EDGE_SOURCE
    for before, after in EDGE_CHANGES:
        assert before in expected
        expected = expected.replace(before, after)

    def cli(*args):
        """Run the console script in-process and return its output."""
        monkeypatch.setattr(sys, "argv", ["ultralytics-actions-format-python-docstrings", *args])
        format_python_docstrings.main()
        return capsys.readouterr().out

    assert cli().startswith("Usage:")
    with pytest.raises(SystemExit):  # 3 files run in worker processes
        cli("--check", "--line-width=oops", "--line-width=80", "--start-newline", str(tmp_path))
    out = capsys.readouterr().out
    assert "1 file would be reformatted, 1 file left unchanged, 1 error" in out
    assert "latin1.py: 'utf-8' codec can't decode" in out
    assert "1 file reformatted" in cli("--start-newline", "--line-width=80", str(mod))  # 1 file runs in-process
    assert mod.read_text(encoding="utf-8") == expected
    assert format_python_docstrings.format_python_file(expected, 80, start_newline=True) == expected
    assert "1 file left unchanged (" in cli(str(plain))
    assert "0 files left unchanged, 1 error" in cli(str(latin1))
    for text in ("", "x = 1\n", 'def f(:\n    """doc"""\n'):  # empty, no docstrings, unparsable
        assert format_python_docstrings.format_python_file(text) == text
    for eol in ("\r\n", "\r"):  # Windows and classic Mac line endings: formatted files stay byte-identical
        formatted = eol.join(("def f(a):", '    """Do it.', "", "    Args:", "        a (int): Value.", '    """', ""))
        assert format_python_docstrings.format_python_file(formatted) == formatted
        fixed = format_python_docstrings.format_python_file(formatted.replace("Do it.", "Do it"))
        assert fixed == formatted.replace(eol, "\n")  # a fixed file gets consistent LF endings
