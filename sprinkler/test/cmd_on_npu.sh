#!/bin/bash

# 设备账户名称
USER_NAME="root"

# 从同目录npu_list.txt文件中读取---
# 从文件读取NPU设备IP列表
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
NPU_LIST_FILE="${SCRIPT_DIR}/npu_list.txt"
if [ ! -f "$NPU_LIST_FILE" ]; then
    echo "错误: 服务器列表文件 $NPU_LIST_FILE 不存在"
    exit 1
fi

# 命令文件路径
COMMAND_FILE="${SCRIPT_DIR}/npu_commands.txt"

# 读取NPU设备IP列表到数组
DEVICES=()
while IFS= read -r line; do
    # 跳过空行和注释行
    if [[ -n "$line" && ! "$line" =~ ^[[:space:]]*# ]]; then
        DEVICES+=("$line")
    fi
done < "$NPU_LIST_FILE"
# ---END---

# 显示用法信息
show_usage() {
    echo "用法: $0 [选项]"
    echo "选项:"
    echo "  -d, --device 0,1,2,3       # 指定要操作的NPU索引（0-7，逗号分隔）"
    echo "  -r, --range 0-3            # 指定NPU索引范围（如0-3）"
    echo "  -a, --all                  # 操作所有NPU设备（默认）"
    echo "  -l, --list                 # 显示设备列表和对应索引"
    echo "  -c, --command-file <文件>  # 指定命令文件路径（默认: npu_commands.txt）"
    echo "  -h, --help                 # 显示此帮助信息"
    echo ""
    echo "示例:"
    echo "  $0                         # 操作所有NPU设备，使用默认命令文件"
    echo "  $0 -d 0,2,5                # 操作NPU0, NPU2, NPU5"
    echo "  $0 --device 1,3,7          # 操作NPU1, NPU3, NPU7"
    echo "  $0 -r 2-5                  # 操作NPU2到NPU5"
    echo "  $0 -r 0-3,5,7              # 混合使用范围和单个索引"
    echo "  $0 -c my_commands.txt      # 使用自定义命令文件"
}

# 显示设备列表
show_device_list() {
    echo "设备列表:"
    for i in "${!DEVICES[@]}"; do
        echo "  NPU$i: ${DEVICES[$i]}"
    done
}

# 解析索引字符串（支持逗号分隔和范围）
parse_indices() {
    local input=$1
    local result=()
    
    # 处理逗号分隔的部分
    IFS=',' read -ra parts <<< "$input"
    
    for part in "${parts[@]}"; do
        # 检查是否是范围格式（如0-3）
        if [[ "$part" =~ ^([0-7])-([0-7])$ ]]; then
            local start=${BASH_REMATCH[1]}
            local end=${BASH_REMATCH[2]}
            
            if (( start <= end )); then
                for ((i=start; i<=end; i++)); do
                    result+=($i)
                done
            else
                echo "错误: 无效的范围 $part（起始索引不能大于结束索引）"
                exit 1
            fi
        # 检查是否是单个数字
        elif [[ "$part" =~ ^[0-7]$ ]]; then
            result+=($part)
        else
            echo "错误: 无效的索引 '$part'，必须是0-7的数字或范围（如0-3）"
            exit 1
        fi
    done
    
    # 去重并排序
    printf "%s\n" "${result[@]}" | sort -nu
}

# 解析命令行参数
SELECTED_INDICES=()
while [[ $# -gt 0 ]]; do
    case $1 in
        -d|--device)
            if [[ -n "$2" ]]; then
                SELECTED_INDICES=($(parse_indices "$2"))
                shift 2
            else
                echo "错误: --device 参数需要指定索引列表"
                exit 1
            fi
            ;;
        -r|--range)
            if [[ -n "$2" ]]; then
                SELECTED_INDICES=($(parse_indices "$2"))
                shift 2
            else
                echo "错误: --range 参数需要指定范围"
                exit 1
            fi
            ;;
        -a|--all)
            # 生成所有索引（0到7）
            SELECTED_INDICES=($(seq 0 7))
            shift
            ;;
        -l|--list)
            show_device_list
            exit 0
            ;;
        -c|--command-file)
            if [[ -n "$2" ]]; then
                COMMAND_FILE="$2"
                shift 2
            else
                echo "错误: --command-file 参数需要指定文件路径"
                exit 1
            fi
            ;;
        -h|--help)
            show_usage
            exit 0
            ;;
        *)
            echo "未知参数: $1"
            show_usage
            exit 1
            ;;
    esac
done

# 检查命令文件是否存在
if [ ! -f "$COMMAND_FILE" ]; then
    echo "错误: 命令文件 $COMMAND_FILE 不存在"
    exit 1
fi

# 读取命令文件
COMMANDS=()
echo "从文件 $COMMAND_FILE 读取的命令:"
echo "----------------------------------------"
while IFS= read -r line; do
    # 跳过空行和注释行
    if [[ -n "$line" && ! "$line" =~ ^[[:space:]]*# ]]; then
        COMMANDS+=("$line")
        echo "  $line"
    fi
done < "$COMMAND_FILE"
echo "----------------------------------------"
echo

# 如果没有指定索引，使用所有设备
if [[ ${#SELECTED_INDICES[@]} -eq 0 ]]; then
    SELECTED_INDICES=($(seq 0 7))
    echo "操作所有NPU设备:"
else
    echo "操作指定的NPU设备:"
fi

# 显示将要操作的设备列表
for index in "${SELECTED_INDICES[@]}"; do
    if [[ $index -ge 0 && $index -lt ${#DEVICES[@]} ]]; then
        echo "  NPU$index: ${DEVICES[$index]}"
    else
        echo "错误: 索引 $index 超出范围（有效范围: 0-$((${#DEVICES[@]}-1))）"
        exit 1
    fi
done
echo

# 确认操作
read -p "是否继续执行命令? (y/n): " confirm
if [[ ! "$confirm" =~ ^[Yy]$ ]]; then
    echo "操作已取消"
    exit 0
fi

# 循环下发命令到选定的NPU设备
for index in "${SELECTED_INDICES[@]}"; do
    DEVICE="${DEVICES[$index]}"
    NPU_NUM=$index

    echo "正在下发命令到 NPU$NPU_NUM ($DEVICE)..."
    echo "========================================"
    
    # 执行命令文件中的每条命令
    for cmd in "${COMMANDS[@]}"; do
        echo "执行命令: $cmd"
        # 通过ssh远程在NPU上执行命令并捕获输出
        output=$(ssh $USER_NAME@$DEVICE "$cmd" 2>&1)
        echo "输出: $output"
        echo "----------------------------------------"
    done
    
    echo "✓ NPU$NPU_NUM ($DEVICE) 所有命令执行完成！"
    echo "========================================"
    echo
done

echo "所有指定NPU命令下发成功！！！"