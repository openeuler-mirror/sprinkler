"""sprinkler.connect.ssh.api 核心能力层（run/session/run_many/argv）单元测试。"""


import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from sprinkler.connect.ssh import api


def _fake_result(**overrides):
    base = dict(ok=True, rc=0, error_type="", stdout="", stderr="", elapsed=0.0,
                backend="fake", cmd="x", target="t")
    base.update(overrides)
    return base


class TargetNormalizeTest(unittest.TestCase):
    def test_str_target(self):
        # 显式屏蔽 ssh config 的 User（真实机器上 npu 可能是 HwHiAiUser），只验默认值
        with mock.patch.object(api, "_ssh_config_user", return_value=None):
            target = api._as_target("npu3")
        self.assertEqual((target.name, target.host, target.user, target.port),
                         ("npu3", "npu3", "root", 22))

    def test_dict_target(self):
        target = api._as_target({"name": "n1", "host": "10.0.0.1", "user": "bob", "port": 2222})
        self.assertEqual((target.host, target.user, target.port), ("10.0.0.1", "bob", 2222))

    def test_connection_target_passthrough(self):
        from sprinkler.connect.targets import ConnectionTarget
        original = ConnectionTarget(name="x", host="10.0.0.2")
        self.assertIs(api._as_target(original), original)

    def test_overrides_applied(self):
        target = api._as_target("10.0.0.3", user="admin", port=2200, password="pw")
        self.assertEqual((target.user, target.port, target.password), ("admin", 2200, "pw"))

    def test_empty_target_rejected(self):
        with self.assertRaises(ValueError):
            api._as_target("   ")

    def test_meta_merged(self):
        target = api._as_target({"name": "a", "host": "h", "meta": {"kind": "cpu"}}, meta={"rank": 3})
        self.assertEqual((target.meta or {}).get("kind"), "cpu")
        self.assertEqual((target.meta or {}).get("rank"), 3)


class TransportResolveTest(unittest.TestCase):
    def _t(self, host, **kw):
        return api._as_target(host, **kw)

    def test_alias_prefers_system(self):
        self.assertEqual(api._resolve_transport(self._t("npu3"), "auto", None, "auto"), "system")

    def test_ip_prefers_paramiko(self):
        self.assertEqual(api._resolve_transport(self._t("10.0.0.1"), "auto", None, "auto"),
                         "paramiko")

    def test_password_forces_paramiko_even_for_alias(self):
        self.assertEqual(api._resolve_transport(self._t("npu3"), "auto", "pw", "auto"),
                         "paramiko")

    def test_explicit_wins(self):
        self.assertEqual(api._resolve_transport(self._t("npu3"), "paramiko", None, "auto"),
                         "paramiko")

    def test_invalid_transport(self):
        with self.assertRaises(ValueError):
            api._resolve_transport(self._t("npu3"), "telnet", None, "auto")

    def test_invalid_auth(self):
        with self.assertRaises(ValueError):
            api._resolve_transport(self._t("npu3"), "auto", None, "otp")


class SystemRunTest(unittest.TestCase):
    def _run(self, returncode=0, stdout="", stderr="", exc=None, **kwargs):
        done = mock.Mock(returncode=returncode, stdout=stdout, stderr=stderr)
        with mock.patch.object(api.subprocess, "run",
                               side_effect=exc if exc else None,
                               return_value=None if exc else done) as patched:
            result = api.run("npu3", "uptime", transport="system", **kwargs)
        return result, patched

    def test_success(self):
        result, patched = self._run(stdout="ok\n")
        self.assertTrue(result["ok"])
        self.assertEqual(result["rc"], 0)
        self.assertEqual(result["backend"], "ssh_system")
        self.assertEqual(result["stdout"], "ok\n")
        self.assertNotIn("-tt", patched.call_args[0][0])

    def test_tty_adds_tt(self):
        _result, patched = self._run(tty=True)
        self.assertIn("-tt", patched.call_args[0][0])

    def test_command_failure_rc(self):
        result, _ = self._run(returncode=1, stderr="boom")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "command")

    def test_auth_failure_255(self):
        result, _ = self._run(returncode=255, stderr="Permission denied (publickey)")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "auth")

    def test_config_failure_255(self):
        result, _ = self._run(returncode=255, stderr="Could not resolve hostname npu9")
        self.assertEqual(result["error_type"], "config")

    def test_timeout(self):
        result, _ = self._run(exc=api.subprocess.TimeoutExpired("ssh", 5))
        self.assertEqual(result["error_type"], "timeout")
        self.assertEqual(result["rc"], 124)

    def test_missing_ssh(self):
        result, _ = self._run(exc=FileNotFoundError())
        self.assertEqual(result["error_type"], "dependency")
        self.assertEqual(result["rc"], 127)

    def test_result_contract_keys(self):
        result, _ = self._run()
        for key in api._RESULT_KEYS:
            self.assertIn(key, result)


