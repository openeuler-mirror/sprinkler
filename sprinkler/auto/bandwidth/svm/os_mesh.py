"""多机 SVM 打流（OS 两两互打）。

控制机负责编排：对每一个无序 OS 对（源 OS, 目的 OS），在源 OS 上起
`st_svm_p2p_cs_test_server`，在目的 OS 上执行 `st_svm_p2p_cs_test_client`，
每个 OS 对执行 device_num × device_num 个卡对（默认 8×8=64）。

目标来自 -node / -xlsx：目标是远端 OS（不含本机），本机始终作为源 OS 插入
列表最前面参与打流；N 个 OS（含本机）两两分组，OS 对按轮转赛程分组：
偶数 N 为 N-1 轮、每轮 N/2 对并发；奇数 N 为 N 轮、每轮 (N-1)/2 对并发。
每对 OS 内部沿用 8 组 × 8 卡对的互斥分组。
"""

import subprocess
import threading
import time
import uuid

from sprinkler.auto.bandwidth.svm import multi
from sprinkler.auto.bandwidth.svm.commands import (
    case_timeout,
    client_case_command,
    client_script,
    pair_log_name,
    quote,
    server_run_script,
)
from sprinkler.auto.bandwidth.svm.multi import (
    SERVER_READY_TIMEOUT,
    CleanupRegistry,
    _SERVER_FAIL_RE,
    _SERVER_READY_RE,
    _check_remote_target,
    _check_server_indexes,
    _ensure_os_nopass,
    _stop_remote_process,
    _stop_server,
    card_groups,
    terminate_process,
)
from sprinkler.auto.bandwidth.svm.output import (
    SECTION_CASE_RUN,
    SECTION_SUMMARY,
    PairLogParser,
    _stream_output,
    case_outcome,
)
from sprinkler.auto.bandwidth.svm.report import (
    REPORT_FILENAME,
    write_os_mesh_report,
)
from sprinkler.auto.bandwidth.svm.schedule import round_robin_pairs
from sprinkler.connect.ssh.os import SSHOSConnector
from sprinkler.connect.targets import ConnectionTarget, TargetContext


def _pair_dir(run_log, source, target):
    if run_log.path is None:
        return None
    name = f"os-{run_log.formatter.safe_name(source.host)}-to-{run_log.formatter.safe_name(target.host)}"
    return run_log.path / name


def _write_card_logs(pair_dir, groups, pair_logs, args, source_ip, target_ip):
    for group in groups:
        for source, destination in group:
            name = pair_log_name(source_ip, source, target_ip, destination)
            content = pair_logs.get(name)
            if content is None:
                continue
            path = pair_dir / name
            with path.open("w", encoding="utf-8", errors="replace") as fp:
                fp.write(f"# 命令: "
                         f"{client_case_command(args, source, destination, source_ip)}\n")
                fp.write(content)
                if content and not content.endswith("\n"):
                    fp.write("\n")


def _record_server_line(text, ready_devices, failed_devices):
    match = _SERVER_READY_RE.search(text)
    if match:
        ready_devices.add(int(match.group(1)))
        return
    match = _SERVER_FAIL_RE.search(text)
    if match:
        failed_devices.add(int(match.group(1)))


def _server_ready_text(host, ready_devices, failed_devices, device_num):
    text = f"{host} 上的 server 已就绪: {len(ready_devices)}/{device_num} 个设备等待连接"
    if failed_devices:
        text += f"，{len(failed_devices)} 个设备启动失败"
    return text


def _wait_local_ready(run_log, host, ready_event, reader_done, ready_devices,
                      failed_devices, device_num):
    deadline = time.monotonic() + SERVER_READY_TIMEOUT
    while not (ready_event.is_set() or reader_done.is_set()):
        if time.monotonic() >= deadline:
            break
        time.sleep(0.2)
    if ready_event.is_set():
        run_log.info(_server_ready_text(host, ready_devices, failed_devices,
                                        device_num))
        return True
    if reader_done.is_set():
        run_log.fail(f"错误: {host} 上的 server 在客户端启动前退出")
    else:
        run_log.fail(f"错误: 等待 {host} 上的 server 就绪超时（{SERVER_READY_TIMEOUT}s）")
    return False


