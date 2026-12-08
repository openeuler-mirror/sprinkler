# NPU 分 bin 检查

> **<span style="font-size:20px;">sprinkler -npu-bin-check</span>**
>
> **<span style="font-size:20px;">sprinkler -npu-bin-check -node 'IP1,IP2;root,root;pwd1,pwd2'</span>**（查询远程 CPU OS 节点）

查询本机或远程 CPU OS 节点上指定 NPU 的 Board ID，并检查同一节点内各卡是否一致。

## 示例

### 1. 查询本机

```bash
sprinkler -npu-bin-check
sprinkler -npu-bin-check -rank 1,3-5
```

### 2. 查询多个远程 CPU OS 节点

```bash
sprinkler -npu-bin-check -node 'ip1,ip2;user1,user2;pwd1,pwd2' -rank 0-7
```

### 3. 按集群配置选择节点

```bash
sprinkler -npu-bin-check -xlsx /path/to/superpod_0.xlsx
sprinkler -npu-bin-check -sp 0 -ca 1
sprinkler -npu-bin-check -node "{s0:[c0:0-7,c1:0-6]}"
```

省略目标参数时查询本机。省略 `-rank` 时，每个节点默认检查 `0-7` 号卡。指定 `-rank 1,3-5` 时，每个节点只检查 1、3、4、5 号卡。远程查询最多并发检查 16 个节点，每个节点在同一 SSH 连接内依次执行逐卡查询。

## 执行结果样例

**本机通过**（`-rank 0-1`）

节点：localhost

| 检查维度 | 结果 | 当前值 | 预期值 | 说明 |
| --- | --- | --- | --- | --- |
| 分bin一致性检查 | 通过 | 0x29 (2/2卡) | 各卡一致 | 比较卡间一致性 |

**本机异常**（默认检查 8 张卡，设备 0 查询失败）

节点：10.0.0.1

| 检查维度 | 结果 | 当前值 | 预期值 | 说明 |
| --- | --- | --- | --- | --- |
| 分bin一致性检查 | 异常 | 0x31 (7/8卡) | 各卡一致 | 有效 Board ID 7/8<br>npu 0: NA |

## 采集与判定

在每台目标宿主机的 CPU OS 上执行以下命令，其中 `<rank>` 是 NPU 设备编号。远程模式通过 SSH 连接宿主机，无需逐张登录 NPU。

```bash
npu-smi info -t board -i <rank>
```

- 从命令输出读取 `Board ID`，排除 `Main Board ID`。
- 每个节点独立判定。选中的所有卡都返回有效且相同的 Board ID 时通过。任一卡返回 `NA`、缺少字段、查询失败，或读到多个不同的 Board ID 时，该节点判为异常。
- 采集失败或读数缺失时，说明列显示 `npu x: NA`。说明列也会列出偏离最常见 Board ID 的 NPU。若最高出现次数并列，则列出涉及 NPU 的读数。终端启用彩色输出时，这些 NPU 明细会标红。
- 所有节点通过时退出码为 `0`，存在异常节点时为 `1`。参数无效或无法准备远程目标时为 `2`。
