import sys
import unittest

from acp import run_prompt


class AgentTest(unittest.TestCase):
    def test_collects_ordered_chunks(self):
        script = """
import json, sys
for method, result in [('initialize', {'protocolVersion': 1}),
                       ('session/new', {'sessionId': 'test'}),
                       ('session/prompt', {'stopReason': 'end_turn'})]:
    request = json.loads(sys.stdin.readline())
    assert request['method'] == method
    if method == 'session/prompt':
        assert request['params']['prompt'][0]['text'] == 'align'
        for chunk in ['first', ' second']:
            print(json.dumps({'jsonrpc': '2.0', 'method': 'session/update',
                'params': {'sessionId': 'test', 'update': {
                    'sessionUpdate': 'agent_message_chunk',
                    'content': {'type': 'text', 'text': chunk}}}}), flush=True)
    print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': result}), flush=True)
"""
        self.assertEqual(run_prompt([sys.executable, "-c", script], "align"), "first second")

    def test_times_out(self):
        with self.assertRaises(TimeoutError):
            run_prompt([sys.executable, "-c", "import time; time.sleep(30)"], "align", timeout=0.1)