class ParamikoRunTest(unittest.TestCase):
    def test_passthrough_and_client_closed(self):
        connector = mock.Mock()
        connector._run_paramiko_command.return_value = _fake_result(stdout="hi")
        client = mock.Mock()
        with mock.patch.object(api, "_paramiko_client", return_value=(connector, client)):
            result = api.run("10.0.0.1", "hostname", password="pw")
        self.assertEqual(result["stdout"], "hi")
        connector._run_paramiko_command.assert_called_once()
        client.close.assert_called_once()

    def test_connect_exception_returns_result_and_closes(self):
        with mock.patch.object(api, "_paramiko_client", side_effect=RuntimeError("auth failed")):
            result = api.run("10.0.0.1", "hostname", password="pw")
        self.assertFalse(result["ok"])
        self.assertEqual(result["backend"], "ssh_paramiko")
        self.assertIn("auth failed", result["stderr"])

    def test_timeout_exception_maps_to_timeout(self):
        with mock.patch.object(api, "_paramiko_client", side_effect=TimeoutError("slow")):
            result = api.run("10.0.0.1", "hostname", password="pw")
        self.assertEqual(result["error_type"], "timeout")


class SessionTest(unittest.TestCase):
    def test_paramiko_session_reuses_client(self):
        connector = mock.Mock()
        connector._run_paramiko_command.side_effect = [_fake_result(cmd="a"), _fake_result(cmd="b")]
        client = mock.Mock()
        with mock.patch.object(api, "_paramiko_client", return_value=(connector, client)) as factory:
            with api.Session("10.0.0.1", password="pw") as session:
                self.assertEqual(session.run("a")["cmd"], "a")
                self.assertEqual(session.run("b")["cmd"], "b")
        factory.assert_called_once()
        self.assertEqual(connector._run_paramiko_command.call_count, 2)
        client.close.assert_called_once()

    def test_system_session_spawns_per_command(self):
        with mock.patch.object(api, "_run_via_system", return_value=_fake_result()) as runner:
            with api.Session("npu3") as session:
                session.run("a")
                session.run("b")
        self.assertEqual(runner.call_count, 2)

    def test_run_after_close_raises(self):
        connector = mock.Mock()
        with mock.patch.object(api, "_paramiko_client", return_value=(connector, mock.Mock())):
            session = api.Session("10.0.0.1", password="pw")
            session.close()
            with self.assertRaises(api.SSHError):
                session.run("x")

    def test_empty_command_rejected(self):
        with mock.patch.object(api, "_paramiko_client", return_value=(mock.Mock(), mock.Mock())):
            session = api.Session("10.0.0.1", password="pw")
            with self.assertRaises(ValueError):
                session.run("   ")


class RunManyTest(unittest.TestCase):
    def test_flat_order_and_partial(self):
        calls = []

        def fake_sequence(target, cmds, **kw):
            calls.append(target.host)
            if target.host == "bad":
                return [_fake_result(ok=False, error_type="auth", cmd=c) for c in cmds]
            return [_fake_result(cmd=c) for c in cmds]

        with mock.patch.object(api, "_run_sequence", side_effect=fake_sequence):
            results = api.run_many(["a", "bad", "c"], ["x", "y"], workers=3)

        self.assertEqual(len(results), 6)
        self.assertEqual([r["cmd"] for r in results], ["x", "y"] * 3)
        self.assertEqual(calls, ["a", "bad", "c"])

    def test_fail_fast_raises(self):
        def fake_sequence(target, cmds, **kw):
            if target.host == "bad":
                return [_fake_result(ok=False, error_type="auth", stderr="denied", cmd=c) for c in cmds]
            return [_fake_result(cmd=c) for c in cmds]

        with mock.patch.object(api, "_run_sequence", side_effect=fake_sequence):
            with self.assertRaises(api.SSHError):
                api.run_many(["bad", "ok"], "x", partial=False)

    def test_empty_targets_rejected(self):
        with self.assertRaises(ValueError):
            api.run_many([], "x")

    def test_empty_commands_rejected(self):
        with self.assertRaises(ValueError):
            api.run_many(["a"], [])


