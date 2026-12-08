#!/bin/sh
set -e

# /app/data 是宿主机挂载卷，其属主由宿主机文件系统决定（通常为 root）。
# 容器进程以 appuser(UID 10001) 运行；若 data 目录属主不是 10001，
# SQLite 开启 WAL 时无法写入 -wal/-shm 文件，报
# "attempt to write a readonly database" 导致应用启动失败。
#
# 这里在仍以 root 启动时（见 Dockerfile：入口脚本运行于 root，再由 gosu 降权），
# 先把 /app/data 交给 appuser，随后以 appuser 身份启动 uvicorn。
# 这样无论宿主机 data 目录属主是谁，每次启动都能自愈，无需手动 chown。
if [ -d /app/data ]; then
    chown -R appuser:appuser /app/data 2>/dev/null || true
    chmod -R u+rwX /app/data 2>/dev/null || true
fi

# 若入口被传入参数（例如 docker-compose 的健康检查 `python -c "..."`），
# 则直接以该命令降权运行；否则默认启动 uvicorn。
if [ "$#" -gt 0 ]; then
    exec gosu appuser "$@"
else
    exec gosu appuser uvicorn main:app --host 0.0.0.0 --port 8000 --workers 1
fi
