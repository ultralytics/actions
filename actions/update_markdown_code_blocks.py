# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from __future__ import annotations

import itertools
import re
import subprocess
import tempfile
import unicodedata
from pathlib import Path

from actions.utils import COMMON_EXCLUDED_DIRS
from actions.utils.common_utils import iter_markdown_fences

TABLE_ROW = re.compile(r"^( {4,})\|(.*)$")
DIVIDER = re.compile(r"^:?-+:?$")
CONTAINER = re.compile(r"^(?:(?:!!!|\?\?\?\+?)\s+\S|===[+!]?\s+([\"']).+\1\s*$)")
PY_LANG = re.compile(r"^(?:python|py|\{[ ]*\.py[ ]*\.annotate[ ]*\})$")
BASH_LANG = re.compile(r"^(?:bash|sh|shell)$")


def _width(text: str) -> int:
    """Return terminal width, collapsing common emoji sequences to two columns."""
    width = last = 0
    join = skip = False
    for i, char in enumerate(text):
        code = ord(char)
        if skip:
            skip = False
            continue
        if char == "\u200d":
            join = True
            continue
        if code in (0xFE0F, 0x20E3) or 0x1F3FB <= code <= 0x1F3FF:
            if last == 1:
                width += 1
                last = 2
            continue
        if unicodedata.combining(char):
            continue
        if join:
            join = False
            continue
        if 0x1F1E6 <= code <= 0x1F1FF and i + 1 < len(text) and 0x1F1E6 <= ord(text[i + 1]) <= 0x1F1FF:
            width, last, skip = width + 2, 2, True
        else:
            last = 2 if unicodedata.east_asian_width(char) in "WF" else 1
            width += last
    return width


