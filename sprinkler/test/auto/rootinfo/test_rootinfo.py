"""用本地 Git 仓库和子进程验证 CLI，不访问公网、设备或 /etc。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from sprinkler import run
from sprinkler.arguments import get_args_parser
from sprinkler.auto.rootinfo import rootinfo

CHECK = "-rootinfo-check"
GENERATE = "-rootinfo-generate"
DEFAULT_OUTPUT = Path("new_hccl_rootinfo.json")
DATA = {
    "version": "2.5",
    "rank_count": 1,
    "rank_list": [{
        "device_id": 0,
        "level_list": [{"rank_addr_list": [{"addr_type": "EID", "addr": "1234"}]}],
    }],
}


@pytest.fixture
def target(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(sys.modules, "argcomplete", None)
    monkeypatch.delenv("SPRINKLER_STDOUT_LOG_ONLY", raising=False)
    monkeypatch.setattr("sprinkler.base.log.default_log_root", lambda: tmp_path / "logs")
    monkeypatch.setattr(rootinfo, "default_config_dir", lambda: tmp_path / "cache")
    monkeypatch.setattr(rootinfo, "REPO_URL", str(tmp_path / "offline"))
    system = tmp_path / "hccl_rootinfo.json"
    monkeypatch.setattr(rootinfo, "DEFAULT_ROOTINFO", str(system))
    system.write_bytes(b"original")
    return system


def commit_tool(source):
    subprocess.run(["git", "add", "."], cwd=source, check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.org",
                    "commit", "--no-gpg-sign", "-qm", "fixture"], cwd=source, check=True)


@pytest.fixture
def tool(tmp_path, monkeypatch):
    source = tmp_path / "source"
    main = source / "unofficial_ascend_tools/rankinfo/main.py"
    main.parent.mkdir(parents=True)
    main.write_text(r"""
import argparse
import os
import sys
from pathlib import Path

assert sys.argv[1] == 'rootinfo'
Path(os.environ['ARGS_FILE']).write_text('\n'.join(sys.argv[2:]), encoding='utf-8')
parser = argparse.ArgumentParser(prog="mindcluster-tools rootinfo")
parser.add_argument("--output", default="new_hccl_rootinfo.json")
args, _ = parser.parse_known_args(sys.argv[2:])
if os.environ.get('TOOL_RC'):
    sys.exit(int(os.environ['TOOL_RC']))
with open(args.output, 'w+', encoding='utf-8') as stream:
    stream.write(os.environ['RESULT'])
