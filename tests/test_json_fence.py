import importlib.util
from pathlib import Path

import pytest

_path = Path(__file__).resolve().parents[1] / "daemon" / "json_fence.py"
_spec = importlib.util.spec_from_file_location("json_fence", _path)
assert _spec is not None and _spec.loader is not None
json_fence = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(json_fence)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", None),
        ("```python\n{}\n```\n```json\n{}", None),
        ("```json\n\n```", ""),
        ('prose\n```json \n{\n  "key": 1\n}\n```\nmore prose', '{\n  "key": 1\n}'),
        ("```json\n{}\n```\n```json\nnot JSON\n```\n```json\n{}", "not JSON"),
    ],
)
def test_last_json_fence_body(raw, expected):
    assert json_fence.last_json_fence_body(raw) == expected
