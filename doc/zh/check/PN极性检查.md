# PN 极性检查

> **<span style="font-size:20px;">sprinkler -pn-check</span>**

在本机或远程 CPU OS 节点上对每张 NPU 执行 serdestool.bin pn，按“NPU × 端口 × tx/rx”汇总 PN 极性矩阵，便于人工对比。

本命令只做采集与展示，不判断 PN 极性应该是什么值，也不做跨 NPU 的自动比较；矩阵中同一列各卡是否一致，由现场看表判断。

## 参数

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -pn-check | 必填 | — | 触发 PN 极性查询。 |
| -udie | 选填 | 0 | NPU udie 编号，取值 0/1。 |
| -port-mode | 选填 | x2 | 端口位宽：x2（20 端口）或 x4（10 端口）。 |
| -ports | 选填 | all | 端口列表，支持 all 或 0-3,5；x2 范围 0-19，x4 范围 0-9。 |
| -rank | 选填 | 0-7 | 目标节点上的 NPU 编号，支持 0-7、0,2,4。 |
| -parallel | 选填 | 8 | NPU 间并发数。 |
| -ip / -user / -pwd / -node / -sp / -ca / -xlsx | 选填 | — | 支持远程多目标执行，用法见 [远程目标选择指南](../general/远程目标选择指南.md)。 |

### 运行前提与工具管理

- 在节点的 CPU OS 上以 root 执行：需要通过 /proc/asdrv_ub 解析本机 NPU 的 SSH EID；
- CPU OS 到 NPU OS 已配置 root 免密（未配置时先执行 sprinkler -no-pass；远程目标可在对应节点上执行，或使用 -no-pass -ip 10.0.0.2）：

  ```bash
  sprinkler -no-pass
  ```

- **本机模式**：NPU OS 上需要 /home/serdestool.bin。缺失时自动从 CPU OS 上传：
  - 优先读取配置文件中的 SERDES_TOOL_PATH；
  - 未配置或文件不存在时交互式提示输入 CPU OS 上的路径，并保存回配置；
- **远程模式**：目标 NPU OS 上需已存在 /home/serdestool.bin（当前不会自动上传），且目标 CPU OS 到 NPU OS 已配置 root 免密。
- 可通过 -ip / 结构化 -node / -sp / -ca / -xlsx 指定远程 CPU OS 节点。

## 示例

```bash
# 默认 x2 模式，检查 0-7 号卡
sprinkler -pn-check

# x4 模式，只查 P0~P3 和 P5
sprinkler -pn-check -port-mode x4 -ports 0-3,5
```

## 执行结果样例

**端口矩阵**（-ports 0-3、2 张 NPU，udie=0、mode=x2）

```text
PN polarity matrix (udie=0, mode=x2, lanes/port=2, directions=tx,rx)
+------+-------+-------+-------+-------+
| NPU  |   P0  |   P1  |   P2  |   P3  |
|      | tx rx | tx rx | tx rx | tx rx |
+------+-------+-------+-------+-------+
| NPU0 | 11 01 | 11 01 | 01 11 | 01 11 |
| NPU1 | 11 01 | 11 01 | 01 11 | 01 11 |
+------+-------+-------+-------+-------+
```

- 行：参与检查的 NPU；
- 列：端口 P0~PN，每个端口下分 tx、rx 两列；
- 单元格：该端口对应 lane 的 ctl_en，按 lane 顺序拼接：
  - x2 为 2 bit，例如 11、01；
  - x4 为 4 bit，例如 0101；
- --：该端口该方向的查询或解析失败（矩阵外会打印具体原因）。

**日志摘要**

```text
port_map P0=m0d0 P1=m0d2 P2=m1d0 P3=m1d2
PASS | serdes_pn | NPU0 ok=8 total=8
pn_summary npu_total=2 port_total=4 command_total=16 pass=16 fail=0
```

## 结果与判定

- 判定：单卡全部端口成功为 PASS、部分成功为 WARN、全部失败为 FAIL；退出码 0 表示全部成功，1 表示存在失败。PN 极性无绝对正确值，只展示不判定。
- 结果文件：sprinkler_logs/serdes_pn/&lt;时间戳&gt;/（results.json、results.csv、run.log）。