class ArgvTest(unittest.TestCase):
    def test_matches_npu_ssh_argv(self):
        from sprinkler.connect.npu_access import npu_ssh_argv
        self.assertEqual(api.argv("10.0.0.1", "df -h"), npu_ssh_argv("10.0.0.1", "df -h"))

    def test_options_override(self):
        argv = api.argv("10.0.0.1", "df -h", tty=False, options="-o BatchMode=yes")
        self.assertEqual(argv[:3], ["ssh", "-o", "BatchMode=yes"])
        self.assertNotIn("-tt", argv)


class SystemFallbackTest(unittest.TestCase):
    """O1：transport="auto" 下别名缺失（config）时自动回退 paramiko。"""

    def _config_error(self):
        return _fake_result(ok=False, rc=255, error_type="config",
                            stderr="Could not resolve hostname no-alias")

    def test_auto_falls_back_when_alias_missing(self):
        with mock.patch.object(api, "_run_via_system", return_value=self._config_error()), \
                mock.patch.object(api, "_run_via_paramiko",
                                  return_value=_fake_result(backend="ssh_paramiko")) as fallback:
            result = api.run("no-alias", "uptime")
        self.assertTrue(result["ok"])
        self.assertEqual(result["backend"], "ssh_paramiko")
        fallback.assert_called_once()

    def test_explicit_system_does_not_fall_back(self):
        with mock.patch.object(api, "_run_via_system", return_value=self._config_error()), \
                mock.patch.object(api, "_run_via_paramiko") as fallback:
            result = api.run("no-alias", "uptime", transport="system")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "config")
        fallback.assert_not_called()

    def test_non_config_error_does_not_fall_back(self):
        failed = _fake_result(ok=False, rc=1, error_type="command", stderr="boom")
        with mock.patch.object(api, "_run_via_system", return_value=failed), \
                mock.patch.object(api, "_run_via_paramiko") as fallback:
            result = api.run("npu0", "false")
        self.assertEqual(result["error_type"], "command")
        fallback.assert_not_called()

    def test_both_fail_keeps_config_error_and_appends_fallback(self):
        with mock.patch.object(api, "_run_via_system", return_value=self._config_error()), \
                mock.patch.object(api, "_run_via_paramiko",
                                  return_value=_fake_result(ok=False, rc=255, error_type="auth",
                                                            stderr="Permission denied")):
            result = api.run("no-alias", "uptime")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "config")
        self.assertIn("paramiko fallback", result["stderr"])

    def test_session_system_falls_back(self):
        with mock.patch.object(api, "_run_via_system", return_value=self._config_error()), \
                mock.patch.object(api, "_run_via_paramiko",
                                  return_value=_fake_result(backend="ssh_paramiko")):
            with api.Session("no-alias") as session:
                self.assertTrue(session.run("uptime")["ok"])


class ProbeFacadeTest(unittest.TestCase):
    def test_delegates_to_ssh_probe(self):
        with mock.patch.object(api._probe, "probe_ssh", return_value=(True, "")) as patched:
            self.assertEqual(api.probe("npu0"), (True, ""))
        patched.assert_called_once_with("npu0", api._probe.DEFAULT_PROBE_TIMEOUT)


