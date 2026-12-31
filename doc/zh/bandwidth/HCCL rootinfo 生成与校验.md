# HCCL rootinfo 生成与校验

> **<span style="font-size:20px;">sprinkler -rootinfo-check</span>**
>
> **<span style="font-size:20px;">sprinkler -rootinfo-generate</span>**

在本机生成 HCCL 配置。只想检查差异时，请用 -rootinfo-check，它会保留新文件供核对，系统配置保持不变。

**-rootinfo-generate 会直接替换 /etc/hccl_rootinfo.json，即使指定 --output 也会替换。** 请确认有权在 /etc 下创建和替换文件。

本机需安装 Git。首次运行或首次查看命令详细帮助时，从 GitCode 获取 unofficial-ascend-tools 的 master 分支最新提交，缓存到 ~/.sprinkler/unofficial-ascend-tools。后续复用本地工具，每次重新生成配置，无需联网。

## 参数

主命令后的参数原样传给 mindcluster-tools rootinfo。可用 sprinkler -rootinfo-check --help 查看当前工具支持的选项。

不带参数校验时，新文件保存在本次日志目录。带参数校验和生成命令都在当前目录运行，相对路径以当前目录为准。**原工具会覆盖同名输出文件**，请避开已有配置和拓扑文件。

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -rootinfo-check / -rootinfo-generate | 必填 | — | 二选一，紧跟 sprinkler，只支持本机。 |
| --output | 选填 | new_hccl_rootinfo.json | 指定副本路径，父目录须存在，不能指向系统配置。 |
| --generation / --chip_type | 选填 | auto | 可选 auto、a5 或 a6，自动识别依赖 DCMI。 |
| --product_type | 选填 | — | A5 支持 pod、server、card、server24，A6 仅支持 server。 |
| --device_info_source | 选填 | auto | 设备信息来源可选 auto、dcmi 或 hccn。 |
| --hccn_tool_path | 选填 | hccn_tool | 指定 hccn_tool 可执行文件。 |
| -t / --topo_path | 选填 | — | A5 默认按主板选择驱动目录中的拓扑文件，A6 忽略此参数。 |
| -r / --rank_count | 选填 | 8 | 未发现设备节点或指定非零起始编号时使用的设备数量。 |
| --start_id | 选填 | 0 | 设备起始逻辑编号。 |
| --super_pod_id / --chassis_id / --server_index | 选填 | — | 分别指定超节点、机箱和服务器编号。 |
| --max_level | 选填 | 4 | 限制生成的网络层数。 |

## 示例

```bash
# 只读校验，副本写入本次日志目录
sprinkler -rootinfo-check
# 只读校验，副本写入当前目录的 ccc.json
sprinkler -rootinfo-check --output ./ccc.json

# 生成并替换系统配置
sprinkler -rootinfo-generate
sprinkler -rootinfo-generate --generation a5 -t ./topo.json
```

## 执行结果样例

校验时会打印副本的绝对路径。以下为两次校验的输出节选。

```text
2026-12-29 16:50:53 | INFO | rootinfo_check | 生成文件: /data/ccc.json
2026-12-29 16:50:53 | PASS | rootinfo_check | RootInfo 配置一致
2026-12-29 16:50:54 | INFO | rootinfo_check | 生成文件: /data/ccc.json
2026-12-29 16:50:54 | FAIL | rootinfo_check | RootInfo 配置存在差异
```

生成并部署成功时会显示两个文件的路径。

```text
2026-12-29 16:51:02 | INFO | rootinfo_generate | 已生成 /data/new_hccl_rootinfo.json
2026-12-29 16:51:02 | PASS | rootinfo_generate | 已更新 /etc/hccl_rootinfo.json
```

## 结果与判定

- 校验忽略 JSON 排版和对象字段顺序，数组顺序参与比较。一致返回 0，有差异返回 1，无法校验返回 2。
- 校验日志位于 sprinkler_logs/rootinfo_check/&lt;时间戳&gt;/run.log。无参数校验生成的 new_hccl_rootinfo.json 与 run.log 在同一目录。
- 系统文件缺失或无法解析时，校验返回 2，仍保留已生成的副本并显示路径。
- 生成并部署成功返回 0，生成或部署失败返回 1。A5 副本保留原工具写出的拓扑路径，部署和比较时会将相对路径转换为绝对路径。
- 生成日志默认位于 sprinkler_logs/rootinfo_generate/&lt;时间戳&gt;/run.log，记录生成路径、部署结果或失败原因。设置 SPRINKLER_STDOUT_LOG_ONLY=1 时，生成命令仅向终端输出，校验命令因缺少日志目录返回 2。

## 常见问题

### 离线机器如何准备工具？

在联网机器上执行以下命令，将生成的整个目录连同隐藏的 .git 一起复制到离线机器执行用户的 ~/.sprinkler/ 下。root 用户使用 /root/.sprinkler/。确保目录归执行用户所有，组和其他用户没有写权限。

```bash
git clone --depth 1 --branch master https://gitcode.com/Henry_jihaoen/unofficial-ascend-tools.git
```

### 如何更新工具？

Sprinkler 不会自动更新工具。需要更新时，用运行 Sprinkler 的用户在联网环境执行以下命令。

```bash
git -C ~/.sprinkler/unofficial-ascend-tools pull --ff-only
```
