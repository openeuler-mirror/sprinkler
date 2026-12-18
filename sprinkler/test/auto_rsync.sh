#!/bin/bash

# 智能双向同步rsync脚本
# 自动判断同步方向：如果源是远程地址，目标是本地地址，则反向同步
# 用法1: 本地同步到远程  ./auto_rsync.sh /local/path/ user@host:/remote/path/
# 用法2: 远程同步到本地  ./auto_rsync.sh user@host:/remote/path/ /local/path/

# 需要提前配置好SSH免密!!!!!!!!
# ssh-keygen -t rsa -b 4096
# ssh-copy-id username@remote_host
# 尝试免密登录ssh username@remote_host

ADDR1="$1"
ADDR2="$2"
MAX_RETRIES=100000000

# 检查参数
if [ $# -ne 2 ]; then
    echo "脚本会自动判断同步方向:"
    echo "本地同步到远程  ./auto_rsync.sh /local/path/ user@host:/remote/path/"
    echo "远程同步到本地  ./auto_rsync.sh user@host:/remote/path/ /local/path/"
    exit 1
fi

# 判断地址类型（远程还是本地）
is_remote() {
    [[ "$1" =~ @ ]] && [[ "$1" =~ : ]]
}

# 自动判断同步方向
if is_remote "$ADDR1" && ! is_remote "$ADDR2"; then
    # 地址1是远程，地址2是本地 -> 从远程同步到本地
    SOURCE="$ADDR1"
    DEST="$ADDR2"
    echo "模式: 从远程同步到本地"
elif ! is_remote "$ADDR1" && is_remote "$ADDR2"; then
    # 地址1是本地，地址2是远程 -> 从本地同步到远程
    SOURCE="$ADDR1"
    DEST="$ADDR2"
    echo "模式: 从本地同步到远程"
else
    # 默认从地址1同步到地址2
    SOURCE="$ADDR1"
    DEST="$ADDR2"
    echo "模式: 从地址1同步到地址2"
fi

echo "源: $SOURCE"
echo "目标: $DEST"

# 自动重试循环
for ((retry=1; retry<=$MAX_RETRIES; retry++)); do
    echo "尝试第 $retry/$MAX_RETRIES 次传输..."
    
    /usr/bin/rsync -avzP "$SOURCE" "$DEST"
    
    if [ $? -eq 0 ]; then
        echo "✓ 文件传输成功完成!"
        exit 0
    else
        echo "传输中断，3秒后自动重试..."
        sleep 3
    fi
done

echo "✗ 达到最大重试次数，传输失败"
exit 1
