#!/bin/bash
# magpie 容器入口：HOME 指向挂载的数据目录（凭据/缓存），
# 启动网关后用 socat 把容器 eth0 地址的 3425 转发到回环的 3425。
# 不能用 0.0.0.0 监听——会与 magpie 自己的 127.0.0.1:3425 冲突。
set -e

export HOME=/data

magpie serve &

IP=$(ip -4 addr show eth0 | sed -n 's/.*inet \([0-9.]*\).*/\1/p' | head -1)
if [ -z "$IP" ]; then
    echo "eth0 地址未就绪" >&2
    exit 1
fi
socat "tcp4-listen:3425,bind=$IP,fork,reuseaddr" tcp4:127.0.0.1:3425 &

# 任一进程退出则容器退出，交给 restart 策略拉起
wait -n
exit 1
