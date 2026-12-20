# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

# Functions exported for use in publish workflows (e.g., publish.yml) to check package versions before release

from __future__ import annotations

import ast
import re
from pathlib import Path

import requests

_LOCAL_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_PEP440_RE = re.compile(
    r"v?(?:0!)?(?P<rel>\d+(?:\.\d+)*)"
    r"(?P<pre>[._-]?(?:alpha|beta|preview|pre|rc|a|b|c)(?:[._-]?\d+)?)?"
    r"(?P<post>(?:[._-]?(?:post|rev|r)(?:[._-]?\d+)?|-\d+))?"
    r"(?P<dev>[._-]?dev(?:[._-]?\d+)?)?"
    r"(?:\+[0-9A-Za-z]+(?:[._-][0-9A-Za-z]+)*)?",
    re.IGNORECASE,
)
_SEMVER_RE = re.compile(
    r"(\d+)\.(\d+)\.(\d+)"
    r"(?P<pre>-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)


def _parse_remote_version(version: str, semver: bool = False) -> tuple[tuple[int, int, int], bool] | None:
    """Return ((major, minor, patch), is_prerelease_of_triple) under PEP 440 (PyPI) or SemVer 2.0 (pub.dev)."""
    if semver:
        if not (m := _SEMVER_RE.fullmatch(version.strip())):
            return None
        return (int(m.group(1)), int(m.group(2)), int(m.group(3))), bool(m.group("pre"))
    if not (m := _PEP440_RE.fullmatch(version.strip())):
        return None
    parts = tuple(int(p) for p in m.group("rel").split("."))
    triple = (parts[0], parts[1] if len(parts) > 1 else 0, parts[2] if len(parts) > 2 else 0)
    # Only prereleases of this exact triple (not e.g. 1.2.3.1a1 > 1.2.3 or 1.2.3.post1.dev0 > 1.2.3) precede it
    is_pre = bool(m.group("pre") or (m.group("dev") and not m.group("post"))) and not any(parts[3:])
    return triple, is_pre


def should_publish(local_version, remote_version, *, semver: bool = False):
    """Determine if version should be published based on semver rules."""
    if not (local_m := _LOCAL_VERSION_RE.fullmatch(local_version.strip())):
        return False
    if not remote_version:
        return True  # possible first release
    remote = _parse_remote_version(remote_version, semver=semver)
    if not remote:
        raise ValueError(f"Unsupported remote version format: {remote_version!r}")
    local_ver = tuple(int(g) for g in local_m.groups())
    remote_ver, remote_pre = remote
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
        tree = ast.parse(source_file.read_bytes(), filename=str(source_file))
        local_version = None
        for node in tree.body:
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets = (node.target,)
            else:
                continue
            if any(isinstance(t, ast.Name) and t.id == attr_name for t in targets):
                if not (isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
                    raise ValueError(f"Dynamic version {attr_name!r} in {source_file} must be a string literal")
                local_version = node.value.value
        if local_version is None:
            raise ValueError(f"Could not find dynamic version {attr_name!r} in {source_file}")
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
