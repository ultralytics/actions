# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from pathlib import Path

from actions.utils import Action

# Base header text
HEADER = os.getenv("HEADER")

# Map file extensions to comment styles
COMMENT_MAP = {
    # Python style
    ".py": ("# ", None, None),
    ".yml": ("# ", None, None),
    ".yaml": ("# ", None, None),
    ".toml": ("# ", None, None),
    ".sh": ("# ", None, None),  # Bash scripts
    ".bash": ("# ", None, None),  # Bash scripts
    # C/C++/Java/JS style
    ".c": ("// ", "/* ", " */"),  # C files
    ".cpp": ("// ", "/* ", " */"),  # C++ files
    ".h": ("// ", "/* ", " */"),  # C/C++ header files
    ".hpp": ("// ", "/* ", " */"),  # C++ header files
    ".swift": ("// ", "/* ", " */"),
    ".js": ("// ", "/* ", " */"),
    ".ts": ("// ", "/* ", " */"),  # TypeScript files
    ".dart": ("// ", "/* ", " */"),  # Dart/Flutter files
    ".rs": ("// ", "/* ", " */"),  # Rust files
    ".java": ("// ", "/* ", " */"),  # Android Java
    ".kt": ("// ", "/* ", " */"),  # Android Kotlin
    # Vue/Nuxt style
    # ".vue": (None, "<!-- ", " -->"),  # Vue components (WARNING: Prettier bug will wrap at 80 chars, do not use)
    # React/Next.js style
    ".jsx": ("// ", "/* ", " */"),  # JSX files
    ".tsx": ("// ", "/* ", " */"),  # TSX files
    # CSS style
    ".css": (None, "/* ", " */"),
    # HTML/XML style
    ".html": (None, "<!-- ", " -->"),
    ".xml": (None, "<!-- ", " -->"),  # Android XML
}

# Ignore these Paths (do not update their headers), matched in "/" + the repo-relative path: "/name/" is a directory,
# "/name" a file name, so block.py, clock.ts or website/ are not mistaken for lock files or the mkdocs site/ directory
IGNORE_PATHS = {
    "/.idea/",
    "/.venv/",
    "/venv/",
    "/env/",
    "/node_modules/",
    "/.git/",
    "/__pycache__/",
    "/mkdocs_github_authors.yaml",
    # Build and distribution directories
    "/dist/",
    "/build/",
    "/.eggs/",
    "/site/",  # mkdocs build directory
    # Lock files
    "-lock.",
    # Minified files
    ".min.js",
    ".min.css",
    # Auto-generated files
    "/generated/",
    "/auto_gen/",
    "/next-env.d.ts",
    "/Package.swift",
    "/.eslintrc.js",
    "/.prettierrc.js",
    ".g.dart",
    ".pb.c",
    ".pb.cpp",
    ".pb.h",
    ".pb.js",
    ".pb.py",
    ".pb.swift",
    "/schema.graphql.ts",
    "/schema.graphql.js",
    ".g.swift",
    "/tsconfig.generated.json",
    "/R.java",
    "/R.swift",
    "/BuildConfig.java",
    ".designer.cs",
    "/swagger.yaml",
    "/swagger.yml",
    "/openapi.yaml",
    "/openapi.yml",
}


