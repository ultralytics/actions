# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# Ruff and codespell mirror action.yml. tests/test_format_code.py checks both.
RUFF_CHECK = [
    "ruff",
    "check",
    "--fix",
    "--unsafe-fixes",
    "--extend-select=F,I,D,UP,RUF,FA",
    "--ignore=BLE001,D100,D104,D203,D205,D212,D213,D401,D406,D407,D413,RUF001,RUF002,RUF012,S110",
    ".",
]
RUFF_TARGET = "--target-version=py311"  # when the repository declares no Python version of its own
RUFF_FORMAT = ["ruff", "format", "--line-length=120", "."]
DOCSTRINGS = ["ultralytics-actions-format-python-docstrings", "."]
PRETTIER_VERSION = "3.10.2"
PRETTIER = (
    f"""
# Preinstalled pinned tools (the fork PR webhook image) are reused; its unprivileged formatter cannot install
[ "$(prettier --version 2>/dev/null)" = "{PRETTIER_VERSION}" ] || npm install -g prettier@{PRETTIER_VERSION}
"""
    + """
# shfmt before the Markdown bash blocks use it; curl before && makes a failed download skip only shell formatting
[ "$(shfmt --version 2>/dev/null)" = "v3.13.1" ] || {
  curl -fsSL "https://github.com/mvdan/sh/releases/download/v3.13.1/shfmt_v3.13.1_$(uname -s | tr '[:upper:]' '[:lower:]')_$(uname -m | sed 's/x86_64/amd64/;s/aarch64/arm64/')" -o "$(npm prefix -g)/bin/shfmt" && chmod +x "$(npm prefix -g)/bin/shfmt"
}
ultralytics-actions-update-markdown-code-blocks
extensions="css,less,scss,yml,yaml,html,vue,svelte"
[ "${INPUTS_BIOME:-false}" = "true" ] && { [ -f "biome.json" ] || [ -f "biome.jsonc" ]; } || extensions="js,jsx,ts,tsx,json,$extensions"
prettier --write --list-different --print-width 120 "**/*.{$extensions}" '!**/*lock.{json,yaml,yml}' '!**/*.lock' '!**/model.json' '!**/*.min.js' '!**/*.min.css'
# Handle Markdown separately
find . -name "*.md" -type f ! -path "*/docs/*" -exec prettier --write --list-different --print-width 120 {} +
if [ -d "./docs" ]; then
    find ./docs -name "*.md" -type f ! -path "*/reference/*" -exec prettier --tab-width 4 --print-width 120 --write --list-different {} +
fi
# Bash last: a script that fails to parse would otherwise skip the formatting above
find . -name "*.sh" -type f -not -path "*/node_modules/*" -not -path "*/.git/*" -exec shfmt -i 2 -sr -bn -ci -l -w {} +
"""
)
CODESPELL = [
    "codespell",
    "--builtin",
    "clear,informal,en-GB_to_en-US",
    "--write-changes",
    "--uri-ignore-words-list",
    "*",
    "--ignore-regex",
    r"\b[a-z]+[A-Z][a-zA-Z]*\b|\b[A-Z]{2,}'s\b",
    "--ignore-words-list",
    "nin,cancelled,MapPin,couldn,grey,writeable,RepResNet,Idenfy,Smoot,EHR,ALS,Carmel,FPR,Hach,Calle,crate,nd,ned,strack,dota,ane,segway,fo,gool,winn,nam,afterall,skelton,goin,cann,CANN,tbe,dfine,ges,linz,inout,presse,te",  # codespell:ignore ges,linz,te
    "--skip",
    "*.pt,*.pth,*.torchscript,*.onnx,*.tflite,*.pb,*.bin,*.param,*.mlmodel,*.engine,*.npy,*.data*,*.csv,*pnnx*,*venv*,*translat*,*lock*,__pycache__*,*.ico,*.jpg,*.png,*.webp,*.avif,*.mp4,*.mov,*.pdf,*.patch,/runs,/.git,./docs/??/*.md,./docs/mkdocs_??.yml,action.yml",
]


def _enabled(name: str) -> bool:
    """Check an INPUTS_* env flag, defaulting to enabled."""
    return os.getenv(name, "true").lower() == "true"


def _ruff_check() -> list[str]:
    """Return the ruff check command, targeting Python 3.11 unless the repository declares its own version."""
    # A quoted value only: Black's `target-version` is a list and declares nothing about the code's own floor
    declared = re.compile(r"""^\s*(requires-python|target-version)\s*=\s*["']""", re.MULTILINE)
    for name in ("pyproject.toml", "ruff.toml", ".ruff.toml"):
        path = Path(name)
        if path.is_file() and declared.search(path.read_text(encoding="utf-8")):
            return RUFF_CHECK
    return [*RUFF_CHECK[:-1], RUFF_TARGET, "."]


def _run(cmd, shell: bool = False) -> None:
    """Run one formatter, continuing on failure like the composite action steps."""
    try:
        subprocess.run(cmd, shell=shell, check=True)
    except Exception as e:
        print(f"Formatter {'script' if shell else cmd[0]} failed but continuing: {e}")


def prettier() -> int:
    """Run the full Prettier step in CI, or forward explicit CLI arguments without installing globally."""
    if sys.argv[1:] == ["--all"]:
        return subprocess.call(["bash", "-e", "-c", PRETTIER])
    return subprocess.call([shutil.which("npx") or "npx", "--yes", f"prettier@{PRETTIER_VERSION}", *sys.argv[1:]])


def main():
    """Format the current directory with the Ultralytics Actions formatters (Python, Prettier, Codespell)."""
    if _enabled("INPUTS_PYTHON"):
        _run(_ruff_check())
        _run(RUFF_FORMAT)
        if _enabled("INPUTS_PYTHON_DOCSTRINGS"):
            _run(DOCSTRINGS)
    if _enabled("INPUTS_PRETTIER"):
        _run(PRETTIER, shell=True)
    if _enabled("INPUTS_SPELLING"):
        _run(CODESPELL)


if __name__ == "__main__":
    main()
