from __future__ import annotations

import unittest

from runner.auto_agent import CodexCliAgentDriver


class AutoAgentDriverTests(unittest.TestCase):
    def test_detects_official_tapwright_event_formats(self):
        self.assertTrue(CodexCliAgentDriver._has_tapwright_call(
            'mcp_tool_call server=tapwright tool=look'
        ))
        self.assertTrue(CodexCliAgentDriver._has_tapwright_call(
            '{"type":"mcp_tool_call","server":"tapwright","tool":"look"}'
        ))
        self.assertFalse(CodexCliAgentDriver._has_tapwright_call(
            '{"type":"mcp_tool_call","server":"ios_test","tool":"look"}'
        ))
        self.assertFalse(CodexCliAgentDriver._has_tapwright_call('model text only'))

    def test_coerce_output_handles_timeout_bytes(self):
        self.assertEqual(CodexCliAgentDriver._coerce_output(b'abc'), 'abc')
        self.assertEqual(CodexCliAgentDriver._coerce_output(None), '')


if __name__ == '__main__':
    unittest.main()
