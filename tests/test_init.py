# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

import importlib
import re
from pathlib import Path

from actions import __version__
from actions.utils import (
    GITHUB_API_URL,
    GITHUB_GRAPHQL_URL,
    Action,
    allow_redirect,
    check_pypi_version,
    get_response,
    remove_html_comments,
    ultralytics_actions_info,
)


def test_version_format():
    """Test that version follows the expected format."""
    version_pattern = re.compile(r"^\d+\.\d+\.\d+$")
    assert version_pattern.match(__version__), f"Version {__version__} does not match pattern"


def test_util_module_imports():
    """Test that all utilities can be imported from the utils module."""
    # Test the utils module exports
    assert GITHUB_API_URL.startswith("https://api.github.com")
    assert GITHUB_GRAPHQL_URL.startswith("https://api.github.com/graphql")

    # Check that Action class exists and is importable
    assert hasattr(Action, "__init__")
    assert hasattr(Action, "get")
    assert hasattr(Action, "post")

    # Check function imports
    assert callable(allow_redirect)
    assert callable(check_pypi_version)
    assert callable(get_response)
    assert callable(remove_html_comments)
    assert callable(ultralytics_actions_info)


def test_all_modules_importable():
    """Test that all modules can be imported without errors."""
    modules = [
        "actions",
        "actions.utils",
        "actions.utils.common_utils",
        "actions.utils.github_utils",
        "actions.utils.openai_utils",
        "actions.first_interaction",
        "actions.summarize_pr",
        "actions.summarize_release",
        "actions.update_markdown_code_blocks",
        "actions.dispatch_actions",
        "actions.failed_scheduled_actions",
        "actions.github_report",
    ]

    for module_name in modules:
        module = importlib.import_module(module_name)
        assert module is not None, f"Failed to import {module_name}"


def test_cli_entry_points():
    """Test every console script in pyproject.toml resolves to a callable."""
    content = (Path(__file__).parents[1] / "pyproject.toml").read_text()
    section = content.split("[project.scripts]\n", 1)[1].split("\n[", 1)[0]
    scripts = dict(re.findall(r'^(\S+) = "([\w.]+:\w+)"$', section, re.MULTILINE))

    assert len(scripts) == len(section.strip().splitlines()), "unparsed [project.scripts] line"
    assert "ultralytics-actions-info" in scripts
    for name, target in scripts.items():
        module, attr = target.split(":")
        assert callable(getattr(importlib.import_module(module), attr, None)), f"{name} -> {target} is not callable"
