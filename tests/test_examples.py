"""Everything a newcomer copies has to run: the examples, and the README's opening."""

from __future__ import annotations

import re
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


@pytest.mark.parametrize("path", sorted((ROOT / "examples").glob("*.py")), ids=lambda p: p.stem)
def test_example(path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    runpy.run_path(str(path), run_name="__main__")
    assert "Peach" in capsys.readouterr().out


def test_readme_quickstart(capsys: pytest.CaptureFixture[str]) -> None:
    section = (ROOT / "README.md").read_text().split("## Quickstart")[1].split("\n### ")[0]
    code = "\n".join(re.findall(r"```python\n(.*?)```", section, re.S))
    exec(compile(code, "README.md", "exec"), {})
    out = capsys.readouterr().out
    shown = re.findall(r"```text\n(.*?)```", section, re.S)
    assert shown and all(block.strip() in out for block in shown)
