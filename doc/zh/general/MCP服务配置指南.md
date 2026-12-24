# Sprinkler MCP 服务快速开始

按下面 3 步把 sprinkler 的 MCP 服务接入 DeepSeek Harness（DSH）。

## 1. 安装

在仓库根目录创建虚拟环境并安装依赖（需要 Python 3.10 及以上）：

```bash
cd /ABS/PATH/TO/sprinkler
python3 -m venv .venv
.venv/bin/python -m pip install -e .
```

## 2. 配置 DSH

查看 DSH profile 目录：

```bash
printf '%s\n' "$DSH_PROFILE_DIR"
```

编辑其中的 `cordis.patch.yml`（Desktop 版通常是
`~/.dsh/profiles/desktop/cordis.patch.yml`），在 `mcp-manager` 的 `config.servers` 下添加
3 个服务器，把 `/ABS/PATH/TO/sprinkler` 换成仓库的绝对路径：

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

## 3. 验证

新开一个 DSH 会话，工具列表里出现 `mcp__sprinkler-basic__flops`、
`mcp__sprinkler-network__ping_check`、`mcp__sprinkler-exec__execute_npu` 即接入成功。
没有出现时，先重启 DSH 再试，并确认 `command`、`cwd` 是绝对路径、该解释器能导入
`sprinkler.mcp.server`。
