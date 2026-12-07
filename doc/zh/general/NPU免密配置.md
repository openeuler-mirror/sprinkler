# NPU免密配置

> **<span style="font-size:20px;">sprinkler -no-pass**

## 功能：

配置Host->Device的ssh免密，配置完成可以通过`ssh root@npu<N> #N为卡号` 登录到 npu的os

## 参数：

* **-showp：​**展示\~/.sprinkler/config.conf中的密码，会将密文转为明文
* **-hwpw：​** 传输HwHiAIUser用户登录NPU OS的密码
* **-rtpw：​**   传输root用户登录NPU OS的密码
* **-jobs**​：    制定并行卡数，默认8

## 更新说明：

**​2026/12/07：​**为简化用户使用，默认携带Hw和root用户密码(密文)，添加显示和配置args，config放到\~/.sprinkler/config.conf，增加并行执行 8卡3s执行。

**​2026/6/30：​**为简化用户使用，/lib/route.conf已经不使用，将2.0版本gen_route功能基础到免密配置中，因此用户可以看到Host-Device Eid对的获取过程及打屏显示。

## 示例：

**config文件:**

cat \~/.sprinkler/config.conf

```python
# 密码以密文保存，可通过 sprinkler -no-pass -showpw 查看明文
# 可直接改为明文密码，或通过 -hwpw/-rtpw 传参修改
HwPassword=ENC:zE0yAVCt3aMqzb4=
RootPassword=ENC:zE0yAVCt3qE42w==
```

### 示例1--默认密码

```shell
sprinkler -no-pass
```

![](../figures/nopass_1.png)

### 示例2--查看密码

```shell
sprinkler -showpw
```

![](../figures/nopass_2.png))

### 示例3--明文输入密码

```shell
sprinkler -no-pass -hwpw 'Huawei2012#' -rtpw 'Huawei12#___HTML_PROTECT_b6ag2r6cun96dggk#39;
```

![](../figures/nopass_3.png))

### 示例4--增加no_pass装饰器

```python
from sprinkler.auto.base.no_pass_hook import no_pass

@no_pass
def collect_logs(args):
    ...
```
首次调用时检测 \~/.sprinkler/config.conf 是否存在、`ssh root@npu<N>`是否可免密登录；
任一不满足则自动执行一次 no_pass_check（等价于sprinkler -no-pass），同一进程内配置成功后不再重复执行。被装饰函数带 args参数时直接复用，否则回退到 sprinkler.arguments.get_args()，以便继承 -hwpw/-rtpw/-jobs

