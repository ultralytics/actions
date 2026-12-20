# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

# Functions exported for use in publish workflows (e.g., publish.yml) to check package versions before release

from __future__ import annotations

import ast
import re
import tokenize
from pathlib import Path

import requests

_LOCAL_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_SEMVER_RE = re.compile(
    r"(\d+)\.(\d+)\.(\d+)"
    r"(?P<pre>-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)


def should_publish(local_version, remote_version, *, semver: bool = False):
    """Determine if version should be published based on semver rules."""
    if not (local_m := _LOCAL_VERSION_RE.fullmatch(local_version.strip())):
        return False
    if not remote_version:
        return True  # possible first release
    local_ver = tuple(int(g) for g in local_m.groups())
    if semver:
        if not (m := _SEMVER_RE.fullmatch(remote_version.strip())):
            raise ValueError(f"Unsupported remote version format: {remote_version!r}")
        remote_ver = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
        remote_pre = bool(m.group("pre"))
    else:
        from packaging.version import InvalidVersion, Version

        try:
            rv = Version(remote_version)
        except InvalidVersion as e:
            raise ValueError(f"Unsupported remote version format: {remote_version!r}") from e
        if rv.epoch != 0:
            return False  # epoch-0 local version is older than any positive epoch
        parts = rv.release
        remote_ver = (parts[0], parts[1] if len(parts) > 1 else 0, parts[2] if len(parts) > 2 else 0)
        remote_pre = rv < Version(local_version)
    major_diff, minor_diff, patch_diff = [a - b for a, b in zip(local_ver, remote_ver)]
    return (
        (remote_pre and local_ver == remote_ver)  # final release replacing a pre-release
        or (major_diff == 0 and minor_diff == 0 and 0 < patch_diff <= 2)  # patch diff <=2
        or (major_diff == 0 and minor_diff == 1 and local_ver[2] == 0)  # new minor version
        or (major_diff == 1 and local_ver[1] == 0 and local_ver[2] == 0)  # new major version
    )


def _compare_registry_version(
    local_version: str, registry: str, url: str, key_path: tuple[str, ...], *, semver: bool = False
):
    """Compare local semver version against a package registry JSON endpoint."""
    if not _LOCAL_VERSION_RE.fullmatch(local_version):
        print(f"WARNING: Incorrect version pattern: {local_version}")
        return local_version, None, False
    response = requests.get(url, timeout=30)
    remote_version = None
    if response.status_code != 404:  # only "not found" means a first release; outages must not trigger a publish
        response.raise_for_status()
        data = response.json()
        for key in key_path:
            data = data[key]
        if not (remote_version := data):
            raise ValueError(f"{registry} returned an empty version")
    print(f"Local: {local_version}, {registry}: {remote_version or 'Not Found'}")
    return local_version, remote_version, should_publish(local_version, remote_version, semver=semver)


def _read_attr_literal(source_file: Path, attr_name: str) -> str:
    """Read the last top-level string literal assignment to `attr_name` using Python's tokenizer."""
    with source_file.open("rb") as f:
        tokens = [t for t in tokenize.tokenize(f.readline) if t.type not in (tokenize.COMMENT, tokenize.ENCODING)]
    ends = {tokenize.NEWLINE, tokenize.ENDMARKER, tokenize.SEMI}

    def advance(idx: int, stop: set[int]) -> int:
        d = 0
        while idx < len(tokens) and not (d == 0 and tokens[idx].exact_type in stop):
            if tokens[idx].type == tokenize.OP:
                d += (tokens[idx].string in {"(", "[", "{"}) - (tokens[idx].string in {")", "]", "}"})
            idx += 1
        return idx

    value, i, depth = None, 0, 0
    while i < len(tokens):
        t = tokens[i]
        if depth == 0 and t.type == tokenize.NAME and t.string == attr_name and t.start[1] == 0:
            j = (
                advance(i + 2, ends | {tokenize.EQUAL})
                if i + 1 < len(tokens) and tokens[i + 1].exact_type == tokenize.COLON
                else i + 1
            )
            if j < len(tokens) and tokens[j].exact_type == tokenize.EQUAL:
                k = advance(j + 1, ends)
                try:
                    val = ast.literal_eval(" ".join(tok.string for tok in tokens[j + 1 : k] if tok.type != tokenize.NL))
                except (SyntaxError, ValueError) as e:
                    raise ValueError(f"Dynamic version {attr_name!r} in {source_file} must be a string literal") from e
                if not isinstance(val, str):
                    raise ValueError(f"Dynamic version {attr_name!r} in {source_file} must be a string literal")
                value, i = val, k
                continue
        if t.type == tokenize.OP:
            depth += (t.string in {"(", "[", "{"}) - (t.string in {")", "]", "}"})
        i += 1
    if value is None:
        raise ValueError(f"Could not find dynamic version {attr_name!r} in {source_file}")
    return value


def check_pypi_version(pyproject_toml="pyproject.toml"):
    """Compare local and PyPI package versions to determine if a new version should be published."""
    import tomllib  # scope for Python 3.11+

    with open(pyproject_toml, "rb") as f:
        pyproject = tomllib.load(f)
    package_name = pyproject["project"]["name"]
    local_version = pyproject["project"].get("version", "dynamic")
    if local_version == "dynamic":
        module_path, attr_name = pyproject["tool"]["setuptools"]["dynamic"]["version"]["attr"].rsplit(".", 1)
        rel = Path(pyproject_toml).parent / module_path.replace(".", "/")
        source_file = rel / "__init__.py" if (rel / "__init__.py").is_file() else rel.with_suffix(".py")
        local_version = _read_attr_literal(source_file, attr_name)
    return _compare_registry_version(
        local_version, "PyPI", f"https://pypi.org/pypi/{package_name}/json", ("info", "version")
    )


def _pubspec_field(content: str, key: str) -> str:
    """Return a complete top-level YAML scalar field from pubspec.yaml."""
    pattern = rf"^{key}:[ \t]+(?:'([^'\r\n]*)'|\"([^\"\r\n]*)\"|([^\s#'\"][^\r\n]*?))[ \t]*(?:[ \t]+#[^\r\n]*)?\r?$"
    if not (m := re.search(pattern, content, re.MULTILINE)):
        raise ValueError(f"Could not parse {key!r} from pubspec.yaml")
    return next(g for g in m.groups() if g is not None)


def check_pubdev_version(pubspec_yaml="pubspec.yaml"):
    """Compare local and pub.dev package versions to determine if a new version should be published."""
    content = Path(pubspec_yaml).read_text(encoding="utf-8")
    package_name = _pubspec_field(content, "name")
    local_version = _pubspec_field(content, "version")
    return _compare_registry_version(
        local_version, "pub.dev", f"https://pub.dev/api/packages/{package_name}", ("latest", "version"), semver=True
    )
