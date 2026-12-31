"""调用缓存中的 mindcluster-tools，校验本次结果后再部署或比较。"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from sprinkler.auto.bandwidth.common import DEFAULT_ROOTINFO
from sprinkler.base.log import RunLog
from sprinkler.utils.utils import default_config_dir

REPO_URL = "https://gitcode.com/Henry_jihaoen/unofficial-ascend-tools.git"


def _git(directory, *args):
    return subprocess.run(
        ["git", *args], cwd=directory, check=True, timeout=120, stdout=subprocess.PIPE,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    ).stdout.strip()


def _ensure_tool():
    base = default_config_dir()
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    repo = base / "unofficial-ascend-tools"
    for path in (base, repo):
        if os.name == "posix" and path.exists():
            info = path.lstat()
            if info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise PermissionError(f"工具目录必须由当前用户持有且其他用户不可写: {path}")
    if not repo.exists():
        # 拉取中断时不留下半成品，并发首次运行时复用先完成的缓存。
        with TemporaryDirectory(dir=base) as work:
            candidate = Path(work) / "tool"
            _git(work, "clone", "--quiet", "--depth", "1", "--branch", "master", REPO_URL, "tool")
            candidate.chmod(0o700)
            try:
                candidate.rename(repo)
            except OSError:
                if not repo.is_dir():
                    raise
    if not (repo / ".git").is_dir() or _git(repo, "status", "--porcelain", "--ignored", "--untracked-files=all"):
        raise ValueError(f"工具缓存不完整或缓存有改动，请检查 {repo}")
    return repo


def _load_generated(output, directory):
    content = output.read_bytes()
    data = json.loads(content)
    if not isinstance(data, dict):
        raise ValueError("生成的 rootinfo 必须是 JSON 对象")
    ranks = data["rank_list"]
    if not ranks or len(ranks) != data["rank_count"]:
        raise ValueError("生成的设备列表为空或设备数量不符")
    # 原工具在逐卡采集失败后仍可能成功退出并写出不完整的文件。
    for rank in ranks:
        addresses = (addr for layer in rank["level_list"] for addr in layer["rank_addr_list"])
        if not any(addr["addr_type"] == "EID" and addr["addr"] for addr in addresses):
            raise ValueError(f"NPU {rank['device_id']} 未生成 EID")
    if data["version"] == "2.0":
        # A5 按生成时的工作目录解析拓扑路径，保留原工具写出的副本。
        topo = Path(data["topo_file_path"])
        if not topo.is_absolute():
            topo = (directory / topo).absolute()
            data["topo_file_path"] = str(topo)
            content = json.dumps(data, indent=2).encode("utf-8")
        json.loads(topo.read_bytes())
    elif data["version"] != "2.5":
        raise ValueError("不支持的 rootinfo 版本")
    return data, content


def _generate(argv, directory):
    runner = Path(__file__).with_name("_runner.py")
    command = [sys.executable, "-IBS", "-Xutf8", runner, _ensure_tool(), DEFAULT_ROOTINFO, "rootinfo", *argv]
    result = subprocess.run(command, cwd=directory, timeout=180, stdout=subprocess.PIPE, encoding="utf-8")
    if result.returncode:
        raise subprocess.SubprocessError(f"mindcluster-tools rootinfo 退出码为 {result.returncode}")
    if result.stdout.startswith("usage:"):
        print(result.stdout, end="")
        return None
    # 只读取本次生成器确认写入的文件，避免误用历史配置。
    match = re.fullmatch(r"rankinfo \[(.+)\] generated", result.stdout.rstrip().rpartition("\n")[2])
    if not match:
        raise ValueError("生成器未返回本次生成的文件路径")
    return (directory / match.group(1)).absolute()


def _deploy(content, target):
    # 在同一文件系统暂存，写入和权限设置都成功后再原子替换。
    with TemporaryDirectory(dir=target.parent) as work:
        staged = Path(work) / target.name
        staged.write_bytes(content)
        if target.exists():
            previous = target.stat()
            if hasattr(os, "chown"):
                os.chown(staged, previous.st_uid, previous.st_gid)
            staged.chmod(previous.st_mode & 0o777)
        staged.replace(target)


def execute(args):
    deploy = args.rootinfo == "-rootinfo-generate"
    target = Path(DEFAULT_ROOTINFO)
    argv = args.rootinfo_args
    log = None
    try:
        log = RunLog(args, "rootinfo_generate" if deploy else "rootinfo_check")
        if not deploy and log.path is None:
            raise ValueError("校验需要日志目录，请取消 SPRINKLER_STDOUT_LOG_ONLY=1")
        directory = Path.cwd() if deploy or argv else log.path
        output = _generate(argv, directory)
        if output is None:
            return 0
        data, content = _load_generated(output, directory)
        if deploy:
            log.info(f"已生成 {output}")
            _deploy(content, target)
            try:
                log.ok(f"已更新 {target}")
            except OSError as exc:
                print(f"已更新 {target}，但写入日志失败: {exc}", file=sys.stderr)
            return 0

        log.info(f"生成文件: {output}")
        try:
            current = json.loads(target.read_bytes())
        except (OSError, ValueError) as exc:
            log.fail(f"无法读取或解析 {target}: {exc}")
            return 2
        if current == data:
            log.ok("RootInfo 配置一致")
            return 0
        log.fail("RootInfo 配置存在差异")
        return 1
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        message = f"RootInfo 操作失败: {exc}"
        if log is None:
            print(message, file=sys.stderr)
        else:
            try:
                log.fail(message)
            except OSError as log_error:
                print(f"{message}，写入日志失败: {log_error}", file=sys.stderr)
        return 1 if deploy else 2
