import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from hindsight_context import MAX_MCP_RESPONSE_BYTES, RecallClient, bounded_number


class _StreamResponse:
    def __init__(self, lines, content_type='text/event-stream', body=b''):
        self._stream = io.BytesIO(b''.join(lines))
        self._body = body
        self.headers = {'Content-Type': content_type}
        self.readline_sizes = []

    def readline(self, size=-1):
        self.readline_sizes.append(size)
        return self._stream.readline(size)

    def read(self, n=-1):
        return self._body if n < 0 else self._body[:n]

    @property
    def bytes_read(self):
        return self._stream.tell()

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

    def test_rpc_sse_skips_deeply_nested_json_recursion_error(self):
        client = RecallClient({'HINDSIGHT_ENABLED': 'true'})
        nested = (b'[' * 2000) + (b']' * 2000)
        target = json.dumps({'jsonrpc': '2.0', 'id': 1, 'result': {'ok': True}}).encode()
        resp = _StreamResponse([
            b'data: ' + nested + b'\n',
            b'\n',
            b'data: ' + target + b'\n',
            b'\n',
        ])
        with patch('urllib.request.OpenerDirector.open', return_value=resp):
            self.assertEqual(client._rpc('initialize', {}, 1e18, 1), {'ok': True})

    def test_rpc_sse_bounds_single_line_and_cumulative_readline_size(self):
        client = RecallClient({'HINDSIGHT_ENABLED': 'true'})
        huge_unterminated = _StreamResponse([b'data: ' + b'a' * (MAX_MCP_RESPONSE_BYTES + 100000)])
        with patch('urllib.request.OpenerDirector.open', return_value=huge_unterminated):
            with self.assertRaisesRegex(ValueError, 'oversize MCP response'):
                client._rpc('initialize', {}, 1e18, 1)
        self.assertEqual(huge_unterminated.readline_sizes, [MAX_MCP_RESPONSE_BYTES + 1])
        self.assertEqual(huge_unterminated.bytes_read, MAX_MCP_RESPONSE_BYTES + 1)

        first_line = b'event: keepalive\n'
        second_unterminated = b'data: ' + b'b' * (MAX_MCP_RESPONSE_BYTES + 50000)
        cumulative = _StreamResponse([first_line, second_unterminated])
        with patch('urllib.request.OpenerDirector.open', return_value=cumulative):
            with self.assertRaisesRegex(ValueError, 'oversize MCP response'):
                client._rpc('initialize', {}, 1e18, 1)
        self.assertEqual(
            cumulative.readline_sizes,
            [MAX_MCP_RESPONSE_BYTES + 1, MAX_MCP_RESPONSE_BYTES - len(first_line) + 1],
        )
        self.assertEqual(cumulative.bytes_read, MAX_MCP_RESPONSE_BYTES + 1)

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

    def test_rpc_sse_skips_non_json_events_and_matches_content_type_case_insensitively(self):
        client = RecallClient({'HINDSIGHT_ENABLED': 'true'})
        target = json.dumps({'jsonrpc': '2.0', 'id': 1, 'result': {'protocolVersion': '2024-11-05'}}).encode()
        resp = _StreamResponse([
            b'event: endpoint\n',
            b'data: /mcp/messages\n',
            b'\n',
            b'data: ping\n',
            b'\n',
            b'data: ' + target + b'\n',
            b'\n',
        ], content_type='Text/Event-Stream; charset=utf-8')
        with patch('urllib.request.OpenerDirector.open', return_value=resp):
            result = client._rpc('initialize', {}, 1e18, 1)
        self.assertEqual(result, {'protocolVersion': '2024-11-05'})

    def test_rpc_sse_skips_deeply_nested_json_recursion_error(self):
        client = RecallClient({'HINDSIGHT_ENABLED': 'true'})
        nested = (b'[' * 2000) + (b']' * 2000)
        target = json.dumps({'jsonrpc': '2.0', 'id': 1, 'result': {'ok': True}}).encode()
        resp = _StreamResponse([
            b'data: ' + nested + b'\n',
            b'\n',
            b'data: ' + target + b'\n',
            b'\n',
        ])
        with patch('urllib.request.OpenerDirector.open', return_value=resp):
            self.assertEqual(client._rpc('initialize', {}, 1e18, 1), {'ok': True})

    def test_rpc_sse_bounds_single_line_and_cumulative_readline_size(self):
        client = RecallClient({'HINDSIGHT_ENABLED': 'true'})
        huge_unterminated = _StreamResponse([b'data: ' + b'a' * (MAX_MCP_RESPONSE_BYTES + 100000)])
        with patch('urllib.request.OpenerDirector.open', return_value=huge_unterminated):
            with self.assertRaisesRegex(ValueError, 'oversize MCP response'):
                client._rpc('initialize', {}, 1e18, 1)
        self.assertEqual(huge_unterminated.readline_sizes, [MAX_MCP_RESPONSE_BYTES + 1])
        self.assertEqual(huge_unterminated.bytes_read, MAX_MCP_RESPONSE_BYTES + 1)

        first_line = b'event: keepalive\n'
        second_unterminated = b'data: ' + b'b' * (MAX_MCP_RESPONSE_BYTES + 50000)
        cumulative = _StreamResponse([first_line, second_unterminated])
        with patch('urllib.request.OpenerDirector.open', return_value=cumulative):
            with self.assertRaisesRegex(ValueError, 'oversize MCP response'):
                client._rpc('initialize', {}, 1e18, 1)
        self.assertEqual(
            cumulative.readline_sizes,
            [MAX_MCP_RESPONSE_BYTES + 1, MAX_MCP_RESPONSE_BYTES - len(first_line) + 1],
        )
        self.assertEqual(cumulative.bytes_read, MAX_MCP_RESPONSE_BYTES + 1)

    def test_rpc_rejects_boolean_id_and_missing_or_non_object_result(self):
        client = RecallClient({'HINDSIGHT_ENABLED': 'true'})
        for payload in (
            {'jsonrpc': '2.0', 'id': True, 'result': {'ok': True}},
            {'jsonrpc': '1.0', 'id': 1, 'result': {'ok': True}},
            {'jsonrpc': '2.0', 'id': 1, 'error': {}, 'result': {'ok': True}},
            {'jsonrpc': '2.0', 'id': 1, 'result': None},
            {'jsonrpc': '2.0', 'id': 1, 'result': ['not-a-dict']},
            {'jsonrpc': '2.0', 'id': 1},
        ):
            with self.subTest(payload=payload):
                resp = _StreamResponse([], content_type='application/json', body=json.dumps(payload).encode())
                with patch('urllib.request.OpenerDirector.open', return_value=resp):
                    with self.assertRaises(ValueError):
                        client._rpc('initialize', {}, 1e18, 1)

    def test_fetch_handles_non_list_content_and_non_string_protocol_version(self):
        client = RecallClient({'HINDSIGHT_ENABLED': 'true'})
        client._session = 'fixture'
        for bad_tool in ({'content': None}, {'content': 'not-a-list'}):
            with self.subTest(bad_tool=bad_tool):
                with patch.object(client, '_rpc', return_value=bad_tool):
                    with self.assertRaises(ValueError):
                        client._fetch('query', 1e18)

        client2 = RecallClient({'HINDSIGHT_ENABLED': 'true'})
        def fake_rpc(method, params, deadline, request_id=1):
            if method == 'initialize':
                return {'protocolVersion': None}
            if method == 'notifications/initialized':
                return {}
            return {'structuredContent': {'results': []}}
        with patch.object(client2, '_rpc', side_effect=fake_rpc):
            self.assertEqual(client2._fetch('query', 1e18)['status'], 'empty')
        self.assertEqual(client2._protocol, '2024-11-05')


if __name__ == '__main__':
    unittest.main(verbosity=2)
