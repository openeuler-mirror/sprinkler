import io
import json
import unittest
from unittest.mock import patch

from sprinkler.mcp.server import SprinklerMCP, _write, serve_stdio


class McpServerTest(unittest.TestCase):
    def setUp(self):
        self.server = SprinklerMCP()

    def test_initialize(self):
        response = self.server.handle({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"},
        })
        self.assertEqual(response["result"]["protocolVersion"], "2024-11-05")
        self.assertIn("tools", response["result"]["capabilities"])

    def test_tools_list_contains_registered_feature(self):
        response = self.server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [tool["name"] for tool in response["result"]["tools"]]
        self.assertIn("cpu_perf_query", names)

    def test_tools_call_uses_shared_adapter(self):
        payload = {"feature": "cpu_perf_query", "ok": True, "data": {},
                   "targets": [], "errors": [], "log_dir": None}
        with patch("sprinkler.mcp.server.call_feature_tool", return_value=payload) as call:
            response = self.server.handle({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "cpu_perf_query", "arguments": {"parallel": 2}},
            })
        call.assert_called_once_with("cpu_perf_query", {"parallel": 2})
        self.assertEqual(response["result"]["structuredContent"], payload)
        self.assertFalse(response["result"]["isError"])

    def test_stdio_accepts_newline_delimited_json(self):
        incoming = io.StringIO("\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        ]) + "\n")
        outgoing = io.StringIO()
        serve_stdio(incoming, outgoing)
        self.assertEqual(json.loads(outgoing.getvalue()),
                         {"jsonrpc": "2.0", "id": 1, "result": {}})

    def test_write_falls_back_to_utf8_buffer_on_encoding_error(self):
        class StrictStream(io.StringIO):
            def __init__(self):
                super().__init__()
                self.buffer = io.BytesIO()

            def write(self, text):
                text.encode("gbk")
                return super().write(text)

        stream = StrictStream()
        _write(stream, {"text": "✓ 中文"})
        self.assertEqual(json.loads(stream.buffer.getvalue().decode("utf-8")),
                         {"text": "✓ 中文"})

    def test_group_filters_tools_and_uses_chinese_server_name(self):
        server = SprinklerMCP("执行与免密")
        initialize = server.handle({
            "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {},
        })
        self.assertEqual(initialize["result"]["serverInfo"]["name"], "执行与免密")
        names = {tool["name"] for tool in
                 server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
                 ["result"]["tools"]}
        self.assertEqual(names, {"execute_npu", "pn_check", "cluster_nopass", "no_pass"})
        response = server.handle({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "flops", "arguments": {}},
        })
        self.assertEqual(response["error"]["code"], -32602)


if __name__ == "__main__":
    unittest.main()
