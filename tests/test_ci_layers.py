"""Every test file belongs to one product-layer step in CI."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CI = ROOT / ".github" / "workflows" / "ci.yml"


def test_every_test_file_is_named_in_a_ci_layer():
    text = CI.read_text(encoding="utf-8")
    commands = re.findall(r"python -m pytest ([^\n]+)", text)
    named = []
    for command in commands:
        named.extend(re.findall(r"tests/(test_\w+\.py)", command))
    disk = sorted(p.name for p in (ROOT / "tests").glob("test_*.py"))
    counts = {}
    for name in named:
        counts[name] = counts.get(name, 0) + 1
    duplicated = sorted(name for name, count in counts.items() if count > 1)
    missing = sorted(set(disk) - set(named))
    unknown = sorted(set(named) - set(disk))
    assert duplicated == []
    assert missing == []
    assert unknown == []
