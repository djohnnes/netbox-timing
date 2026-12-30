"""Reading the documentation in ``docs/`` for the tests that compare it with the plugin."""

import re
from pathlib import Path

import netbox_timing

_PACKAGE = Path(netbox_timing.__file__).resolve().parent
# The repository is the folder above the package, or this mount point when only the package is
# linked into NetBox.
_REPOSITORIES = (_PACKAGE.parent, Path("/opt/netbox_timing"))

_FENCE = re.compile(r"^```(?P<language>\w*)\n(?P<text>.*?)^```$", re.MULTILINE | re.DOTALL)


def repository() -> Path:
    """Return the folder of the repository; a missing documentation is an error and not a skipped test."""
    for folder in _REPOSITORIES:
        if (folder / "docs" / "config-template.md").is_file():
            return folder
    raise FileNotFoundError("docs/config-template.md was not found; run the tests from a copy of the repository")


def pages() -> dict[str, str]:
    """Return the text of every page of the documentation by its path below ``docs/``."""
    folder = repository() / "docs"
    return {str(path.relative_to(folder)): path.read_text("utf-8") for path in sorted(folder.rglob("*.md"))}


def code_blocks(text: str) -> list[tuple[str, str]]:
    """Return language and text of every fenced code block of a page."""
    return [(match["language"], match["text"]) for match in _FENCE.finditer(text)]


def running_text(text: str) -> str:
    """Return a page without line breaks and emphasis, so that a sentence can be searched for."""
    return " ".join(text.replace("**", "").replace("`", "").split())