def _start_local_server(args, run_log, verbose, log_file, host, cleanup):
    raw_fp = log_file.open("w", encoding="utf-8", errors="replace") if log_file else None
    process = subprocess.Popen(server_run_script(args),
                               stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT,
                               text=True,
                               encoding="utf-8",
                               errors="replace",
                               bufsize=1,
                               shell=True,
                               start_new_session=True)
    token = uuid.uuid4().hex
    cleanup.register(token, lambda: terminate_process(process))
    if cleanup.cancelled:
        cleanup.unregister(token)
        if raw_fp is not None:
            raw_fp.close()
        return None
    ready_devices = set()
    failed_devices = set()
    ready_event = threading.Event()
    reader_done = threading.Event()

    def _on_line(text):
        _record_server_line(text, ready_devices, failed_devices)
        if len(ready_devices | failed_devices) >= args.device_num:
            ready_event.set()

    def _read():
        try:
            _stream_output(process, run_log, raw_fp, verbose=verbose,
                           on_line=_on_line)
        finally:
            reader_done.set()

    reader = threading.Thread(target=_read, daemon=True)
    reader.start()
    ready = _wait_local_ready(run_log, host, ready_event, reader_done,
                              ready_devices, failed_devices, args.device_num)
    if not ready:
        _stop_server(process, reader)
        reader.join(timeout=5)
        cleanup.unregister(token)
        if raw_fp is not None:
            raw_fp.close()
        return None
    return {"process": process, "reader": reader, "log": raw_fp,
            "token": token}


def _finish_local_server(handle, cleanup):
    _stop_server(handle["process"], handle["reader"])
    handle["reader"].join(timeout=5)
    cleanup.unregister(handle["token"])
    if handle["log"] is not None:
        handle["log"].close()


def _server_log_path(pair_dir):
    return pair_dir / "server.log" if pair_dir is not None else None


def _start_remote_server(args, run_log, source, cleanup):
    conn = SSHOSConnector()
    conn.command_timeout = max(conn.command_timeout, 60)
    remote_dir = f"/tmp/svm_os_mesh_{uuid.uuid4().hex[:8]}"
    remote_log = f"{remote_dir}/server.log"
    remote_pid = f"{remote_dir}/server.pid"
    token = uuid.uuid4().hex
    cleanup.register(
        token,
        lambda: _stop_remote_process(conn, source, remote_pid, remove_path=remote_dir))
    if cleanup.cancelled:
        cleanup.unregister(token)
        return None
    quoted_dir = quote(remote_dir)
    created = conn.run_command(None, source, f"mkdir -p {quoted_dir}")
    if not created.get("ok", False):
        run_log.fail(f"错误: OS {source.host} 创建临时目录失败")
        cleanup.unregister(token)
        return None
    start_cmd = (f"setsid sh -c {quote(server_run_script(args, remote=True))} "
                 f"> {quote(remote_log)} 2>&1 < /dev/null & "
                 f"echo $! > {quote(remote_pid)}")
    started = conn.run_command(None, source, start_cmd)
    if not started.get("ok", False):
        run_log.fail(f"错误: {source.host} 上的 server 启动失败: "
                     f"{started.get('stderr') or started.get('error_type') or ''}")
        _stop_remote_process(conn, source, remote_pid, remove_path=remote_dir)
        cleanup.unregister(token)
        return None
    if cleanup.cancelled:
        _stop_remote_process(conn, source, remote_pid, remove_path=remote_dir)
        cleanup.unregister(token)
        return None

    ready_devices = set()
    failed_devices = set()
    deadline = time.monotonic() + SERVER_READY_TIMEOUT
    state = "ALIVE"
    while time.monotonic() < deadline:
        poll_cmd = (f"tail -n 200 {quote(remote_log)} 2>/dev/null; "
                    f"echo '@@@SVM_SERVER_STATE'; "
                    f"if [ -f {quote(remote_pid)} ] && "
                    f"kill -0 $(cat {quote(remote_pid)}) 2>/dev/null; "
                    f"then echo ALIVE; else echo DEAD; fi")
        polled = conn.run_command(None, source, poll_cmd)
        text = polled.get("stdout", "") or ""
        for line in text.splitlines():
            _record_server_line(line, ready_devices, failed_devices)
        markers = set(text.splitlines())
        state = "DEAD" if "DEAD" in markers else "ALIVE"
        if len(ready_devices | failed_devices) >= args.device_num:
            break
        if state == "DEAD":
            break
        time.sleep(2)

    ready = len(ready_devices | failed_devices) >= args.device_num
    if not ready:
        detail = "提前退出" if state == "DEAD" else f"就绪超时（{SERVER_READY_TIMEOUT}s）"
        run_log.fail(f"错误: {source.host} 上的 server {detail}")
        _stop_remote_process(conn, source, remote_pid, remove_path=remote_dir)
        cleanup.unregister(token)
        return None
    run_log.info(_server_ready_text(source.host, ready_devices, failed_devices,
                                    args.device_num))
    return {"conn": conn, "source": source, "dir": remote_dir,
            "log": remote_log, "pid": remote_pid, "token": token}


