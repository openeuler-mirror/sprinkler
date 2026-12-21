import os
import unittest
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.cli_adapter import request_from_args
from sprinkler.execution import RunResult
from sprinkler.mcp_adapter import (
    call_feature_tool,
    request_from_tool_arguments,
    tool_definitions,
)


class McpAdapterTest(unittest.TestCase):
    def test_missing_targets_means_local(self):
        request = request_from_tool_arguments("cpu_perf_query", {})
        self.assertEqual(len(request.targets), 1)
        self.assertTrue(request.targets[0].is_local)
        self.assertEqual(request.feature, "cpu_perf_query")

    def test_remote_targets_are_structured(self):
        request = request_from_tool_arguments("cpu_perf_query", {
            "targets": [
                {"host": "192.0.2.1", "user": "root", "password": "p1"},
                {"host": "192.0.2.2", "port": 2222, "user": "admin", "password": "p2"},
            ],
            "parallel": 4,
            "timeout": 7,
            "connect_timeout": 2,
        })
        self.assertEqual([target.host for target in request.targets],
                         ["192.0.2.1", "192.0.2.2"])
        self.assertEqual([target.port for target in request.targets], [22, 2222])
        self.assertEqual([target.user for target in request.targets], ["root", "admin"])
        self.assertEqual([target.password for target in request.targets], ["p1", "p2"])
        self.assertEqual((request.parallel, request.timeout, request.connect_timeout), (4, 7, 2))

    def test_invalid_arguments_raise(self):
        invalid = [
            {"bogus": 1},
            {"targets": "not-a-list"},
            {"targets": [{}]},
            {"targets": [{"host": "192.0.2.1", "port": 0}]},
            {"targets": [{"host": "192.0.2.1", "unexpected": 1}]},
            {"options": {"unknown": 1}},
        ]
        for arguments in invalid:
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                request_from_tool_arguments("cpu_perf_query", arguments)

    def test_unknown_feature_raises(self):
        with self.assertRaisesRegex(ValueError, "unknown feature"):
            request_from_tool_arguments("missing", {})

    def test_call_tool_returns_structured_failure(self):
        result = call_feature_tool("cpu_perf_query", {"targets": "bad"})
        self.assertFalse(result["ok"])
        self.assertTrue(result["errors"])

    def test_call_tool_passes_request_to_shared_execution(self):
        expected = RunResult(feature="cpu_perf_query", ok=True, data={"rows": []})
        with patch("sprinkler.mcp_adapter.run_feature", return_value=expected) as run:
            result = call_feature_tool("cpu_perf_query", {
                "targets": [{"host": "192.0.2.1", "user": "root", "password": "secret"}],
                "parallel": 3,
            })
        request = run.call_args.args[0]
        self.assertEqual(request.parallel, 3)
        self.assertEqual(request.targets[0].host, "192.0.2.1")
        self.assertEqual(result, expected.to_dict())
        self.assertNotIn("secret", str(result))

    def test_tool_definitions_expose_feature_schema(self):
        definitions = {item["name"]: item for item in tool_definitions()}
        self.assertIn("cpu_perf_query", definitions)
        schema = definitions["cpu_perf_query"]["inputSchema"]
        self.assertEqual(schema["type"], "object")
        self.assertIn("targets", schema["properties"])
        self.assertEqual(schema["additionalProperties"], False)

    def test_all_tools_have_descriptions_and_typed_option_schemas(self):
        from sprinkler.execution import list_features

        definitions = {item["name"]: item for item in tool_definitions()}
        for spec in list_features():
            with self.subTest(feature=spec.name):
                definition = definitions[spec.name]
                self.assertTrue(definition["description"])
                self.assertNotIn("Run sprinkler feature", definition["description"])
                properties = definition["inputSchema"]["properties"]["options"]["properties"]
                for name in spec.option_names:
                    schema = properties[name]
                    self.assertTrue(schema.get("description"), name)
                    self.assertTrue("type" in schema or "oneOf" in schema, name)

    def test_connect_features_are_not_registered(self):
        from sprinkler.execution import get_feature, list_features

        names = {item["name"] for item in tool_definitions()}
        self.assertFalse(any(name.endswith("_connect") for name in names))
        self.assertNotIn("cpu_os_connect", {spec.name for spec in list_features()})
        self.assertIsNone(get_feature("cpu_os_connect"))
        with self.assertRaisesRegex(ValueError, "unknown feature"):
            request_from_tool_arguments("cpu_os_connect", {})
        result = call_feature_tool("cpu_os_connect", {"options": {"commands": ["echo hi"]}})
        self.assertFalse(result["ok"])
        self.assertIn("unknown feature", " ".join(result["errors"]))

    def test_urma_cmd_description_and_option_types_are_agent_friendly(self):
        definitions = {item["name"]: item for item in tool_definitions()}
        urma = definitions["urma_cmd"]
        self.assertIn("URMA", urma["description"])
        self.assertIn("不实际打流", urma["description"])
        options = urma["inputSchema"]["properties"]["options"]["properties"]
        self.assertIn("h2d", options["mode"]["enum"])
        self.assertEqual(options["duration"]["type"], "integer")
        self.assertIn("默认", options["duration"]["description"])
        self.assertEqual(options["same_plane"]["type"], "boolean")

    def test_cli_and_mcp_arguments_produce_equivalent_requests(self):
        argv = ["sprinkler", "-cpu-perf-query", "-ip", "192.0.2.1,192.0.2.2",
                "-user", "root,admin", "-pwd", "p1,p2", "-parallel", "3"]
        args = get_args_parser().parse_args(argv[1:])
        with patch.dict(os.environ, {}, clear=True):
            cli_request = request_from_args(args, "cpu_perf_query")
        mcp_request = request_from_tool_arguments("cpu_perf_query", {
            "targets": [
                {"host": "192.0.2.1", "user": "root", "password": "p1"},
                {"host": "192.0.2.2", "user": "admin", "password": "p2"},
            ],
            "parallel": 3,
        })

        def comparable(request):
            return (
                request.feature, request.options, request.parallel, request.timeout,
                request.connect_timeout, request.connection_type,
                tuple((target.host, target.port, target.user, target.password)
                      for target in request.targets),
            )

        self.assertEqual(comparable(cli_request), comparable(mcp_request))


if __name__ == "__main__":
    unittest.main()
