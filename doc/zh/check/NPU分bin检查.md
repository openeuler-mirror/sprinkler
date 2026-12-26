# NPU 分 bin 检查

> **<span style="font-size:20px;">sprinkler -npu-bin-check</span>**

查询本机或远程 CPU OS 节点上指定 NPU 的 Board ID，并检查同一节点内各卡是否一致。

## 参数

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -npu-bin-check | 必填 | — | 启动 NPU 分bin一致性检查。 |
| -rank &lt;range&gt; | 选填 | 0-7 | 每个节点检查的 NPU 编号或范围，如 0-7、1,3-5。 |
| -ip / -user / -pwd / -node / -sp / -ca / -xlsx | 选填 | — | 支持远程多目标执行，用法见 [远程目标选择指南](../general/远程目标选择指南.md)。 |

## 示例

```bash
# 查询本机
sprinkler -npu-bin-check

# 查询远程 CPU OS 节点
sprinkler -npu-bin-check -ip 10.0.0.2,10.0.0.3 -user root -pwd pwd1 -rank 0-7
```

## 执行结果样例

**本机通过**（-rank 0-1）

节点：localhost

| 检查维度 | 结果 | 当前值 | 预期值 | 说明 |
| --- | --- | --- | --- | --- |
| 分bin一致性检查 | 通过 | 0x29 (2/2卡) | 各卡一致 | 比较卡间一致性 |

**本机异常**（默认检查 8 张卡，设备 0 查询失败）

节点：10.0.0.1

| 检查维度 | 结果 | 当前值 | 预期值 | 说明 |
| --- | --- | --- | --- | --- |
| 分bin一致性检查 | 异常 | 0x31 (7/8卡) | 各卡一致 | 有效 Board ID 7/8<br>NPU 0: NA |

## 结果与判定

- 判定：节点内选中的卡都返回有效且相同的 Board ID（排除 Main Board ID）时通过；任一卡 NA / 缺失 / 查询失败 / 不一致判异常。
- 退出码：全部通过 0；存在异常 1；参数无效或无法准备远程目标 2。
- 日志：sprinkler_logs/NPU-bin-check/&lt;时间戳&gt;/run.log。
