#!/usr/bin/env bash
# 启动 GSC 统一工作台（木片预约 + 定时任务 + 接口测试）
# 用法: ./scripts/start.sh [端口]   默认 8788；日志追加到 data/logs/web.log
set -euo pipefail
cd "$(dirname "$0")/.."        # 脚本在 scripts/ 下，切到项目根目录
mkdir -p data/logs
PORT="${1:-8788}"

# 端口已被占用则直接提示，避免重复启动报错
if command -v netstat >/dev/null 2>&1 && netstat -ano 2>/dev/null | grep -q "127.0.0.1:${PORT} .*LISTENING"; then
  echo "端口 ${PORT} 已在监听，服务应该已经跑着了：http://127.0.0.1:${PORT}/"
  exit 0
fi

echo "启动统一工作台：http://127.0.0.1:${PORT}/ （日志 data/logs/web.log）"
exec python -u web/app.py --port "${PORT}" 2>&1 | tee -a data/logs/web.log