def _finish_remote_server(handle, run_log, pair_dir, verbose, cleanup):
    conn = handle["conn"]
    source = handle["source"]
    _stop_remote_process(conn, source, handle["pid"])
    fetched = conn.run_command(None, source, f"cat {quote(handle['log'])} 2>/dev/null")
    text = fetched.get("stdout", "") or ""
    conn.run_command(None, source, f"rm -rf {quote(handle['dir'])}")
    cleanup.unregister(handle["token"])
    if pair_dir is not None:
        with (pair_dir / "server.log").open("w", encoding="utf-8", errors="replace") as fp:
            fp.write(text)
    if verbose:
        for line in text.splitlines():
            run_log.info(line)


def _client_timeout(args, groups):
    timeout = case_timeout(args)
    if timeout <= 0:
        return 3600
    return max(3600, len(groups) * (timeout + 60) + 300)


def _run_local_dest(run_log, command, timeout, label, cleanup):
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=True,
        start_new_session=True,
    )
    token = uuid.uuid4().hex
    cleanup.register(token, lambda: terminate_process(process))
    try:
        if cleanup.cancelled:
            terminate_process(process)
            return ""
        try:
            output, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            terminate_process(process)
            output, _ = process.communicate()
            run_log.fail(f"{label} 目的侧执行超时（{timeout}s）")
            return output or ""
        except Exception:
            terminate_process(process)
            raise
        if process.returncode != 0:
            run_log.fail(f"{label} 目的侧执行失败: rc={process.returncode}")
        return output or ""
    finally:
        cleanup.unregister(token)


def _run_dest_clients(args, run_log, target, source_ip, groups, label, cleanup,
                      on_output=None):
    command = client_script(args, groups, source_ip, target.host,
                            timeout=case_timeout(args))
    run_log.detail(f"{label} destination command: {command}")
    if multi.is_local_host(target.host):
        output = _run_local_dest(run_log, command, _client_timeout(args, groups),
                                 label, cleanup)
        if on_output is not None:
            on_output(output)
        return output
    conn = SSHOSConnector()
    conn.command_timeout = max(conn.command_timeout, _client_timeout(args, groups))
    tag = uuid.uuid4().hex[:8]
    remote_pid = f"/tmp/svm_clients_{tag}.pid"
    cancel_flag = f"/tmp/svm_clients_{tag}.flag"
    wrapped = (f"echo $$ > {quote(remote_pid)}; "
               f"if [ -f {quote(cancel_flag)} ]; then "
               f"rm -f {quote(remote_pid)} {quote(cancel_flag)}; exit 0; fi; "
               f"{command}; rm -f {quote(remote_pid)} {quote(cancel_flag)}")
    token = uuid.uuid4().hex

    def _cancel():
        conn.run_command(
            None, target,
            f"touch {quote(cancel_flag)}; "
            f"if [ -f {quote(remote_pid)} ]; then "
            f"p=$(cat {quote(remote_pid)}); "
            f"kill -TERM -$p 2>/dev/null || "
            f"{{ pkill -TERM -P $p 2>/dev/null; kill -TERM $p 2>/dev/null; }}; sleep 1; "
            f"kill -KILL -$p 2>/dev/null || "
            f"{{ pkill -KILL -P $p 2>/dev/null; kill -KILL $p 2>/dev/null; }}; "
            f"rm -f {quote(remote_pid)} {quote(cancel_flag)}; fi")

    def _safe_cancel():
        try:
            _cancel()
        except Exception:
            pass

    cleanup.register(token, _cancel)
    streamed = False

    def _emit(text):
        nonlocal streamed
        streamed = True
        if on_output is not None:
            on_output(text)

    try:
        if cleanup.cancelled:
            return ""
        if on_output is not None:
            result = conn.run_command(None, target, wrapped, on_stdout=_emit)
        else:
            result = conn.run_command(None, target, wrapped)
        stdout = result.get("stdout", "") or ""
        if on_output is not None and not streamed:
            on_output(stdout)
        if not result.get("ok", False):
            detail = (result.get("stderr") or result.get("error_type")
                      or f"rc={result.get('returncode')}")
            run_log.fail(f"{label} 目的侧执行失败: {detail}")
            _safe_cancel()
        return stdout
    except Exception:
        _safe_cancel()
        raise
    finally:
        cleanup.unregister(token)


