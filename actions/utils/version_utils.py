# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license

# Functions exported for use in publish workflows (e.g., publish.yml) to check package versions before release

from __future__ import annotations

import re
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
    if not remote_version:
        return True  # possible first release
    local_ver = (
        local_version if isinstance(local_version, tuple) else tuple(int(x) for x in local_version.strip().split("."))
    )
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
        remote_pre = rv < Version(".".join(map(str, local_ver)))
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
    if not (m := _LOCAL_VERSION_RE.fullmatch(local_version)):
        print(f"WARNING: Incorrect version pattern: {local_version}")
        return local_version, None, False
    local_ver = tuple(int(g) for g in m.groups())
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
    return local_version, remote_version, should_publish(local_ver, remote_version, semver=semver)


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
        pattern = re.compile(rf"^{re.escape(attr_name)}(?:\s*:[^=]+)?\s*=")
        local_version = next(
            (
                line.split("=", 1)[1].split("#", 1)[0].strip().strip("'\"")
                for line in source_file.read_text(encoding="utf-8").splitlines()
                if pattern.match(line)
            ),
            None,
        )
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
