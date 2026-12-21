import io
import json
import unittest
from unittest.mock import patch

from sprinkler.mcp_server import SprinklerMCP, serve_stdio


class McpServerTest(unittest.TestCase):
    def setUp(self):
        self.server = SprinklerMCP()

    def test_initialize(self):
        response = self.server.handle({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                       "clientInfo": {"name": "test", "version": "1"}},
        })
        self.assertEqual(response["id"], 1)
        self.assertEqual(response["result"]["protocolVersion"], "2024-11-05")
        self.assertIn("tools", response["result"]["capabilities"])
        self.assertEqual(response["result"]["serverInfo"]["name"], "sprinkler")

    def test_initialized_notification_has_no_response(self):
        self.assertIsNone(self.server.handle({
            "jsonrpc": "2.0", "method": "notifications/initialized",
        }))
        self.assertIsNone(self.server.handle({
            "jsonrpc": "2.0", "method": "notifications/other", "params": {},
        }))

    def test_tools_list_contains_registered_feature(self):
        response = self.server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [tool["name"] for tool in response["result"]["tools"]]
        self.assertIn("cpu_perf_query", names)
        self.assertFalse(any(name.endswith("_connect") for name in names))
        tool = next(tool for tool in response["result"]["tools"] if tool["name"] == "cpu_perf_query")
        self.assertIn("inputSchema", tool)

    def test_tools_call_uses_shared_adapter(self):
        payload = {"feature": "cpu_perf_query", "ok": True, "data": {"rows": []},
                   "targets": [], "errors": [], "log_dir": None}
        with patch("sprinkler.mcp_server.call_feature_tool", return_value=payload) as call:
            response = self.server.handle({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "cpu_perf_query", "arguments": {"parallel": 2}},
            })
        call.assert_called_once_with("cpu_perf_query", {"parallel": 2})
        result = response["result"]
        self.assertEqual(result["structuredContent"], payload)
        self.assertEqual(json.loads(result["content"][0]["text"]), payload)
        self.assertFalse(result["isError"])

    def test_tools_call_failure_is_marked(self):
        payload = {"feature": "cpu_perf_query", "ok": False, "data": {},
                   "targets": [], "errors": ["bad"], "log_dir": None}
        with patch("sprinkler.mcp_server.call_feature_tool", return_value=payload):
            response = self.server.handle({
                "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {"name": "cpu_perf_query", "arguments": {}},
            })
        self.assertTrue(response["result"]["isError"])

    def test_unknown_method_and_bad_request(self):
        response = self.server.handle({"jsonrpc": "2.0", "id": 5, "method": "unknown"})
        self.assertEqual(response["error"]["code"], -32601)
        response = self.server.handle({"method": "initialize"})
        self.assertEqual(response["error"]["code"], -32600)

    def test_stdio_accepts_newline_delimited_json(self):
        incoming = io.StringIO("\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
            "not json",
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        ]) + "\n")
        outgoing = io.StringIO()
        serve_stdio(incoming, outgoing)
        messages = [json.loads(line) for line in outgoing.getvalue().splitlines()]
        self.assertEqual(messages[0], {"jsonrpc": "2.0", "id": 1, "result": {}})
        self.assertEqual(messages[1]["error"]["code"], -32700)
        self.assertEqual(len(messages), 2)


if __name__ == "__main__":
    unittest.main()
