# Sprinkler MCP 服务快速开始

本文档可用于指导 Agent 进行 MCP 服务的配置。

## 概述

把 sprinkler 的 MCP 服务接入 AI 客户端：DeepSeek Harness（DSH）、Claude Code、CodeAgent。

下文示例统一用 `/ABS/PATH/TO/sprinkler` 表示仓库根目录、`/ABS/PATH/TO/sprinkler/.venv/bin/python` 表示解释器，使用前替换成你自己的路径。

## 0. 安装

创建虚拟环境并安装依赖（需要 Python 3.10 及以上）：

```bash
cd /ABS/PATH/TO/sprinkler
python3 -m venv .venv
.venv/bin/python -m pip install -e .
```

`pip install -e .` 若报 `Cannot update time stamp of directory 'sprinkler.egg-info'`，删掉
`sprinkler.egg-info` 后重试。

## 1 DeepSeek Harness（DSH）

### 1.1 配置 DSH

查看 DSH profile 目录：

```bash
# Linux / macOS
printf '%s\n' "$DSH_PROFILE_DIR"
```

```powershell
# Windows（PowerShell）
$env:DSH_PROFILE_DIR
```

编辑其中的 `cordis.patch.yml`（Desktop 版通常是 `~/.dsh/profiles/desktop/cordis.patch.yml`，
Windows 为 `%USERPROFILE%\.dsh\profiles\desktop\cordis.patch.yml`），在 `mcp-manager` 的
`config.servers` 下添加 3 个服务器：

```yaml
- id: mcp-manager
  config:
    servers:
      sprinkler-basic:                        # 基础巡检，11 个工具
        transport: stdio
        command: /ABS/PATH/TO/sprinkler/.venv/bin/python
        args: ["-m", "sprinkler.mcp.server", "--group", "基础巡检"]
        cwd: /ABS/PATH/TO/sprinkler
        toolCallTimeoutMs: 900000
      sprinkler-network:                      # 连通与打流，5 个工具
        transport: stdio
        command: /ABS/PATH/TO/sprinkler/.venv/bin/python
        args: ["-m", "sprinkler.mcp.server", "--group", "连通与打流"]
        cwd: /ABS/PATH/TO/sprinkler
        toolCallTimeoutMs: 900000
      sprinkler-exec:                         # 执行与免密，4 个工具
        transport: stdio
        command: /ABS/PATH/TO/sprinkler/.venv/bin/python
        args: ["-m", "sprinkler.mcp.server", "--group", "执行与免密"]
        cwd: /ABS/PATH/TO/sprinkler
        toolCallTimeoutMs: 900000
```

说明：

- `serverName` 只能用英文字母、数字、`_`、`-`；中文分组名写在 `--group` 参数里。
- 按需保留要用的服务器即可；只想暴露全部 20 个工具时，配一个 `sprinkler`，`args` 去掉 `--group`。
- `servers` 是完整覆盖：如果 profile 里还配了别的 MCP server，要一起写进 `servers`；已有
  `id: mcp-manager` 条目时，把上面的服务器合并进它的 `config.servers`。
- `toolCallTimeoutMs` 设为 900000，给耗时长的算力/打流测试留足时间（DSH 默认 60000）。

### 1.2 验证

新开一个 DSH 会话，工具列表里出现 `mcp__sprinkler-basic__flops`、
`mcp__sprinkler-network__ping_check`、`mcp__sprinkler-exec__execute_npu` 即接入成功。
没有出现时，先重启 DSH 再试，并确认 `command`、`cwd` 是绝对路径、该解释器能导入
`sprinkler.mcp.server`。

## 2 Claude Code

配置写在用户级 `~/.claude.json` 的根级 `mcpServers`（`--scope user`），对所有项目生效。

### 2.1 添加 MCP 服务器

```bash
claude mcp add-json sprinkler-basic '{"type":"stdio","command":"/ABS/PATH/TO/sprinkler/.venv/bin/python","args":["-m","sprinkler.mcp.server","--group","基础巡检"],"env":{"PYTHONIOENCODING":"utf-8","PYTHONUTF8":"1"}}' --scope user

claude mcp add-json sprinkler-network '{"type":"stdio","command":"/ABS/PATH/TO/sprinkler/.venv/bin/python","args":["-m","sprinkler.mcp.server","--group","连通与打流"],"env":{"PYTHONIOENCODING":"utf-8","PYTHONUTF8":"1"}}' --scope user

claude mcp add-json sprinkler-exec '{"type":"stdio","command":"/ABS/PATH/TO/sprinkler/.venv/bin/python","args":["-m","sprinkler.mcp.server","--group","执行与免密"],"env":{"PYTHONIOENCODING":"utf-8","PYTHONUTF8":"1"}}' --scope user
```

