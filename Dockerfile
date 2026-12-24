# GSC 工作台镜像：纯 HTTP 抓取 + 本地 Web 服务（SQLite / Excel 导出）
# 运行时数据（数据库、照片、日志、账号、凭据）统一由 docker-compose 挂载到 /app/data
FROM python:3.12-slim

# 定时任务按本地时间触发，镜像需带时区数据；输出不缓冲便于 docker logs 查看
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

# 先装依赖，利用构建缓存（requirements.txt 不变时不重复安装）
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# 应用代码（.env 不入镜像，由 compose 的 env_file 在运行时注入）
COPY gsc_core/ ./gsc_core/
COPY web/ ./web/
COPY crawler/ ./crawler/
COPY scripts/ ./scripts/
COPY assets/ ./assets/
COPY README.md .env.example ./

# 数据目录挂载点（compose 会用宿主机 ./data 覆盖）
RUN mkdir -p /app/data/images /app/data/logs

EXPOSE 8788

# 登录页为匿名可访问资源，返回 200 即说明 HTTP 服务已就绪
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8788/login', timeout=3).status == 200 else 1)"

CMD ["python", "-u", "web/app.py", "--host", "0.0.0.0", "--port", "8788"]