class ReviewFixTest(unittest.TestCase):
    """PR #74 检视意见对应的回归用例。"""

    def test_run_keyfile_forces_paramiko_and_passes_through(self):
        with mock.patch.object(api, "_run_via_paramiko",
                               return_value=_fake_result(backend="ssh_paramiko")) as paramiko_run, \
                mock.patch.object(api, "_run_via_system") as system_run:
            result = api.run("npu0", "true", keyfile="/keys/id_x")
        self.assertTrue(result["ok"])
        paramiko_run.assert_called_once()
        self.assertEqual(paramiko_run.call_args.kwargs["keyfile"], "/keys/id_x")
        system_run.assert_not_called()

    def test_run_dict_target_password_uses_paramiko(self):
        with mock.patch.object(api, "_run_via_paramiko",
                               return_value=_fake_result(backend="ssh_paramiko")) as paramiko_run, \
                mock.patch.object(api, "_run_via_system") as system_run:
            api.run({"host": "npu0", "password": "pw"}, "true")
        paramiko_run.assert_called_once()
        self.assertEqual(paramiko_run.call_args.kwargs["password"], "pw")
        system_run.assert_not_called()

    def test_session_target_password_uses_paramiko(self):
        connector = mock.Mock()
        with mock.patch.object(api, "_paramiko_client",
                               return_value=(connector, mock.Mock())) as factory:
            api.Session(api.ConnectionTarget(name="npu0", host="npu0", password="pw"))
        factory.assert_called_once()
        self.assertEqual(factory.call_args.kwargs["password"], "pw")

    def test_session_passes_keyfile_and_command_timeout(self):
        connector = mock.Mock()
        with mock.patch.object(api, "_paramiko_client",
                               return_value=(connector, mock.Mock())) as factory:
            api.Session("10.0.0.1", keyfile="/k/id", timeout=10, command_timeout=45)
        kwargs = factory.call_args.kwargs
        self.assertEqual(kwargs["keyfile"], "/k/id")
        self.assertEqual(kwargs["command_timeout"], 45)
        self.assertEqual(kwargs["timeout"], 10)

    def test_session_run_timeout_passthrough(self):
        connector = mock.Mock()
        connector._run_paramiko_command.return_value = _fake_result()
        with mock.patch.object(api, "_paramiko_client", return_value=(connector, mock.Mock())):
            with api.Session("10.0.0.1", password="pw", command_timeout=30) as session:
                session.run("df -h", timeout=5)
        self.assertEqual(connector._run_paramiko_command.call_args.kwargs["timeout"], 5)

    def test_run_many_passes_keyfile(self):
        with mock.patch.object(api, "_run_sequence",
                               return_value=[_fake_result()]) as seq:
            api.run_many(["a"], "x", keyfile="/k/id")
        self.assertEqual(seq.call_args.kwargs["keyfile"], "/k/id")


class AliasConfigUserTest(unittest.TestCase):
    """字符串别名未显式给 user 时，跟随 ~/.ssh/config 的 User（s118 npu 是 HwHiAiUser）。"""

    def test_string_alias_uses_ssh_config_user(self):
        with mock.patch.object(api, "_ssh_config_user", return_value="HwHiAiUser"):
            target = api._as_target("npu0")
        self.assertEqual(target.user, "HwHiAiUser")

    def test_explicit_user_wins_over_config(self):
        with mock.patch.object(api, "_ssh_config_user", return_value="HwHiAiUser"):
            target = api._as_target("npu0", user="root")
        self.assertEqual(target.user, "root")

    def test_no_config_user_keeps_root(self):
        with mock.patch.object(api, "_ssh_config_user", return_value=None):
            target = api._as_target("npu0")
        self.assertEqual(target.user, "root")

    def test_system_argv_uses_config_user(self):
        with mock.patch.object(api, "_ssh_config_user", return_value="HwHiAiUser"):
            target = api._as_target("npu0")
        argv = api._system_argv(target, "uname -m", timeout=30, tty=False)
        self.assertIn("HwHiAiUser@npu0", argv)

    def test_run_uses_config_user(self):
        with mock.patch.object(api, "_ssh_config_user", return_value="HwHiAiUser"), \
                mock.patch.object(api, "_run_via_system", return_value=_fake_result()) as runner:
            api.run("npu0", "uname -m")
        self.assertEqual(runner.call_args.args[0].user, "HwHiAiUser")

    def test_ssh_config_user_parses_explicit_config(self):
        import tempfile
        fh = tempfile.NamedTemporaryFile("w", suffix="sshconfig", delete=False, encoding="utf-8")
        fh.write("Host zz-config-alias\n    HostName 10.0.99.9\n    User HwHiAiUser\n")
        fh.close()
        api._SSH_CONFIG_USER_CACHE.pop("zz-config-alias", None)
        try:
            with mock.patch.object(api.os.path, "expanduser", return_value=fh.name):
                self.assertEqual(api._ssh_config_user("zz-config-alias"), "HwHiAiUser")
        finally:
            os.unlink(fh.name)
            api._SSH_CONFIG_USER_CACHE.pop("zz-config-alias", None)
