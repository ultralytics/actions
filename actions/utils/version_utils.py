# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

# Functions exported for use in publish workflows (e.g., publish.yml) to check package versions before release

from __future__ import annotations

import re
from pathlib import Path

import requests


def _parse_version_triple(version: str) -> tuple[tuple[int, int, int], bool] | None:
    """Return ((major, minor, patch), is_prerelease) from a semver/PEP 440/pub.dev version string."""
    match = re.match(r"^(\d+)\.(\d+)(?:\.(\d+))?(.*)$", version.strip())
    if not match:
        return None
    triple = (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))
    suffix = match.group(4).split("+", 1)[0].lower()  # ignore build metadata like +1
    prerelease = bool(suffix) and any(tag in suffix for tag in ("a", "b", "rc", "dev", "-"))
    return triple, prerelease


def should_publish(local_version, remote_version):
    """Determine if version should be published based on semver rules."""
    if remote_version:
        local = _parse_version_triple(local_version)
        remote = _parse_version_triple(remote_version)
        if not local or not remote:
            return False
        local_ver, (remote_ver, remote_pre) = local[0], remote
        major_diff, minor_diff, patch_diff = [a - b for a, b in zip(local_ver, remote_ver)]
        return (
            (remote_pre and local_ver == remote_ver)  # final release replacing a pre-release
            or (major_diff == 0 and minor_diff == 0 and 0 < patch_diff <= 2)  # patch diff <=2
            or (major_diff == 0 and minor_diff == 1 and local_ver[2] == 0)  # new minor version
            or (major_diff == 1 and local_ver[1] == 0 and local_ver[2] == 0)  # new major version
        )  # should publish an update
    else:
        return True  # possible first release


def check_pypi_version(pyproject_toml="pyproject.toml"):
    """Compare local and PyPI package versions to determine if a new version should be published."""
    import tomllib  # scope for Python 3.11+

    with open(pyproject_toml, "rb") as f:
        pyproject = tomllib.load(f)

    package_name = pyproject["project"]["name"]
    local_version = pyproject["project"].get("version", "dynamic")

    if local_version == "dynamic":
        attr = pyproject["tool"]["setuptools"]["dynamic"]["version"]["attr"]
        module_path, attr_name = attr.rsplit(".", 1)
        rel = Path(module_path.replace(".", "/"))
        source_file = rel / "__init__.py" if (rel / "__init__.py").is_file() else rel.with_suffix(".py")
        pattern = re.compile(rf"^{re.escape(attr_name)}\s*=\s*['\"]([^'\"]+)['\"]", re.MULTILINE)
        local_version = pattern.search(source_file.read_text(encoding="utf-8")).group(1)

    if not re.match(r"^\d+\.\d+\.\d+$", local_version):
        print(f"WARNING: Incorrect version pattern: {local_version}")
        return local_version, None, False

    response = requests.get(f"https://pypi.org/pypi/{package_name}/json", timeout=30)
    remote_version = None
    if response.status_code != 404:  # only "not found" means a first release; outages must not trigger a publish
        response.raise_for_status()
        if not (remote_version := response.json()["info"]["version"]):
            raise ValueError("PyPI returned an empty version")
    print(f"Local: {local_version}, PyPI: {remote_version or 'Not Found'}")

    return local_version, remote_version, should_publish(local_version, remote_version)


def check_pubdev_version(pubspec_yaml="pubspec.yaml"):
    """Compare local and pub.dev package versions to determine if a new version should be published."""
    content = Path(pubspec_yaml).read_text(encoding="utf-8")
    package_name = re.search(r"^name:\s*['\"]?([^\s#'\"]+)['\"]?", content, re.MULTILINE).group(1)
    local_version = re.search(r"^version:\s*['\"]?([^\s#'\"]+)['\"]?", content, re.MULTILINE).group(1)

    if not re.match(r"^\d+\.\d+\.\d+$", local_version):
        print(f"WARNING: Incorrect version pattern: {local_version}")
        return local_version, None, False

    response = requests.get(f"https://pub.dev/api/packages/{package_name}", timeout=30)
    remote_version = None
    if response.status_code != 404:  # only "not found" means a first release; outages must not trigger a publish
        response.raise_for_status()
        if not (remote_version := response.json()["latest"]["version"]):
            raise ValueError("pub.dev returned an empty version")
    print(f"Local: {local_version}, pub.dev: {remote_version or 'Not Found'}")

    return local_version, remote_version, should_publish(local_version, remote_version)
