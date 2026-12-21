# 读取顶层 x-名称: | 文本块。保留变量和 !reset、!override 标签，由 Compose 本身合并。
compose_overlay() {
    awk -v key="x-$2:" '
        $1 == key && $2 == "|" { found = 1; next }
        found && /^[^ ]/ { exit }
        found { sub(/^  /, ""); print }
        END { if (!found) { print "缺少 Compose 配置 " key > "/dev/stderr"; exit 1 } }
    ' "$1"
}
