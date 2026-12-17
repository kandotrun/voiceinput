import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from hindsight_context import RecallClient, bounded_number


class _StreamResponse:
    def __init__(self, lines, content_type='text/event-stream', body=b''):
        self._lines = lines
        self._body = body
        self.headers = {'Content-Type': content_type}

    def __iter__(self):
        return iter(self._lines)

    def read(self, n=-1):
        return self._body if n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class HindsightContextUnitTests(unittest.TestCase):
    def test_bounded_number_rejects_booleans(self):
        self.assertEqual(bounded_number(True, 4.0, 0.1, 10.0), 4.0)
        self.assertEqual(bounded_number(False, 4.0, 0.0, 10.0), 4.0)
        self.assertEqual(bounded_number('2.5', 4.0, 0.1, 10.0), 2.5)

    def test_rpc_rejects_custom_port_and_bare_ts_net_host(self):
        for bad_url in (
            'https://.ts.net/mcp/kan-memory-v2/',
            'https://host.ts.net:8443/mcp/kan-memory-v2/',
            'https://user:pass@host.ts.net/mcp/kan-memory-v2/',
        ):
            client = RecallClient({'HINDSIGHT_ENABLED': 'true', 'HINDSIGHT_MCP_URL': bad_url})
            with self.subTest(url=bad_url), self.assertRaises(ValueError):
                client._rpc('initialize', {}, 1e18, 1)

        ok_client = RecallClient({
            'HINDSIGHT_ENABLED': 'true',
            'HINDSIGHT_MCP_URL': 'https://host.ts.net:443/mcp/kan-memory-v2/',
        })
        frame = json.dumps({'jsonrpc': '2.0', 'id': 1, 'result': {'ok': True}}).encode()
        resp = _StreamResponse([], content_type='application/json', body=frame)
        with patch('urllib.request.OpenerDirector.open', return_value=resp):
            self.assertEqual(ok_client._rpc('initialize', {}, 1e18, 1), {'ok': True})

    def test_rpc_sse_flushes_final_event_at_eof_without_trailing_blank_line(self):
        client = RecallClient({'HINDSIGHT_ENABLED': 'true'})
        frame = json.dumps({'jsonrpc': '2.0', 'id': 1, 'result': {'protocolVersion': '2024-11-05'}}).encode()
        resp = _StreamResponse([b'data: ' + frame + b'\n'])
        with patch('urllib.request.OpenerDirector.open', return_value=resp):
            result = client._rpc('initialize', {}, 1e18, 1)
        self.assertEqual(result, {'protocolVersion': '2024-11-05'})

    def test_rpc_ignores_non_object_sse_events_and_rejects_non_object_json_reply(self):
        client = RecallClient({'HINDSIGHT_ENABLED': 'true'})
        target = json.dumps({'jsonrpc': '2.0', 'id': 2, 'result': {'ok': True}}).encode()
        resp = _StreamResponse([
            b'data: ["heartbeat"]\n',
            b'\n',
            b'data: ' + target + b'\n',
            b'\n',
        ])
        with patch('urllib.request.OpenerDirector.open', return_value=resp):
            result = client._rpc('tools/call', {}, 1e18, 2)
        self.assertEqual(result, {'ok': True})

        bad_json_resp = _StreamResponse([], content_type='application/json', body=b'[1, 2, 3]')
        with patch('urllib.request.OpenerDirector.open', return_value=bad_json_resp):
            with self.assertRaises(ValueError):
                client._rpc('tools/call', {}, 1e18, 2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
