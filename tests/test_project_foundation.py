from __future__ import annotations

import re
import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MARKER_RE = re.compile(
    r"^<!-- BL:(MANAGED|USER):([A-Z_]+):(START|END)(?: phase=([a-z0-9_-]+))? -->$"
)


def test_project_targets_python_313_with_required_dependencies() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert config["project"]["requires-python"] == ">=3.13,<3.14"
    assert "Operating System :: MacOS" in config["project"]["classifiers"]
    assert any(item.startswith("jsonschema") for item in config["project"]["dependencies"])
    assert any(item.startswith("pytest") for item in config["dependency-groups"]["dev"])
    assert config["project"]["scripts"]["burst"] == "burst_learning.cli:main"
    force_include = config["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert force_include["schemas/burst-state.schema.json"] == (
        "burst_learning/schemas/burst-state.schema.json"
    )
    assert force_include["schemas/cli-response.schema.json"] == (
        "burst_learning/schemas/cli-response.schema.json"
    )
    assert force_include["templates/LEARN.md"] == (
        "burst_learning/templates/LEARN.md"
    )


def test_readme_contract_links_resolve() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    links = re.findall(r"\[[^]]+\]\(([^)]+)\)", readme)
    local_links = [link for link in links if "://" not in link]

    assert local_links
    assert all((ROOT / link).is_file() for link in local_links)
    assert "auditable workflow controls" in readme
    assert "not adversarial identity authentication" in readme
    assert "complete first draft requires explicit permission" in readme


def test_private_runtime_material_is_ignored() -> None:
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()

    assert "epochs/**" in ignore
    assert "archive/**" in ignore
    assert "library/field-briefs/**" in ignore
    assert "library/INDEX.md" in ignore


def test_learn_template_has_required_sections_and_well_formed_markers() -> None:
    template = (ROOT / "templates" / "LEARN.md").read_text(encoding="utf-8")
    required_headings = (
        "## Status",
        "## Confirmed scope and capstone",
        "## Roadmap",
        "## Current phase",
        "### Why this matters",
        "### What you should understand",
        "### Read",
        "### Do",
        "### Your work",
        "### Questions / confusion",
        "### Hermes review",
        "## Reviewed phases",
        "## Capstone",
        "## Closeout",
    )
    assert all(heading in template for heading in required_headings)

    stack: list[tuple[str, str, str | None]] = []
    seen: set[tuple[str, str, str | None]] = set()
    for line in template.splitlines():
        if not line.startswith("<!-- BL:"):
            continue
        match = MARKER_RE.fullmatch(line)
        assert match is not None, f"malformed ownership marker: {line}"
        owner, name, edge, phase = match.groups()
        key = (owner, name, phase)
        if edge == "START":
            assert not stack, f"nested ownership marker: {line}"
            assert key not in seen, f"duplicate ownership region: {key}"
            stack.append(key)
            seen.add(key)
        else:
            assert stack == [key], f"unmatched ownership marker: {line}"
            stack.pop()

    assert not stack
    assert ("USER", "WORK", "p1") in seen
    assert ("USER", "QUESTIONS", "p1") in seen


def test_package_exposes_version() -> None:
    package_file = ROOT / "src" / "burst_learning" / "__init__.py"
    assert '__version__ = "0.1.0"' in package_file.read_text(encoding="utf-8")
