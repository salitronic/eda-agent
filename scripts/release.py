# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Release a version: one commit and tag for it, one starting the next.

Between releases main declares the next version as ``X.Y.Z.devN``, so
``eda-agent --version`` on a build from main never names a release that
has not been published (tests/test_version_is_unreleased.py refuses a
final version on a commit its tag is not on). This script is the only
place a final version is written:

    python scripts/release.py 0.8.6           # commit + tag v0.8.6, then 0.8.7.dev0
    python scripts/release.py 0.8.6 --push    # and push main and the tag

The tag starts .github/workflows/release.yml (PyPI, then the MCP
Registry). Run the full test suite first; the script checks only that
the tree is clean, on main, and declares a .dev version of this release.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

#: Every file that names the package version, and how.
_PYPROJECT = ROOT / "pyproject.toml"
_INIT = ROOT / "src" / "eda_agent" / "__init__.py"
_SERVER_JSON = ROOT / "server.json"
_VERIFICATION = ROOT / "docs" / "RELEASE_VERIFICATION.md"

_FINAL = re.compile(r"^\d+\.\d+\.\d+$")


def _git(*args: str) -> str:
    result = subprocess.run(["git", *args], cwd=str(ROOT), capture_output=True,
                            encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def declared() -> str:
    head = _PYPROJECT.read_text(encoding="utf-8").split("\n[tool.", 1)[0]
    match = re.search(r'^version\s*=\s*"([^"]+)"', head, re.M)
    if not match:
        raise SystemExit("no [project] version in pyproject.toml")
    return match.group(1)


def next_dev(version: str) -> str:
    major, minor, patch = (int(p) for p in version.split("."))
    return f"{major}.{minor}.{patch + 1}.dev0"


def _sub(path: Path, pattern: str, repl: str, count: int) -> None:
    text = path.read_text(encoding="utf-8")
    new, found = re.subn(pattern, repl, text, flags=re.M)
    if found != count:
        raise SystemExit(f"{path.name}: expected {count} version line(s), found {found}")
    path.write_text(new, encoding="utf-8", newline="")


def write_version(version: str) -> list[Path]:
    """Write ``version`` everywhere the package version is named."""
    _sub(_PYPROJECT, r'^(version\s*=\s*)"[^"]+"', rf'\g<1>"{version}"', 1)
    _sub(_INIT, r'^(__version__\s*=\s*)"[^"]+"', rf'\g<1>"{version}"', 1)
    # The entry's own version and its one package's, edited in place so the
    # file keeps its layout.
    _sub(_SERVER_JSON, r'^(\s*"version":\s*)"[^"]+"', rf'\g<1>"{version}"', 2)
    server = json.loads(_SERVER_JSON.read_text(encoding="utf-8"))
    if {server["version"], server["packages"][0]["version"]} != {version}:
        raise SystemExit("server.json: the version lines are not the entry's and its package's")
    # What app_ping should report (tests/test_release_verification_claims.py).
    _sub(_VERIFICATION, r"(`mcp_server_version` = `)[^`]+(`)",
         rf"\g<1>{version}\g<2>", 1)
    return [_PYPROJECT, _INIT, _SERVER_JSON, _VERIFICATION]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("version", help="the release, X.Y.Z")
    parser.add_argument("--push", action="store_true",
                        help="push main and the tag (starts the release workflow)")
    args = parser.parse_args(argv)
    version = args.version.removeprefix("v")
    if not _FINAL.match(version):
        raise SystemExit(f"{version!r} is not X.Y.Z")
    if _git("rev-parse", "--abbrev-ref", "HEAD") != "main":
        raise SystemExit("not on main")
    if _git("status", "--porcelain", "--untracked-files=no"):
        raise SystemExit("the working tree has uncommitted changes")
    if f"v{version}" in _git("tag", "--list").split():
        raise SystemExit(f"v{version} is already tagged")
    current = declared()
    if not current.startswith(f"{version}.dev"):
        raise SystemExit(f"main declares {current}, not a .dev version of {version}")

    paths = write_version(version)
    _git("add", *map(str, paths))
    _git("commit", "-q", "-m", f"Release {version}")
    _git("tag", f"v{version}")
    after = next_dev(version)
    paths = write_version(after)
    _git("add", *map(str, paths))
    _git("commit", "-q", "-m", f"Start {after}")
    print(f"Tagged v{version}; main now declares {after}.")
    if args.push:
        _git("push", "origin", "main", f"v{version}")
        print("Pushed main and the tag.")
    else:
        print(f"Push with: git push origin main v{version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