print(f"rankinfo [{args.output}] generated")
""", encoding="utf-8")
    monkeypatch.setenv("ARGS_FILE", str(tmp_path / "args"))
    monkeypatch.setenv("RESULT", json.dumps(DATA))
    monkeypatch.delenv("TOOL_RC", raising=False)
    subprocess.run(["git", "init", "-q", "-b", "master"], cwd=source, check=True)
    commit_tool(source)
    monkeypatch.setattr(rootinfo, "REPO_URL", source.as_uri())
    return tmp_path / "cache" / "unofficial-ascend-tools"


def test_generate_then_check_offline(target, tool, tmp_path, monkeypatch, capsys):
    assert run.main([GENERATE]) == 0
    assert target.read_bytes() == DEFAULT_OUTPUT.read_bytes()
    log, = (tmp_path / "logs/rootinfo_generate").glob("*/run.log")
    content = log.read_text(encoding="utf-8")
    assert f"INFO | rootinfo_generate | 已生成 {DEFAULT_OUTPUT.absolute()}" in content
    assert f"PASS | rootinfo_generate | 已更新 {target}" in content
    assert Path("args").read_text() == ""
    assert (tool / ".git").is_dir()
    monkeypatch.setattr(rootinfo, "REPO_URL", str(tmp_path / "offline"))
    original = json.dumps(DATA, sort_keys=True, indent=2).encode()
    target.write_bytes(original)
    DEFAULT_OUTPUT.write_bytes(b"keep")
    assert run.main([CHECK]) == 0
    assert DEFAULT_OUTPUT.read_bytes() == b"keep"
    output, = (tmp_path / "logs/rootinfo_check").glob("*/new_hccl_rootinfo.json")
    assert str(output) in capsys.readouterr().out
    assert json.loads(output.read_bytes()) == DATA
    monkeypatch.setenv("RESULT", json.dumps({**DATA, "extra": 1}))
    assert run.main([CHECK, "--generation", "a6"]) == 1
    assert json.loads(DEFAULT_OUTPUT.read_bytes())["extra"] == 1
    assert run.main([CHECK, "--output", "./ccc.json"]) == 1
    assert json.loads(Path("ccc.json").read_bytes())["extra"] == 1
    assert target.read_bytes() == original


def test_a5_relative_paths(target, tool, tmp_path, monkeypatch):
    topo = tmp_path / "my topo.json"
    monkeypatch.setenv("RESULT", json.dumps({**DATA, "version": "2.0", "topo_file_path": topo.name}))
    args = [GENERATE, "-t", topo.name, "-r", "1", "--generation", "a5", "--output=copy.json"]
    assert run.main(args) == 1
    assert target.read_bytes() == b"original"
    topo.write_text("{}")
    assert run.main(args) == 0
    assert json.loads(target.read_bytes())["topo_file_path"] == str(topo)
    assert json.loads(Path("copy.json").read_bytes())["topo_file_path"] == topo.name
    assert Path("args").read_text(encoding="utf-8").splitlines() == args[1:]


@pytest.mark.parametrize("command", [GENERATE, CHECK])
def test_forward_tool_args(target, tool, command):
    target.write_text(json.dumps(DATA))
    argv = ["--output=first.json", "--chip_type=a6", "-r", "1", "--new-option", "a b", "--new-option=2",
            "--output", "./my copy.json", "--hccn_tool_path=./my tool", "-device-online", "-link-mode", "--", "x"]
    assert run.main([command, *argv]) == 0
    assert Path("args").read_text(encoding="utf-8").splitlines() == argv
    assert not Path("first.json").exists()
    assert json.loads(Path("my copy.json").read_bytes()) == DATA


@pytest.mark.parametrize("result", [
    json.dumps({**DATA, "rank_list": [{"device_id": 0, "level_list": []}]}),
    '{"rank_list":[],"rank_count":0}',
    "broken",
])
def test_invalid_result_keeps_system_config(target, tool, monkeypatch, result):
    monkeypatch.setenv("RESULT", result)
    assert run.main([GENERATE]) == 1
    assert run.main([CHECK]) == 2
    assert target.read_bytes() == b"original"


@pytest.mark.parametrize("rc", ["0", "1"])
def test_no_receipt_does_not_reuse_old_file(target, tool, monkeypatch, rc):
    monkeypatch.setenv("TOOL_RC", rc)
    DEFAULT_OUTPUT.write_text(json.dumps(DATA))
    assert run.main([GENERATE]) == 1
    assert target.read_bytes() == b"original"
    assert run.main([CHECK, "--output", str(DEFAULT_OUTPUT)]) == 2


def test_dirty_cache_is_not_executed(target, tool, capsys):
    rootinfo._ensure_tool()
    (tool / "unofficial_ascend_tools/__init__.py").write_text("# unexpected")
    assert run.main([GENERATE]) == 1
    assert "缓存有改动" in capsys.readouterr().out
    assert not Path("args").exists()


def test_latest_master_is_cached_until_manual_update(target, tool, tmp_path):
    source = tmp_path / "source"
    (source / "version").write_text("second")
    commit_tool(source)
    assert rootinfo._ensure_tool() == tool
    assert (tool / "version").read_text() == "second"
    assert subprocess.check_output(["git", "rev-list", "--count", "HEAD"], cwd=tool).strip() == b"1"

    (source / "version").write_text("third")
    commit_tool(source)
    assert (rootinfo._ensure_tool() / "version").read_text() == "second"
    subprocess.run(["git", "pull", "--ff-only"], cwd=tool, check=True)
    assert (rootinfo._ensure_tool() / "version").read_text() == "third"


def test_incomplete_cache_is_not_executed(target, tool):
    tool.mkdir(parents=True)
    assert run.main([CHECK]) == 2
    assert not Path("args").exists()


def test_failed_install_preserves_both_files(target, tool, monkeypatch):
    replace = os.replace

    def deny_install(src, dst):
        if dst == target:
            raise PermissionError("拒绝替换")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", deny_install)
    assert run.main([GENERATE]) == 1
    assert target.read_bytes() == b"original"
    assert json.loads(DEFAULT_OUTPUT.read_bytes()) == DATA
    log, = Path("logs/rootinfo_generate").glob("*/run.log")
    content = log.read_text(encoding="utf-8")
    assert "FAIL | rootinfo_generate | RootInfo 操作失败: 拒绝替换" in content
    assert "已更新" not in content


@pytest.mark.parametrize("command,rc", [(GENERATE, 1), (CHECK, 2)])
def test_refuse_system_output(target, tool, command, rc, capfd):
    assert run.main([command, "--output", str(target)]) == rc
    assert "不能直接写入系统配置" in capfd.readouterr().err
    assert Path("args").read_text().splitlines() == ["--output", str(target)]
    assert target.read_bytes() == b"original"
    alias = Path("alias.json")
    alias.hardlink_to(target)
    assert run.main([command, "--output=alias.json"]) == rc
    assert "不能直接写入系统配置" in capfd.readouterr().err
    assert target.read_bytes() == b"original"


@pytest.mark.parametrize("command,rc", [(GENERATE, 1), (CHECK, 2)])
def test_failed_clone(target, command, rc):
    assert run.main([command]) == rc
    assert not list(Path("cache").iterdir())
    assert target.read_bytes() == b"original"


def test_check_missing_system_file(target, tool, capsys):
    target.unlink()
    assert run.main([CHECK, "--output=copy.json"]) == 2
    assert str(Path("copy.json").absolute()) in capsys.readouterr().out
    assert json.loads(Path("copy.json").read_bytes()) == DATA
    assert not target.exists()


def test_rootinfo_help_group():
    sections = get_args_parser().format_help().split("\n\n")
    rootinfo_help = next((section for section in sections if section.startswith("RootInfo Operations:")), "")
    assert GENERATE in rootinfo_help and CHECK in rootinfo_help
    assert "-urma-bandwidth" not in rootinfo_help


@pytest.mark.parametrize("command", [GENERATE, CHECK])
def test_tool_help(target, tool, command, capsys):
    assert run.main([command, "--help"]) == 0
    assert "usage: mindcluster-tools rootinfo" in capsys.readouterr().out
    assert target.read_bytes() == b"original"


@pytest.mark.parametrize("args", [
    ["-ip", "192.0.2.1", GENERATE],
    ["-ip", "192.0.2.1", CHECK],
    ["-rootinfo-gen"],
    ["-device-online", "--output", "copy.json"],
])
def test_cli_without_download(target, args):
    with pytest.raises(SystemExit) as exc:
        run.main(args)
    assert exc.value.code == 2
    assert not Path("cache").exists()
