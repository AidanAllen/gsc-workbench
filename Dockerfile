# GSC 工作台镜像：纯 HTTP 抓取 + 本地 Web 服务（SQLite / Excel 导出）
#
# 运行时数据（数据库、照片、日志、账号、凭据）统一由 docker-compose 挂载到 /app/data；
# 代码默认路径即 data/（容器内 /app/data），镜像内不写死任何 GSC_* 路径。
#
# 代理说明（与 docker-compose.yaml 一致）：
#   GSC_USE_PROXY 留空 = 强制直连（默认推荐）。
#   需要代理时在 .env 填地址：代理与容器同宿主机用 http://host.docker.internal:7890
#   （依赖 compose 的 extra_hosts），代理在另一台电脑则直接填那台电脑 IP 如
#   http://192.168.1.100:7890。socks5:// 代理需 PySocks（requirements.txt 已含）。

FROM python:3.12-slim

# 定时任务按本地时间触发，镜像需带时区数据；输出不缓冲便于 docker logs 查看
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

# 先装依赖，利用构建缓存（requirements.txt 不变时不重复安装）；
# --no-cache-dir 不缓存下载包，减小最终层体积
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# 应用代码（.env 不入镜像，由 compose 的 env_file 在运行时注入）；
# 只拷贝运行必需目录，文档/测试/打包脚本不进镜像
COPY gsc_core/ ./gsc_core/
COPY web/ ./web/
COPY crawler/ ./crawler/
COPY assets/ ./assets/

# 数据目录挂载点：compose 用宿主机 ./data 覆盖，这里只预建空目录兜底
RUN mkdir -p /app/data/images /app/data/logs

# 以非 root 用户运行，缩小攻击面；挂载卷 ./data 属主需与之一致（root 时 uid 0）
RUN useradd --create-home --uid 1000 appuser \
    && chown -R appuser:appuser /app/data
USER appuser

EXPOSE 8788

# 登录页为匿名可访问资源，返回 200 即说明 HTTP 服务已就绪
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8788/login', timeout=3).status == 200 else 1)"

CMD ["python", "-u", "web/app.py", "--host", "0.0.0.0", "--port", "8788"]
