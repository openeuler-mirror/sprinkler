import os
import unittest
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.cli_adapter import request_from_args
from sprinkler.mcp.adapter import call_feature_tool, request_from_tool_arguments, tool_definitions
from sprinkler.mcp.schemas import FEATURE_DESCRIPTIONS, FEATURE_GROUPS


class McpAdapterTest(unittest.TestCase):
    def test_missing_targets_means_local(self):
        request = request_from_tool_arguments("cpu_perf_query", {})
        self.assertEqual(len(request.targets), 1)
        self.assertTrue(request.targets[0].is_local)

    def test_remote_targets_are_structured(self):
        request = request_from_tool_arguments("cpu_perf_query", {
            "targets": [
                {"host": "192.0.2.1", "user": "root", "password": "p1"},
                {"host": "192.0.2.2", "port": 2222, "user": "admin", "password": "p2"},
            ],
            "parallel": 4,
        })
        self.assertEqual([target.host for target in request.targets],
                         ["192.0.2.1", "192.0.2.2"])
        self.assertEqual([target.port for target in request.targets], [22, 2222])
        self.assertEqual(request.parallel, 4)

    def test_invalid_arguments_raise(self):
        for arguments in ({"bogus": 1}, {"targets": "not-a-list"},
                          {"targets": [{}]}, {"options": {"unknown": 1}}):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                request_from_tool_arguments("cpu_perf_query", arguments)

    def test_options_are_validated_against_advertised_schema(self):
        invalid = [
            ("stop_firewall", {"stop": "false"}),
            ("no_pass", {"showpw": "false"}),
            ("cluster_nopass", {"fix_pub": 1}),
            ("cpu_perf_query", {"unknown": True}),
        ]
        for feature, options in invalid:
            with self.subTest(feature=feature, options=options), self.assertRaises(ValueError):
                request_from_tool_arguments(feature, {
                    "targets": [{"host": "192.0.2.1"}], "options": options})

    def test_invalid_option_never_reaches_feature_handler(self):
        with patch("sprinkler.mcp.adapter.run_feature") as run:
            result = call_feature_tool("stop_firewall", {
                "targets": [{"host": "192.0.2.1"}], "options": {"stop": "false"}})
        self.assertFalse(result["ok"])
        self.assertIn("boolean", result["errors"][0])
        run.assert_not_called()

    def test_valid_option_shapes_are_accepted(self):
        for feature, options in (
                ("stop_firewall", {"stop": True}),
                ("no_pass", {"showpw": False}),
                ("cluster_nopass", {"fix_pub": True}),
                ("config_hugepage", {"hugepages_count": 0}),
                ("npu_bin_check", {"ranks": [0, 1]}),
                ("npu_bin_check", {"ranks": "0-1"}),
                ("urma_bandwidth", {"urma_bandwidth": ["h2d", "0-7"]})):
            with self.subTest(feature=feature, options=options):
                request_from_tool_arguments(feature, {
                    "targets": [{"host": "192.0.2.1"}], "options": options})

    def test_feature_descriptions_match_registered_features(self):
        names = {item["name"] for item in tool_definitions()}
        self.assertEqual(set(FEATURE_DESCRIPTIONS), names)
        self.assertNotIn("check_board_id", FEATURE_DESCRIPTIONS)
        self.assertNotIn("npu-bin-check", FEATURE_DESCRIPTIONS)

    def test_feature_groups_partition_registered_features(self):
        names = [name for group in FEATURE_GROUPS.values() for name in group]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(names), set(FEATURE_DESCRIPTIONS))

    def test_tool_definitions_can_filter_a_group(self):
        names = {item["name"] for item in tool_definitions(FEATURE_GROUPS["执行与免密"])}
        self.assertEqual(names, {"execute_npu", "pn_check", "cluster_nopass", "no_pass"})

    def test_tool_definitions_expose_feature_schema(self):
        definitions = {item["name"]: item for item in tool_definitions()}
        schema = definitions["cpu_perf_query"]["inputSchema"]
        self.assertEqual(schema["type"], "object")
        self.assertIn("targets", schema["properties"])
        self.assertEqual(schema["additionalProperties"], False)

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
