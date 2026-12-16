"""SVM 测试输出的卡对解析、流式输出与失败日志。"""

import re

from sprinkler.auto.bandwidth.svm.commands import PAIR_LOG_END, PAIR_LOG_MARKER

ERROR_PREVIEW_LIMIT = 20

SECTION_PRE_CHECK = "===== 前置检查 ====="
SECTION_CASE_RUN = "===== 用例执行 ====="
SECTION_SUMMARY = "===== 结果汇总 ====="

_ST_ARG_RE = re.compile(r"st arg\..*?fun_arg=(\d+),\s*(\d+)", re.IGNORECASE)
_PID_RE = re.compile(r"\[PID:\s*(\d+)\]")
_SECOND_BRACKET_PID_RE = re.compile(r"\]\[(\d+)\]")


def _line_pid(text):
    match = _PID_RE.search(text)
    if match:
        return match.group(1)
    match = _SECOND_BRACKET_PID_RE.search(text)
    return match.group(1) if match else ""


def _pair_text(pair):
    return f"NPU{pair[0]}->NPU{pair[1]}" if pair else "卡对未知"


def _record_pair(text, pid_pairs):
    match = _ST_ARG_RE.search(text)
    if not match:
        return
    pid = _line_pid(text)
    if pid:
        pid_pairs[pid] = (int(match.group(1)), int(match.group(2)))


def _stream_output(process, run_log, raw_fp, verbose=False, expected=0,
                   on_line=None, completed_pairs=None):
    """Persist raw output and print one line per case with the source/destination pair.

    The SVM test binary prints ~15 lines per case; keep those in the raw log and
    surface only the final test_success/test_fail lines, enriched with the pair
    parsed from the matching "St arg" line (PID-scoped).
    """
    pass_count = 0
    success_count = 0
    fail_count = 0
    completed = 0
    pid_pairs = {}
    for line in process.stdout:
        if raw_fp is not None:
            raw_fp.write(line)
            raw_fp.flush()
        text = line.rstrip()
        if not text:
            continue
        if on_line is not None:
            on_line(text)
        _record_pair(text, pid_pairs)
        lower = text.lower()
        pass_count += lower.count("st pass")
        success = lower.count("test_success")
        fail = lower.count("test_fail")
        success_count += success
        fail_count += fail
        pair = pid_pairs.get(_line_pid(text))
        if completed_pairs is not None and pair and (success or fail):
            completed_pairs.add(pair)
        if expected and (success or fail):
            for _ in range(success):
                completed += 1
                run_log.ok(f"用例 {completed}/{expected}: {_pair_text(pair)} [test_success]")
            for _ in range(fail):
                completed += 1
                run_log.fail(f"用例 {completed}/{expected}: {_pair_text(pair)} [test_fail]")
        if verbose:
            run_log.info(text)
    process.wait()
    return pass_count, success_count, fail_count


def case_outcome(text):
    lower = str(text or "").lower()
    if "test_success" in lower:
        return "test_success"
    if "test_fail" in lower:
        return "test_fail"
    return None


class PairLogParser:
    """Incrementally parse "@@@SVM_LOG <name>" blocks from destination output.

    The client script emits one marked block per card pair as soon as that
    group's clients finish, so results can be reported while later groups are
    still running.
    """

    def __init__(self, on_block=None, on_line=None):
        self._on_block = on_block
        self._on_line = on_line
        self._partial = ""
        self._name = None
        self._lines = []
        self.blocks = {}

    def feed(self, text):
        self._partial += str(text or "")
        if "\n" not in self._partial:
            return
        lines = self._partial.split("\n")
        self._partial = lines.pop()
        for line in lines:
            self._line(line)

    def close(self):
        if self._partial:
            self._line(self._partial)
            self._partial = ""
        self._flush()

    def _line(self, line):
        if self._on_line is not None:
            self._on_line(line)
        if line.startswith(PAIR_LOG_MARKER):
            self._flush()
            self._name = line[len(PAIR_LOG_MARKER):].strip()
            self._lines = []
        elif line.startswith(PAIR_LOG_END):
            self._flush()
        elif self._name is not None:
            self._lines.append(line + "\n")

    def _flush(self):
        if self._name is None:
            return
        content = "".join(self._lines)
        self.blocks[self._name] = content
        if self._on_block is not None:
            self._on_block(self._name, content)
        self._name = None
        self._lines = []
