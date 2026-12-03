"""Read bounded Python execution metadata without running a repository build."""
from __future__ import annotations

import ast
import configparser
import fnmatch
import hashlib
import os
import re
import stat
import tomllib
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import InvalidWheelFilename, canonicalize_name, parse_wheel_filename
from packaging.version import InvalidVersion, Version

from .config import Settings
from .intelligence import linked_path, safe_path

METADATA = ("pyproject.toml", "pytest.ini", "requirements.txt", "requirements.lock",
            "requirements-test.txt", ".python-version")
OTHER_LOCKS = ("uv.lock", "poetry.lock", "Pipfile.lock", "pdm.lock", "pylock.toml")
PIN = re.compile(r"([a-zA-Z0-9][a-zA-Z0-9._-]*)\s*==\s*([a-zA-Z0-9_.+!-]+)((?:\s+--hash=sha256:[a-fA-F0-9]{64})*)")
PYTHON = re.compile(r"3\.(?:1[1-9]|[2-9][0-9])(?:\.\d+)?")
MAX_METADATA = 64_000
MAX_WHEELS_BYTES = 128 * 1024**2


def read_metadata_file(path: Path) -> str | None:
    try:
        expected = path.lstat()
    except FileNotFoundError:
        return None
    if linked_path(path) or not stat.S_ISREG(expected.st_mode) or expected.st_nlink != 1:
        raise ValueError(f"Python execution metadata must be a regular file: {path.name}")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        actual = os.fstat(stream.fileno())
        if not os.path.samestat(expected, actual) or actual.st_nlink != 1 or actual.st_size > MAX_METADATA:
            raise ValueError(f"Python execution metadata exceeds its limit or changed: {path.name}")
        content = stream.read(MAX_METADATA + 1)
    if len(content) > MAX_METADATA:
        raise ValueError(f"Python execution metadata exceeds its limit: {path.name}")
    return content.decode("utf-8-sig").replace("\r\n", "\n")


def repository_metadata(root: Path) -> dict[str, str]:
    metadata = {name: value for name in METADATA if (value := read_metadata_file(root / name)) is not None}
    # Other lock formats require an exported flat lock. Track their presence without reading their contents.
    return {**metadata, **{name: "" for name in OTHER_LOCKS if (root / name).exists()}}


def pins(content: str) -> dict[str, tuple[str, frozenset[str]]]:
    result = {}
    for text in re.sub(r"\\\n", " ", content).splitlines():
        line = text.partition("#")[0].strip()
        if not line:
            continue
        match = PIN.fullmatch(line)
        if not match:
            raise ValueError("Use exact name==version pins and optional SHA-256 hashes in Python requirements.")
        name, version, hashes = match.groups()
        canonical = canonicalize_name(name)
        try:
            Version(version)
        except InvalidVersion:
            raise ValueError(f"Invalid pinned version for {canonical}.") from None
        if canonical in result:
            raise ValueError(f"Python requirements list {canonical} more than once.")
        result[canonical] = (version, frozenset(value.split(":")[1].lower() for value in hashes.split()))
    return result


def _words(value: object, setting: str) -> list[str]:
    if isinstance(value, str):
        value = value.split()
    if (not isinstance(value, list) or len(value) > 20 or
            any(not isinstance(word, str) or not re.fullmatch(r"[A-Za-z0-9_./*?+-]{1,120}", word)
                or word.startswith(("-", "/")) or ".." in word for word in value)):
        raise ValueError(f"Unsupported pytest {setting} setting.")
    return value


def _pytest_functions(files: dict[str, str]) -> bool:
    for path, source in files.items():
        if not fnmatch.fnmatchcase(Path(path).name, "test_*.py") and not path.endswith(("_test.py", "conftest.py")):
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        def test_method(node):
            return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")

        def pytest_class(node):
            return (isinstance(node, ast.ClassDef) and node.name.startswith("Test")
                    and not any((isinstance(base, ast.Name) and base.id == "TestCase")
                                or (isinstance(base, ast.Attribute) and base.attr == "TestCase")
                                for base in node.bases)
                    and any(test_method(method) for method in node.body))

        if path.endswith(("conftest.py", "_test.py")) or any(
            test_method(node) or pytest_class(node) for node in tree.body
        ):
            return True
    return False