def update_file(file_path, prefix, block_start, block_end, base_header):
    """Update file with header and proper spacing, respecting Python docstrings."""
    try:
        with open(file_path, encoding="utf-8") as f:
            lines = f.readlines()
    except Exception as e:
        print(f"Error reading {file_path}: {e}")
        return False

    if not lines:
        return False

    # Format the header based on comment style; every COMMENT_MAP entry has a line prefix or a block comment
    formatted_header = f"{prefix}{base_header}\n" if prefix else f"{block_start}{base_header}{block_end}\n"

    # Save original content for comparison, preserving any UTF-8 BOM at byte 0
    original_content = "".join(lines)
    bom = "\ufeff" if lines[0].startswith("\ufeff") else ""
    if bom:
        lines[0] = lines[0][len(bom) :]

    # Create two separate line collections
    prefix_lines = []

    # Check for special first line
    special_line_index = -1
    first_line = lines[0].lower()
    encoding_cookie = r"^[ \t\f]*#.*?coding[:=][ \t]*[-_.a-zA-Z0-9]+"
    if first_line.startswith(("#!", "<?xml", "<!doctype")) or re.match(encoding_cookie, first_line):
        special_line_index = 0
        prefix_lines.append(lines[0])
    if first_line.startswith("#!") and len(lines) > 1 and re.match(encoding_cookie, lines[1]):
        special_line_index = 1
        prefix_lines.append(lines[1])

    start_idx = special_line_index + 1 if special_line_index >= 0 else 0
    end_idx = min(start_idx + 5, len(lines))  # Look in first few lines

    candidate_index = next((i for i in range(start_idx, end_idx) if lines[i].strip()), -1)
    candidate = lines[candidate_index].strip() if candidate_index >= 0 else ""
    header = ""
    if prefix and candidate.startswith(prefix.strip()):
        header = candidate[len(prefix.strip()) :].strip()
    elif block_start and candidate.startswith(block_start.strip()):
        header = candidate[len(block_start.strip()) :]
        if block_end and header.rstrip().endswith(block_end.strip()):
            header = header.rstrip()[: -len(block_end.strip())]
        header = header.strip()
    known_header = (
        header.startswith(("Ultralytics 🚀 AGPL-3.0 License", "Ultralytics Inc. 🚀 Copyright"))
        or (header.startswith("© 2014-") and " Ultralytics Inc." in header)
        or (
            bool(header)
            and re.sub(r"(\d{4}[–-])\d{4}", r"\g<1>YYYY", header)
            == re.sub(r"(\d{4}[–-])\d{4}", r"\g<1>YYYY", base_header)
        )
    )
    header_index = candidate_index if candidate == formatted_header.strip() or known_header else -1

    # Add the formatted header to prefix lines
    prefix_lines.append(formatted_header)

    # Determine where content starts
    if header_index >= 0:
        # Content starts after existing header, keeping its blank lines, such as the two before a top-level def
        content_lines = lines[header_index + 1 :]

    # No header found
    elif special_line_index >= 0:
        # Content starts after special line
        content_lines = lines[special_line_index + 1 :]
    else:
        # No special line, content starts at beginning
        content_lines = lines

    # Add blank line if the first content line isn't blank and isn't a docstring
    if content_lines and content_lines[0].strip() and not content_lines[0].strip().startswith('"""'):
        prefix_lines.append("\n")

    # Combine prefix lines and content lines
    final_lines = prefix_lines + content_lines
    if bom:
        final_lines[0] = bom + final_lines[0]

    # Check if content changed
    new_content = "".join(final_lines)
    if new_content == original_content:
        return False

    # Write updated content
    try:
        with open(file_path, "w", encoding="utf-8") as f:
            f.writelines(final_lines)
        return True
    except Exception as e:
        print(f"Error writing {file_path}: {e}")
        return False


def main(*args, **kwargs):
    """Automates file header updates for supported file types under the current working directory."""
    if str(HEADER).lower() == "false":  # header: false opts out, also for callers outside action.yml
        return
    event = Action(*args, **kwargs)
    current_year = datetime.now(timezone.utc).year
    repository = (event.repository or "").lower()

    # Only process repos owned by the Ultralytics organization
    if repository.startswith("ultralytics/"):
        if event.is_repo_private():
            notice = f"© 2014-{current_year} Ultralytics Inc. 🚀"
            header = f"{notice} All rights reserved. CONFIDENTIAL: Unauthorized use or distribution prohibited."
        else:
            header = "Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license"
    elif HEADER and str(HEADER).lower() not in {"true", "none"}:
        header = HEADER
    else:
        return

    # Update any year range to current year (handles both - and en-dash)
    header = re.sub(r"(\d{4}[–-])\d{4}", rf"\g<1>{current_year}", header)

    directory = Path.cwd()
    total = changed = unchanged = 0
    for ext, comment_style in COMMENT_MAP.items():
        prefix, block_start, block_end = comment_style

        for file_path in directory.rglob(f"*{ext}"):
            # Match against the repo-relative POSIX path so directory entries behave the same on Windows
            relative_path = file_path.relative_to(directory).as_posix()
            if (
                file_path.is_symlink()
                or not file_path.is_file()
                or any(part in f"/{relative_path}" for part in IGNORE_PATHS)
            ):
                continue

            total += 1
            if update_file(file_path, prefix, block_start, block_end, header):
                print(f"Updated: {relative_path}")
                changed += 1
            else:
                unchanged += 1

    print(f"Headers: {total}, Updated: {changed}, Unchanged: {unchanged}")


if __name__ == "__main__":
    main()