def _align_table(lines: list[str]) -> list[str]:
    """Align a possible pipe table, or return it unchanged when malformed."""
    indent = TABLE_ROW.match(lines[0]).group(1)
    rows = []
    for line in lines:
        text = TABLE_ROW.match(line).group(2)
        cells, start, slashes = [], 0, 0
        for i, char in enumerate(text):
            if char == "|" and slashes % 2 == 0:
                cells.append(text[start:i])
                start = i + 1
            slashes = slashes + 1 if char == "\\" else 0
        cells.append(text[start:])
        if cells[-1].strip() == "":
            cells.pop()
        rows.append([cell.strip() for cell in cells])
    if (
        len(rows) < 3
        or not all(DIVIDER.fullmatch(cell) for cell in rows[1])
        or any(len(row) != len(rows[0]) for row in rows)
    ):
        return lines

    aligns = [(cell.startswith(":"), cell.endswith(":")) for cell in rows[1]]
    widths = [max(3, *(_width(row[i]) for j, row in enumerate(rows) if j != 1)) for i in range(len(rows[0]))]
    result = []
    for row_index, row in enumerate(rows):
        cells = []
        for cell, width, (left, right) in zip(row, widths, aligns):
            if row_index == 1:
                cell = (":" if left else "") + "-" * (width - left - right) + (":" if right else "")
            else:
                padding = width - _width(cell)
                if left and right:
                    cell = " " * (padding // 2) + cell + " " * (padding - padding // 2)
                else:
                    cell = " " * padding + cell if right else cell + " " * padding
            cells.append(cell)
        result.append(f"{indent}| " + " | ".join(cells) + " |")
    return result


def format_markdown_tables(content: str, fenced: set[int] | None = None) -> str:
    """Align tables in MkDocs containers while leaving code and raw HTML blocks untouched."""
    lines = content.split("\n")
    if fenced is None:
        fenced = set()
        for start, end, *_ in iter_markdown_fences(lines, max_indent=None, raw_html_lines=fenced):
            fenced.update(range(start, end + 1))
    output, containers = [], []
    i = 0
    while i < len(lines):
        line = lines[i]
        indent = len(line) - len(line.lstrip(" "))
        if line.strip():
            while containers and indent <= containers[-1]:
                containers.pop()
        if i in fenced:
            output.append(line)
            i += 1
            continue
        marker = CONTAINER.match(line[indent:])
        if marker and (indent == 0 or (containers and indent == containers[-1] + 4)):
            containers.append(indent)

        row = TABLE_ROW.match(line)
        if row and containers and len(row.group(1)) == containers[-1] + 4:
            end = i + 1
            while (
                end < len(lines)
                and end not in fenced
                and (next_row := TABLE_ROW.match(lines[end]))
                and next_row.group(1) == row.group(1)
            ):
                end += 1
            output.extend(_align_table(lines[i:end]))
            i = end
        else:
            output.append(line)
            i += 1
    return "\n".join(output)


def _scan_code_blocks(markdown_content: str) -> tuple[dict[str, list[tuple[str, str, tuple[int, int]]]], set[int]]:
    """Scan Markdown fences once, returning Python/Bash block ranges alongside all fenced line indices."""
    blocks: dict[str, list[tuple[str, str, tuple[int, int]]]] = {"python": [], "bash": []}
    fenced: set[int] = set()
    lines = markdown_content.split("\n")
    for start, end, prefix, indent, marker, tag, close in iter_markdown_fences(
        lines, max_indent=None, raw_html_lines=fenced
    ):
        fenced.update(range(start, end + 1))
        if (
            close
            and not prefix
            and marker == "```"
            and lines[start].startswith(indent + marker)
            and close.group(1) == indent
            and end > start + 1
        ):
            body = "\n".join(lines[start + 1 : end])
            if PY_LANG.fullmatch(tag):
                blocks["python"].append((indent, body, (start + 1, end)))
            elif BASH_LANG.fullmatch(tag):
                blocks["bash"].append((indent, body, (start + 1, end)))
    return blocks, fenced


def extract_code_blocks(markdown_content):
    """Extracts Python and Bash code blocks from Markdown content."""
    scanned, _ = _scan_code_blocks(markdown_content)
    return {k: [(indent, body) for indent, body, _ in v] for k, v in scanned.items()}


def remove_indentation(code_block, num_spaces):
    """Removes specified leading spaces from each line in a code block to adjust indentation."""
    prefix = " " * num_spaces
    lines = code_block.split("\n")
    stripped_lines = [line[num_spaces:] if line.startswith(prefix) else line.lstrip(" ") for line in lines]
    return "\n".join(stripped_lines)


def add_indentation(code_block, num_spaces):
    """Adds specified number of leading spaces to non-empty lines in a code block."""
    indent = " " * num_spaces
    lines = code_block.split("\n")
    indented_lines = [indent + line if line.strip() != "" else line for line in lines]
    return "\n".join(indented_lines)


def format_code_with_ruff(temp_dir):
    """Formats Python code files in the specified directory using ruff and Python docstring formatter."""
    if not next(Path(temp_dir).rglob("*.py"), None):
        return
    # Run ruff check --fix before ruff format so autofixes format in one pass (omit FA to stay py38-safe)
    steps = (
        (
            "ruff check",
            [
                "ruff",
                "check",
                "--fix",
                "--unsafe-fixes",
                "--exit-zero",
                "--line-length=120",
                "--extend-select=F,I,D,UP,RUF",
                "--target-version=py38",
                "--ignore=B018,BLE001,D100,D101,D103,D104,D203,D205,D212,D213,D401,D406,D407,D413,F401,F821,F841,RUF001,RUF002,RUF012,RUF100,S110",
                str(temp_dir),
            ],
        ),
        ("ruff format", ["ruff", "format", "--line-length=120", str(temp_dir)]),
        ("Python docstring formatter", ["ultralytics-actions-format-python-docstrings", str(temp_dir)]),
    )
    for label, cmd in steps:
        try:
            subprocess.run(cmd, check=True)
            print(f"Completed {label} ✅")
        except Exception as e:
            print(f"ERROR running {label} ❌ {e}")


def format_bash_with_shfmt(temp_dir):
    """Formats bash script files in the specified directory using shfmt."""
    if not next(Path(temp_dir).rglob("*.sh"), None):
        return
    try:
        # Flags reproduce prettier-plugin-sh output: 2-space indent, spaced redirects, binary ops and cases indented
        result = subprocess.run(
            ["shfmt", "-i", "2", "-sr", "-bn", "-ci", "-w", str(temp_dir)], capture_output=True, text=True, check=False
        )
        print(f"ERROR running shfmt ❌ {result.stderr}" if result.returncode != 0 else "Completed bash formatting ✅")
    except Exception as e:
        print(f"ERROR running shfmt ❌ {e}")


def process_markdown_string(
    markdown_content: str,
    process_python: bool = True,
    process_bash: bool = True,
    verbose: bool = False,
) -> str:
    """Formats Python/Bash code blocks inside a Markdown string."""
    with tempfile.TemporaryDirectory() as temp_dir_name:
        temp_dir = Path(temp_dir_name)
        temp_md = temp_dir / "input.md"
        temp_md.write_text(markdown_content, encoding="utf-8")
        extracted, temp_files = process_markdown_file(temp_md, temp_dir, process_python, process_bash, verbose)
        if temp_files is None:  # extraction failed and was reported; return the input unchanged
            return markdown_content
        format_code_with_ruff(temp_dir)  # each formatter skips the run when no snippet of its language was extracted
        format_bash_with_shfmt(temp_dir)
        update_markdown_file(temp_md, extracted, temp_files)
        return temp_md.read_text(encoding="utf-8")


_SNIPPET_COUNTER = itertools.count()


def generate_temp_filename(file_path, index, code_type):
    """Creates unique temp filename capped well below OS filename limits."""
    stem = file_path.stem[:64]
    code_letter = code_type[0]  # 'p' for python, 'b' for bash
    path_part = str(file_path.parent).replace("/", "_").replace("\\", "_").replace(" ", "-")[-64:]
    ext = ".py" if code_type == "python" else ".sh"
    filename = f"{stem}_{path_part}_{code_letter}{index}_{next(_SNIPPET_COUNTER)}{ext}"
    return re.sub(r"[^\w\-.]", "_", filename)


def process_markdown_file(
    file_path, temp_dir, process_python=True, process_bash=True, verbose=False, fenced: set[int] | None = None
):
    """Processes a Markdown file, extracting code blocks into temp files and returning the content and file info."""
    try:
        markdown_content = Path(file_path).read_text(encoding="utf-8")
        code_blocks_by_type, scanned_fenced = _scan_code_blocks(markdown_content)
        if fenced is not None:
            fenced.update(scanned_fenced)
        temp_files = []
        for code_type, offset in [
            (t, o) for t, o, on in (("python", 0, process_python), ("bash", 1000, process_bash)) if on
        ]:
            for i, (spaces, code_block, line_range) in enumerate(code_blocks_by_type[code_type]):
                if verbose:
                    print(f"Extracting {code_type} code block {i} from {file_path}")
                num_spaces = len(spaces)
                temp_file_path = temp_dir / generate_temp_filename(file_path, i + offset, code_type)
                with open(temp_file_path, "w", encoding="utf-8") as temp_file:
                    temp_file.write(f"{remove_indentation(code_block, num_spaces)}\n")
                temp_files.append((num_spaces, temp_file_path, line_range))
        return markdown_content, temp_files
    except Exception as e:
        print(f"Error processing file {file_path}: {e}")
        return None, None


def update_markdown_file(file_path, markdown_content, temp_files):
    """Updates a Markdown file with formatted code blocks by replacing each scanned body range."""
    lines = markdown_content.split("\n")
    for num_spaces, temp_file_path, (body_start, body_end) in sorted(
        temp_files, key=lambda item: item[2][0], reverse=True
    ):
        try:
            with open(temp_file_path, encoding="utf-8") as temp_file:
                formatted_code = temp_file.read().rstrip("\n")  # Strip trailing newlines
            lines[body_start:body_end] = add_indentation(formatted_code, num_spaces).split("\n")
        except Exception as e:
            print(f"Error updating code block in file {file_path}: {e}")
    markdown_content = "\n".join(lines)

    try:
        with open(file_path, "w", encoding="utf-8") as file:
            file.write(markdown_content)
    except Exception as e:
        print(f"Error writing file {file_path}: {e}")


def main(root_dir=None, process_python=True, process_bash=True, verbose=False):
    """Processes Markdown files, extracts and formats code blocks, and updates the original files."""
    root_path = Path.cwd() if root_dir is None else Path(root_dir)
    markdown_files = [
        markdown_file
        for markdown_file in root_path.rglob("*.md")
        if not markdown_file.is_symlink()
        and not any(part in COMMON_EXCLUDED_DIRS for part in markdown_file.relative_to(root_path).parent.parts)
    ]
    with tempfile.TemporaryDirectory() as temp_dir_name:
        temp_dir = Path(temp_dir_name)

        # Extract code blocks and save to temp files
        all_temp_files = []
        for markdown_file in markdown_files:
            if verbose:
                print(f"Processing {markdown_file}")
            parts = markdown_file.relative_to(root_path).parts
            skip_tables = parts[0] == "docs" and "reference" in parts[1:-1]
            fenced: set[int] | None = None if skip_tables else set()
            markdown_content, temp_files = process_markdown_file(
                markdown_file, temp_dir, process_python, process_bash, verbose, fenced=fenced
            )
            if markdown_content:
                formatted_markdown = (
                    markdown_content if skip_tables else format_markdown_tables(markdown_content, fenced)
                )
                if temp_files or formatted_markdown != markdown_content:
                    all_temp_files.append((markdown_file, formatted_markdown, temp_files))

        # Format code blocks based on flags
        if process_python:
            format_code_with_ruff(temp_dir)  # Format Python files
        if process_bash:
            format_bash_with_shfmt(temp_dir)  # Format Bash files

        # Update Markdown files with formatted code blocks
        for markdown_file, markdown_content, temp_files in all_temp_files:
            update_markdown_file(markdown_file, markdown_content, temp_files)


if __name__ == "__main__":
    main(process_python=True, process_bash=True)