def project_plan(root: Path, files: dict[str, str], metadata: dict[str, str], settings: Settings) -> dict:
    try:
        project_file = tomllib.loads(metadata.get("pyproject.toml", ""))
        project = project_file.get("project", {})
        tool = project_file.get("tool", {}).get("pytest", {})
        config = tool.get("ini_options", tool)
        if "pytest.ini" in metadata:
            ini = configparser.ConfigParser(interpolation=None)
            ini.read_string(metadata["pytest.ini"])
            config = dict(ini["pytest"]) if ini.has_section("pytest") else {}
        if not isinstance(config, dict) or not isinstance(project, dict):
            raise ValueError("Invalid Python project configuration.")
        constraint = SpecifierSet(project.get("requires-python", ""))
    except (ValueError, AttributeError, TypeError, configparser.Error):
        raise ValueError("Could not read pyproject.toml or pytest.ini Python test metadata.") from None

    requested = metadata.get(".python-version", "").strip()
    images = {"3.11": settings.image, **settings.python_images}
    if ".python-version" in metadata and not PYTHON.fullmatch(requested):
        raise ValueError(".python-version must specify one supported Python 3 minor or exact patch version.")
    if requested:
        version = ".".join(requested.split(".")[:2])
    else:
        # A patch-level predicate is checked inside the selected image against its actual interpreter.
        version = next((minor for minor in sorted(images, key=lambda v: tuple(map(int, v.split("."))))
                        if any(constraint.contains(f"{minor}.{patch}") for patch in range(100))), "")
    if version not in images or (requested and not any(constraint.contains(
            requested if requested.count(".") == 2 else f"{version}.{patch}") for patch in range(100))):
        raise ValueError("No configured local Python image matches the repository's Python version.")

    req_file = next((name for name in ("requirements.lock", "requirements.txt") if name in metadata), None)
    if req_file != "requirements.lock" and any(name in metadata for name in OTHER_LOCKS):
        raise ValueError("Export the repository lock as exact pins in requirements.lock.")
    requirements = pins(metadata[req_file]) if req_file else {}
    if "requirements-test.txt" in metadata:
        for name, pin in pins(metadata["requirements-test.txt"]).items():
            if name in requirements and requirements[name] != pin:
                raise ValueError(f"Conflicting pins for {name} in Python requirements.")
            requirements[name] = pin
    dependencies = project.get("dependencies", [])
    if not isinstance(dependencies, list):
        raise ValueError("Project dependencies must be a list.")
    for item in dependencies:
        try:
            requirement = Requirement(item)
        except (InvalidRequirement, TypeError):
            raise ValueError("Invalid Python project dependency.") from None
        name = canonicalize_name(requirement.name)
        if (requirement.url or name not in requirements or
                not requirement.specifier.contains(requirements[name][0], prereleases=True)):
            raise ValueError(f"Include a compatible exact pin for {name} in requirements.lock or requirements.txt.")

    pytest = ("pytest.ini" in metadata or "pytest" in project_file.get("tool", {})
              or "pytest" in requirements or _pytest_functions(files))
    testpaths = _words(config.get("testpaths", []), "testpaths")
    pythonpath = _words(config.get("pythonpath", ["src"] if any(p.startswith("src/") for p in files) else []), "pythonpath")
    patterns = _words(config.get("python_files", ["test_*.py", "*_test.py"]), "python_files")
    if not patterns or any("/" in pattern for pattern in patterns):
        raise ValueError("pytest python_files must contain file name patterns.")
    for path in [*testpaths, *pythonpath]:
        if path != ".":
            safe_path(root, path)
    protected = [p for p in files if any(p == base or p.startswith(base.rstrip("/") + "/")
                                      for base in testpaths if base != ".")
                 or any(fnmatch.fnmatchcase(Path(p).name, pattern) for pattern in patterns)]
    return dict(framework="pytest" if pytest else "unittest", python_minor=version, requested=requested,
                requires_python=str(constraint), image=images[version], dependency_file=req_file,
                requirements=requirements, testpaths=testpaths, pythonpath=pythonpath, python_files=patterns,
                test_files=sorted(protected), coverage=settings.test_coverage)


def prepare_wheels(plan: dict, wheelhouse: Path | None, destination: Path) -> list[str]:
    required = dict(plan["requirements"])
    tools = ({"pytest"} if plan["framework"] == "pytest" else set()) | ({"coverage"} if plan["coverage"] else set())
    if not required and not tools:
        return []
    if wheelhouse is None or not wheelhouse.is_dir() or linked_path(wheelhouse):
        raise ValueError("Configure FIXFORGE_WHEELHOUSE with approved local Python wheels and tools.lock.")
    if tools:
        tool_pins = pins(read_metadata_file(wheelhouse / "tools.lock") or "")
        if not tools <= (required.keys() | tool_pins.keys()):
            raise ValueError("Pin pytest and coverage as needed in the operator wheelhouse tools.lock.")
        required = {**tool_pins, **required}
    wheel_paths: dict[str, list[Path]] = {name: [] for name in required}
    for path in sorted(wheelhouse.glob("*.whl")):
        try:
            name, version, _, _ = parse_wheel_filename(path.name)
        except InvalidWheelFilename:
            continue
        if name in required and SpecifierSet(f"=={required[name][0]}").contains(version, prereleases=True):
            wheel_paths[name].append(path)
    destination.mkdir()
    pending_bytes = MAX_WHEELS_BYTES
    install = []
    for name, (version, accepted) in sorted(required.items()):
        hashes = set()
        for path in wheel_paths[name]:
            entry = path.lstat()
            if linked_path(path) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
                raise ValueError("The wheelhouse contains a linked or non-regular wheel.")
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            with os.fdopen(os.open(path, flags), "rb") as stream:
                if not os.path.samestat(entry, os.fstat(stream.fileno())) or entry.st_size > pending_bytes:
                    raise ValueError("The selected wheels exceeded the staging limit or changed.")
                content = stream.read(min(pending_bytes + 1, entry.st_size + 1))
            if len(content) != entry.st_size:
                raise ValueError("A wheel changed during staging.")
            sha = hashlib.sha256(content).hexdigest()
            if not accepted or sha in accepted:
                (destination / path.name).write_bytes(content)
                hashes.add(sha)
                pending_bytes -= len(content)
        if not hashes:
            raise ValueError(f"The approved local wheelhouse is missing a matching wheel for {name}=={version}.")
        install.append(f"{name}=={version}" + "".join(f" --hash=sha256:{sha}" for sha in sorted(hashes)))
    return install