def _failed_pair(source, target, expected_cards, pair_tag=""):
    tag = f"[{pair_tag}] " if pair_tag else ""
    return {"source": source.host, "target": target.host, "success": 0,
            "fail": 0, "missing": expected_cards, "pass": False, "elapsed": 0.0,
            "outcome": (f"{tag}client {target.host}->server {source.host}: "
                        f"未执行, 无结果 {expected_cards}")}


def _execute_os_pair(args, run_log, verbose, source, target, groups,
                     expected_cards, pair_dir, cleanup, pair_tag=""):
    started = time.monotonic()
    tag = f"[{pair_tag}] " if pair_tag else ""
    label = f"{tag}client {target.host}->server {source.host}"
    run_log.info(f"{label}: 开始执行（{expected_cards} 个卡对）")
    if pair_dir is not None:
        pair_dir.mkdir(parents=True, exist_ok=True)
    local_source = multi.is_local_host(source.host)
    source_ip = multi.local_ip_for(target.host) if local_source else source.host

    expected_pairs = [(s, d) for group in groups for s, d in group]
    pair_index = {pair: index for index, pair in enumerate(expected_pairs, 1)}
    pair_by_name = {pair_log_name(source_ip, s, target.host, d): (s, d)
                    for s, d in expected_pairs}
    outcomes = {}

    def _case_prefix(pair):
        src, dst = pair
        return (f"{tag}用例 {pair_index[pair]}/{expected_cards}: "
                f"{target.host}:NPU{dst}->{source_ip}:NPU{src}")

    def _on_block(name, content):
        pair = pair_by_name.get(name)
        if pair is None or pair in outcomes:
            return
        result = case_outcome(content)
        outcomes[pair] = result
        if result == "test_success":
            run_log.ok(f"{_case_prefix(pair)} [test_success]")
        elif result == "test_fail":
            run_log.fail(f"{_case_prefix(pair)} [test_fail]")
        else:
            run_log.fail(f"{_case_prefix(pair)} [无结果，判失败]")

    def _on_line(line):
        if verbose:
            run_log.info(line)

    parser = PairLogParser(_on_block, on_line=_on_line)
    server_mode = "本地" if local_source else "远端"
    run_log.info(f"{tag}启动 {source.host} 上的 server（{server_mode}）")
    if local_source:
        def start_server():
            return _start_local_server(args, run_log, verbose,
                                       _server_log_path(pair_dir), source.host,
                                       cleanup)

        def finish_server(handle):
            _finish_local_server(handle, cleanup)
    else:
        def start_server():
            return _start_remote_server(args, run_log, source, cleanup)

        def finish_server(handle):
            _finish_remote_server(handle, run_log, pair_dir, verbose, cleanup)
    try:
        handle = start_server()
        if handle is None:
            run_log.info(f"{tag}结束 {source.host} 上的 server")
            return _failed_pair(source, target, expected_cards, pair_tag)
        try:
            _run_dest_clients(args, run_log, target, source_ip, groups, label,
                              cleanup, on_output=parser.feed)
        finally:
            run_log.info(f"{tag}结束 {source.host} 上的 server")
            finish_server(handle)
    except Exception as exc:
        run_log.fail(f"{label} 执行异常: {exc}")
        return _failed_pair(source, target, expected_cards, pair_tag)
    parser.close()

    if pair_dir is not None:
        _write_card_logs(pair_dir, groups, parser.blocks, args, source_ip,
                         target.host)

    dst_success = sum(1 for pair in expected_pairs
                      if outcomes.get(pair) == "test_success")
    dst_fail = sum(1 for pair in expected_pairs
                   if outcomes.get(pair) == "test_fail")
    missing = [pair for pair in expected_pairs if outcomes.get(pair) is None]
    for pair in missing:
        if pair not in outcomes:
            run_log.fail(f"{_case_prefix(pair)} [无结果，判失败]")

    failed = dst_fail
    passed = failed == 0 and len(missing) == 0 and dst_success == expected_cards
    elapsed = time.monotonic() - started
    outcome = (f"{label}: test_success {dst_success}/{expected_cards}, "
               f"test_fail {dst_fail}, 无结果 {len(missing)}, "
               f"耗时 {elapsed:.0f}s")
    return {"source": source.host, "target": target.host,
            "success": dst_success, "fail": failed,
            "missing": len(missing), "pass": passed,
            "elapsed": round(elapsed, 1), "outcome": outcome}


