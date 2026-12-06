import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import describe_columns as dc


class Reply:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps({'choices': [{'message': {'content': '{"ok":true}'}}], 'usage': {}}).encode()


@pytest.mark.parametrize('status', [500, 524])
def test_gateway_failures_retry_then_return_the_response(monkeypatch, tmp_path, status):
    attempts = []
    waits = []

    def post(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise urllib.error.HTTPError('https://example.test', status, 'gateway', {}, io.BytesIO(b'gateway'))
        return Reply()

    monkeypatch.setattr(dc.urllib.request, 'urlopen', post)
    monkeypatch.setattr(dc.time, 'sleep', waits.append)
    llm = dc.Voyager({**dc.DEFAULTS, 'retry_waits': [0]}, tmp_path / 'calls.jsonl')
    llm.key = 'unit-test-placeholder'
    assert llm._post({'model': 'test'}) == ('{"ok":true}', {})
    assert len(attempts) == 2 and waits == [0]


def test_rate_limit_retries_are_bounded(monkeypatch, tmp_path):
    attempts = []
    waits = []

    def limited(*args, **kwargs):
        attempts.append(1)
        raise urllib.error.HTTPError('https://example.test', 429, 'rate limited', {}, io.BytesIO(b'limited'))

    monkeypatch.setattr(dc.urllib.request, 'urlopen', limited)
    monkeypatch.setattr(dc.time, 'sleep', waits.append)
    llm = dc.Voyager({**dc.DEFAULTS, 'retry_waits': [0, 0]}, tmp_path / 'calls.jsonl')
    llm.key = 'unit-test-placeholder'
    with pytest.raises(RuntimeError, match='Voyager 429'):
        llm._post({'model': 'test'})
    assert len(attempts) == 3 and waits == [60, 60]
