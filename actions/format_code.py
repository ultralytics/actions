# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from __future__ import annotations

import os
import shutil
import subprocess
import sys

from actions.utils import COMMON_EXCLUDED_DIRS

# The ignored D rules are the ones Google-style docstrings break, such as D100 and D104 for missing module docstrings
RUFF_CHECK = [
    "ruff",
    "check",
    "--fix",
    "--unsafe-fixes",
    "--exit-zero",  # findings it cannot fix are not a failure
    "--extend-select=F,I,D,UP,RUF,FA",
    "--ignore=BLE001,D100,D104,D203,D205,D212,D213,D401,D406,D407,D413,RUF001,RUF002,RUF012,S110",
    ".",
]
RUFF_FORMAT = ["ruff", "format", "--line-length=120", "."]
DOCSTRINGS = ["ultralytics-actions-format-python-docstrings", "."]
PRETTIER_VERSION = "3.10.2"
_FIND_EXCLUDES = " ".join(f'! -path "*/{d}/*"' for d in sorted(COMMON_EXCLUDED_DIRS))
PRETTIER = (
    f"""
# Preinstalled pinned tools (the GitHub App image) are reused; its unprivileged formatter cannot install
[ "$(prettier --version 2>/dev/null)" = "{PRETTIER_VERSION}" ] || npm install -g prettier@{PRETTIER_VERSION}
"""
    + """
# shfmt before the Markdown bash blocks use it; curl before && makes a failed download skip only shell formatting
[ "$(shfmt --version 2>/dev/null)" = "v3.13.1" ] || {
  curl -fsSL "https://github.com/mvdan/sh/releases/download/v3.13.1/shfmt_v3.13.1_$(uname -s | tr '[:upper:]' '[:lower:]')_$(uname -m | sed 's/x86_64/amd64/;s/aarch64/arm64/')" -o "$(npm prefix -g)/bin/shfmt" && chmod +x "$(npm prefix -g)/bin/shfmt"
}
status=0
ultralytics-actions-update-markdown-code-blocks || status=1
extensions="css,less,scss,yml,yaml,html,vue,svelte"
[ "${INPUTS_BIOME:-false}" = "true" ] && { [ -f "biome.json" ] || [ -f "biome.jsonc" ]; } || extensions="js,jsx,ts,tsx,json,$extensions"
prettier --no-error-on-unmatched-pattern --write --list-different --print-width 120 "**/*.{$extensions}" '!**/*lock.{json,yaml,yml}' '!**/*.lock' '!**/model.json' '!**/*.min.js' '!**/*.min.css' || status=1
# Handle Markdown separately (keep */docs/* out of the 2-space pass so MkDocs 4-space indentation is preserved)
"""
    + f"""find . -name "*.md" -type f {_FIND_EXCLUDES} ! -path "*/docs/*" -exec prettier --no-error-on-unmatched-pattern --write --list-different --print-width 120 {{}} + || status=1
if [ -d "./docs" ]; then
    find ./docs -name "*.md" -type f {_FIND_EXCLUDES} ! -path "*/reference/*" -exec prettier --no-error-on-unmatched-pattern --tab-width 4 --print-width 120 --write --list-different {{}} + || status=1
fi
# Bash last: a script that fails to parse would otherwise skip the formatting above
find . -name "*.sh" -type f {_FIND_EXCLUDES} -exec shfmt -i 2 -sr -bn -ci -l -w {{}} + || status=1
exit "$status"
"""
)
BIOME_CHECK = "check --write --line-width=120 --max-diagnostics=1000 --diagnostic-level=error --unsafe ."
# --ignore-regex skips false positives: camelCase words (e.g. repoRes, dateA) and acronym possessives (e.g. GET's)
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


def _enabled(name: str, default: str = "true") -> bool:
    """Check an INPUTS_* env flag."""
    return os.getenv(name, default).lower() == "true"


def _run(name: str, *commands) -> None:
    """Run one tool's commands in a log group, continuing on failure."""
    print(f"::group::Run {name}", flush=True)
    for cmd in commands:
        try:
            error = subprocess.call(cmd, shell=isinstance(cmd, str))
        except OSError as e:  # not installed
            error = e
        if error:  # no annotation for Python, where Ruff fails on any file it cannot parse
            print(f"{'' if name == 'Python' else '::error::'}{name} failed but continuing: {error}", flush=True)
    print("::endgroup::", flush=True)


def prettier() -> int:
    """Forward the CLI arguments to the pinned Prettier without installing it globally."""
    return subprocess.call([shutil.which("npx") or "npx", "--yes", f"prettier@{PRETTIER_VERSION}", *sys.argv[1:]])


def main():
    """Format the current directory with the Ultralytics Actions formatters that INPUTS_* selects."""
    if _enabled("INPUTS_PYTHON"):
        _run("Python", RUFF_CHECK, RUFF_FORMAT, *([DOCSTRINGS] if _enabled("INPUTS_PYTHON_DOCSTRINGS") else []))
    if _enabled("INPUTS_BIOME", "false"):
        if not (os.path.isfile("biome.json") or os.path.isfile("biome.jsonc")):
            print("No biome.json found - skipping Biome formatting. Add biome.json to enable.", flush=True)
        else:
            biome = "npm install -g @biomejs/biome@latest && npx biome --version && npx biome"
            if shutil.which("biome") and os.getenv("GITHUB_ACTIONS") != "true":  # the GitHub App formats offline
                biome = "biome"
            _run("Biome", f"{biome} {BIOME_CHECK}")  # a shell string, so Windows finds npm.cmd
    if _enabled("INPUTS_SWIFT", "false"):
        _run("Swift", "command -v swift-format || brew install swift-format && swift-format --in-place --recursive .")
    if _enabled("INPUTS_DART", "false"):  # in the newest style; action.yml resolves each package's own style itself
        _run("Dart", ["dart", "format", "."])
    if _enabled("INPUTS_PRETTIER") or _enabled("INPUTS_MARKDOWN", "false"):
        _run("Prettier", ["bash", "-e", "-c", PRETTIER])
    if _enabled("INPUTS_SPELLING"):
        _run("Codespell", CODESPELL)


if __name__ == "__main__":
    main()