def _warn_ignored_local_args(args, run_log):
    ignored = []
    if bool(getattr(args, "single", False)):
        ignored.append("-single")
    if str(getattr(args, "svm_mode", "mode2") or "mode2") != "mode2":
        ignored.append("-svm-mode")
    if int(getattr(args, "dst_open_num", 2) or 2) != 2:
        ignored.append("-dst-open-num")
    if int(getattr(args, "pg_type", 1) or 1) != 1:
        ignored.append("-pg-type")
    if ignored:
        run_log.info(f"提示: {'/'.join(ignored)} 仅单机模式生效，多机模式已忽略")


def run_os_mesh(args, run_log, verbose, card_pairs, ranks=None):
    try:
        targets = TargetContext(args).get_targets("cpu_os")
    except Exception as exc:
        run_log.fail(f"错误: 解析目标 OS 失败: {exc}")
        return
    unique_targets = []
    seen_hosts = set()
    for target in targets:
        host = str(getattr(target, "host", "") or "")
        if not host or host in seen_hosts:
            continue
        seen_hosts.add(host)
        unique_targets.append(target)
    targets = unique_targets
    if not targets:
        run_log.fail("错误: 多机打流至少需要 1 个远端目标 OS，当前解析到 0 个")
        return
    # -node / -xlsx 指定的是远端目标 OS（不含本机），本机始终作为源 OS 加入。
    run_log.info(f"OS mesh: 本机 {multi.local_ip} 作为源 OS 加入")
    targets.insert(0, ConnectionTarget(
        name=multi.local_ip, host=multi.local_ip,
        user=str(getattr(args, "user", "root") or "root"),
        meta={"kind": "cpu_os", "source": "local"}))

    _warn_ignored_local_args(args, run_log)
    device_num = int(getattr(args, "device_num", 8) or 0)
    ranks = list(range(device_num)) if ranks is None else list(ranks)
    groups = card_groups(ranks, card_pairs)
    expected_cards = sum(len(group) for group in groups)
    rounds = round_robin_pairs(len(targets))
    pair_tags = {}
    for round_pairs in rounds:
        for source_index, target_index in round_pairs:
            pair_tags[(source_index, target_index)] = f"P{len(pair_tags) + 1}"
    pair_count = sum(len(round_pairs) for round_pairs in rounds)
    total_cases = pair_count * expected_cards
    run_log.info(f"OS mesh: {len(targets)} 个 OS, {pair_count} 对, "
                 f"每对 {expected_cards} 个卡对, 共 {total_cases} 个用例")

    run_log.info("检查 OS 免密...")
    if not _ensure_os_nopass(targets, run_log):
        run_log.fail("OS 免密检查未通过，终止执行")
        return

    run_log.info("检查每个 OS 的 Server Index（必须互不相同）...")
    if not _check_server_indexes(targets, run_log):
        run_log.fail("Server Index 检查未通过，终止执行")
        return

    run_log.info("检查 OS 上的 svm_path / cann_path...")
    os_conn = SSHOSConnector()
    all_remote_ok = True
    for target in targets:
        if multi.is_local_host(target.host):
            continue
        try:
            client = os_conn.connect_client(target)
        except Exception as exc:
            run_log.fail(f"错误: 连接 {target.host} 失败: {exc}")
            all_remote_ok = False
            continue
        if not _check_remote_target(os_conn, client, target, args, run_log):
            all_remote_ok = False
    if not all_remote_ok:
        run_log.fail("远程文件检查未通过，终止执行")
        return

    run_log.info(SECTION_CASE_RUN)
    total_success = 0
    total_fail = 0
    total_missing = 0
    pair_results = []
    cleanup = CleanupRegistry(run_log)
    mesh_started = time.monotonic()
    try:
        for round_index, round_pairs in enumerate(rounds, 1):
            text = ", ".join(
                f"[{pair_tags[(s, d)]}] client {targets[d].host}"
                f"->server {targets[s].host}"
                for s, d in round_pairs)
            run_log.info(f"OS 组 {round_index}/{len(rounds)}: {text} "
                         f"({len(round_pairs)} 对并发)")
            results = [None] * len(round_pairs)

            def _worker(slot, src_index, dst_index):
                source, target = targets[src_index], targets[dst_index]
                results[slot] = _execute_os_pair(
                    args, run_log, verbose, source, target, groups,
                    expected_cards, _pair_dir(run_log, source, target), cleanup,
                    pair_tag=pair_tags[(src_index, dst_index)])

            threads = [threading.Thread(target=_worker, args=(slot, s, d), daemon=True)
                       for slot, (s, d) in enumerate(round_pairs)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            for result in results:
                if result is None:
                    continue
                pair_results.append(result)
                total_success += result["success"]
                total_fail += result["fail"]
                total_missing += result["missing"]
    except KeyboardInterrupt:
        run_log.fail("收到中断，正在清理远端 server/client 进程...")
        raise
    finally:
        cleanup.stop_all()

    failed_total = total_fail + total_missing
    passed = failed_total == 0 and total_success == total_cases
    mesh_elapsed = time.monotonic() - mesh_started
    run_log.info(SECTION_SUMMARY)
    for result in pair_results:
        line = result.get("outcome") or (
            f"{result['source']} -> {result['target']}: "
            f"test_success {result['success']}, 无结果 {result['missing']}")
        if result.get("pass"):
            run_log.ok(line)
        else:
            run_log.fail(line)
    outcome = (f"OS mesh 结果: test_success {total_success}/{total_cases}, "
               f"失败 {total_fail}, 无结果 {total_missing}, "
               f"总耗时 {mesh_elapsed:.0f}s")
    if passed:
        run_log.ok(outcome)
    else:
        run_log.fail(outcome)
    run_log.write_json("svm_summary.json", {
        "mode": "os_mesh",
        "os_count": len(targets),
        "device_num": device_num,
        "ranks": ranks,
        "os_pairs": pair_results,
        "total": {"expected": total_cases, "test_success": total_success,
                  "test_fail": total_fail, "missing": total_missing,
                  "failed": failed_total},
        "elapsed": round(mesh_elapsed, 1),
        "pass": passed,
    })
    if run_log.path is not None:
        os_hosts = [str(getattr(target, "host", "") or "") for target in targets]
        report_path = run_log.path / REPORT_FILENAME
        try:
            write_os_mesh_report(report_path, os_hosts, pair_results,
                                 expected_cards)
            run_log.info(f"OS mesh 结果矩阵: {report_path}")
        except Exception as exc:
            run_log.info(f"警告: 生成 OS mesh 结果矩阵失败: {exc}")