也可直接编辑 `~/.claude.json` 根级 `mcpServers`：

```json
{
  "mcpServers": {
    "sprinkler-basic": {
      "type": "stdio",
      "command": "/ABS/PATH/TO/sprinkler/.venv/bin/python",
      "args": ["-m", "sprinkler.mcp.server", "--group", "基础巡检"],
      "env": { "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1" }
    },
    "sprinkler-network": {
      "type": "stdio",
      "command": "/ABS/PATH/TO/sprinkler/.venv/bin/python",
      "args": ["-m", "sprinkler.mcp.server", "--group", "连通与打流"],
      "env": { "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1" }
    },
    "sprinkler-exec": {
      "type": "stdio",
      "command": "/ABS/PATH/TO/sprinkler/.venv/bin/python",
      "args": ["-m", "sprinkler.mcp.server", "--group", "执行与免密"],
      "env": { "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1" }
    }
  }
}
```

说明：

- 服务器名用英文；中文分组名写在 `--group` 里。
- 配一个 `sprinkler`、`args` 去掉 `--group`，即暴露全部 20 个工具。
- `env` 里的 UTF-8 变量用于避免 Windows 下中文分组名/输出的编码问题。
- Windows 下 `command` 换成 `D:\Code\sprinkler\.venv\Scripts\python.exe`，`add-json` 里写
  `D:/Code/sprinkler/.venv/Scripts/python.exe`；JSON 里反斜杠只写两层，不能写成
  `D:\\\\Code\\\\sprinkler\\\\...`，否则启动失败。

### 2.2 验证

```bash
claude mcp list
```

三条都要是 `√ Connected`：

```text
sprinkler-basic: ... --group 基础巡检 - √ Connected
sprinkler-network: ... --group 连通与打流 - √ Connected
sprinkler-exec: ... --group 执行与免密 - √ Connected
```

重启 Claude Code，新会话 `/mcp` 里三个服务器为 connected，工具列表出现
`mcp__sprinkler-basic__*`（11 个）、`mcp__sprinkler-network__*`（5 个）、`mcp__sprinkler-exec__*`（4 个）即接入成功。

## 3 CodeAgent

配置写在用户级 `~/.cac.json` 的根级 `mcpServers`（`--scope user`），对所有项目生效。

### 3.1 写入配置

```bash
codeagent mcp add-json sprinkler-basic \
  '{"type":"stdio","command":"/ABS/PATH/TO/sprinkler/.venv/bin/python","args":["-m","sprinkler.mcp.server","--group","基础巡检"],"env":{"PYTHONIOENCODING":"utf-8","PYTHONUTF8":"1"}}' \
  --scope user

codeagent mcp add-json sprinkler-network \
  '{"type":"stdio","command":"/ABS/PATH/TO/sprinkler/.venv/bin/python","args":["-m","sprinkler.mcp.server","--group","连通与打流"],"env":{"PYTHONIOENCODING":"utf-8","PYTHONUTF8":"1"}}' \
  --scope user

codeagent mcp add-json sprinkler-exec \
  '{"type":"stdio","command":"/ABS/PATH/TO/sprinkler/.venv/bin/python","args":["-m","sprinkler.mcp.server","--group","执行与免密"],"env":{"PYTHONIOENCODING":"utf-8","PYTHONUTF8":"1"}}' \
  --scope user
```

Windows 下 `command` 换成 `D:\Code\sprinkler\.venv\Scripts\python.exe`。

### 3.2 验证连通

```bash
codeagent mcp list
```

三条都要是 `✓ Connected`：

```text
sprinkler-basic: ... --group 基础巡检 - ✓ Connected
sprinkler-network: ... --group 连通与打流 - ✓ Connected
sprinkler-exec: ... --group 执行与免密 - ✓ Connected
```

### 3.3 重启验收

重启 CodeAgent。新会话工具列表中出现以下工具即接入成功：

- `mcp__sprinkler-basic__*` —— 11 个
- `mcp__sprinkler-network__*` —— 5 个
- `mcp__sprinkler-exec__*` —— 4 个
