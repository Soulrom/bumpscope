import zipfile
from pathlib import Path

import httpx
from packaging.version import InvalidVersion, Version

PYPI_URL = "https://pypi.org/pypi/{package}/{version}/json"
PYPI_PACKAGE_URL = "https://pypi.org/pypi/{package}/json"


class PackageNotFoundError(Exception):
    """The package or version does not exist on PyPI, or has no wheel or no modules to compare."""


def _get_json(url: str, name: str) -> dict:
    """Fetch PyPI JSON. A 404 means `name` (a package, or package and version) does not exist."""
    response = httpx.get(url, timeout=30)
    if response.status_code == 404:
        raise PackageNotFoundError(f"{name} was not found on PyPI")
    response.raise_for_status()
    return response.json()


def _wheel_url(package: str, version: str) -> str:
    data = _get_json(PYPI_URL.format(package=package, version=version), f"{package} {version}")

    wheels = [f for f in data["urls"] if f["packagetype"] == "bdist_wheel"]
    if not wheels:
        raise PackageNotFoundError(f"{package} {version} has no wheel on PyPI")

    # A pure-Python wheel contains all the source we need. Prefer it when present.
    pure = [w for w in wheels if w["filename"].endswith("-none-any.whl")]
    return (pure or wheels)[0]["url"]


def latest_version(package: str) -> str:
    """Return the newest release, skipping pre-releases and releases with only yanked files."""
    data = _get_json(PYPI_PACKAGE_URL.format(package=package), package)

    # Keep the text as PyPI spells it: the per-version URL needs it, not the normalized form.
    versions: dict[Version, str] = {}
    for text, files in data["releases"].items():
        try:
            version = Version(text)
        except InvalidVersion:
            continue
        if version.is_prerelease or all(f.get("yanked") for f in files):
            continue
        versions[version] = text
    if not versions:
        raise PackageNotFoundError(f"{package} has no stable release on PyPI")
    return versions[max(versions)]


def download(package: str, version: str, target: Path) -> Path:
    """Download and unpack a wheel into `target`. Returns the unpacked directory."""
    url = _wheel_url(package, version)
    target.mkdir(parents=True, exist_ok=True)
    wheel_path = target / "package.whl"

    with httpx.stream("GET", url, timeout=60, follow_redirects=True) as response:
        response.raise_for_status()
        with wheel_path.open("wb") as file:
            for chunk in response.iter_bytes():
                file.write(chunk)

    unpacked = target / "unpacked"
    with zipfile.ZipFile(wheel_path) as archive:
        archive.extractall(unpacked)
    return unpacked


def wheel_modules(unpacked: Path) -> list[str]:
    """Find the modules an unpacked wheel provides, e.g. `yaml` for the PyYAML package.

    A regular package stands for everything inside it. A folder without `__init__.py` is a
    namespace package, which several wheels can share, so it is searched for the modules this
    wheel adds to it: `google.cloud.storage`, not `google`.
    """
    names = []
    for entry in sorted(unpacked.iterdir()):
        if entry.is_dir():
            # Not importable: `.dist-info`, `.data`, `demo-stubs`, `numpy.libs`.
            if not entry.name.isidentifier():
                continue
            if (entry / "__init__.py").exists():
                names.append(entry.name)
            else:
                names.extend(f"{entry.name}.{name}" for name in wheel_modules(entry))
        elif entry.suffix == ".py" and entry.stem.isidentifier():
            names.append(entry.stem)
    return names


def has_module(unpacked: Path, module: str) -> bool:
    """Whether an unpacked wheel provides `module`, as a file, a package or a namespace."""
    path = unpacked.joinpath(*module.split("."))
    return path.is_dir() or path.with_suffix(".py").is_file()
