"""Execute commands on the local host with the same result shape as SSH."""

import subprocess
import time

from sprinkler.connect.base import BaseConnector
from sprinkler.connect.targets import ConnectionTarget


class LocalOSConnector(BaseConnector):
    def backend_name(self):
        return "local"

    def _run_commands(self, target: ConnectionTarget, commands: list[str], on_result=None):
        if not target.is_local:
            results = self.result_processor.failed_many(
                target, commands, "target", "local executor requires a local target", 0.0,
                self.backend_name())
            for result in results:
                if on_result is not None:
                    on_result(result)
            return results

        results = []
        for cmd in commands:
            result = self._run_local_command(target, cmd)
            results.append(result)
            if on_result is not None:
                on_result(result)
        return results

    def _run_local_command(self, target: ConnectionTarget, cmd: str):
        start = time.time()
        try:
            done = subprocess.run(
                ["bash", "-c", cmd],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.command_timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return self.result_processor.make(
                target, cmd, False, 255, "timeout", "",
                f"command timed out after {self.command_timeout}s",
                time.time() - start, self.backend_name())
        except Exception as exc:
            return self.result_processor.make(
                target, cmd, False, 255, "command", "", str(exc),
                time.time() - start, self.backend_name())

        return self.result_processor.make(
            target, cmd, done.returncode == 0, done.returncode,
            "" if done.returncode == 0 else "command",
            done.stdout or "", done.stderr or "",
            time.time() - start, self.backend_name())
