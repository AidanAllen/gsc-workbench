# GSC 工作台镜像：纯 HTTP 抓取 + 本地 Web 服务（SQLite / Excel 导出）
#
# 运行数据由 docker-compose 分两处挂载：./data → /app/data（数据库、日志、账号、凭据），
# ./images → /app/images（质检 / 过磅照片，体积大、可放独立磁盘）。代码默认路径即 data/ 与
# images/（容器内 /app/data、/app/images），镜像内不写死任何 GSC_* 路径。
#
# 国内镜像源（默认已启用）：
#   - 基础镜像：DaoCloud 公共镜像源 docker.m.daocloud.io
#   - apt / pip：阿里云镜像源 mirrors.aliyun.com
#   如某个源不可用，可在构建时用 --build-arg 覆盖，无需改文件：
#     docker compose build --build-arg PYTHON_IMAGE=python:3.12-slim
#     docker compose build --build-arg APT_MIRROR=mirrors.tuna.tsinghua.edu.cn
#     docker compose build --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
#
# 代理说明（与 docker-compose.yaml 一致）：
#   本段代理是为「运行期请求 GSC 平台」准备的，与构建期拉取镜像 / 依赖无关。
#   GSC_USE_PROXY 留空 = 强制直连（默认推荐）。
#   需要代理时在 .env 填地址：代理与容器同宿主机用 http://host.docker.internal:7890
#   （依赖 compose 的 extra_hosts），代理在另一台电脑则直接填那台电脑 IP 如
#   http://192.168.1.100:7890。socks5:// 代理需 PySocks（requirements.txt 已含）。

# 基础镜像默认走国内镜像源；需要官方源时用 --build-arg PYTHON_IMAGE=python:3.12-slim 覆盖
ARG PYTHON_IMAGE=docker.m.daocloud.io/library/python:3.12-slim
FROM ${PYTHON_IMAGE}

# 构建期依赖源（中国境内网络访问更快、更稳定）
ARG APT_MIRROR=mirrors.aliyun.com
ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/

# 定时任务按本地时间触发，镜像需带时区数据；输出不缓冲便于 docker logs 查看
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

WORKDIR /app

# 把 Debian apt 源替换为国内镜像（兼容 deb822 的 debian.sources 与旧版 sources.list）
RUN if [ -f /etc/apt/sources.list.d/debian.sources ]; then \
        sed -i "s|deb.debian.org|${APT_MIRROR}|g; s|security.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources; \
    elif [ -f /etc/apt/sources.list ]; then \
        sed -i "s|deb.debian.org|${APT_MIRROR}|g; s|security.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list; \
    fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

# 先装依赖，利用构建缓存（requirements.txt 不变时不重复安装）；
# --no-cache-dir 不缓存下载包，减小最终层体积；-i 指定国内 pip 源
COPY requirements.txt ./
RUN pip install --no-cache-dir -i "${PIP_INDEX_URL}" -r requirements.txt

# 应用代码（.env 不入镜像，由 compose 的 env_file 在运行时注入）；
# 只拷贝运行必需目录，文档/测试/打包脚本不进镜像
COPY gsc_core/ ./gsc_core/
COPY web/ ./web/
COPY crawler/ ./crawler/
COPY assets/ ./assets/
COPY docker-entrypoint.py ./

# 数据目录挂载点：compose 用宿主机 ./data、./images 分别覆盖，这里只预建空目录兜底
RUN mkdir -p /app/data/logs /app/images

# 以非 root 用户运行应用，缩小攻击面：
# - 代码目录一并 chown + 放开读权限：docker COPY 会保留构建上下文里的源权限，
#   NAS 上检出的文件可能只给 root（如 600 / 700），不处理时 appuser 启动会报
#   "python: can't open file '/app/web/app.py': [Errno 13] Permission denied"；
# - /app/data、/app/images 是构建期兜底属主；运行期 compose 挂载的宿主机 ./data、
#   ./images 由 docker-entrypoint.py 在 root 启动时自动修正为 appuser 属主再降权；
# - 属主固定为 1000:1001，对应 fnOS NAS 上的 admin 用户（admin:x:1000:1001:...），
#   这样挂载卷里应用写出的库 / 日志 / 照片在 NAS 文件管理里仍归 admin 所有。
RUN (getent group 1001 >/dev/null || groupadd --gid 1001 appuser) \
    && useradd --create-home --uid 1000 --gid 1001 appuser \
    && chown -R 1000:1001 \
        /app/gsc_core /app/web /app/crawler /app/assets /app/docker-entrypoint.py \
        /app/data /app/images \
    && chmod -R a+rX /app/gsc_core /app/web /app/crawler /app/assets

# 容器本身以 root 启动只为让入口脚本能修正挂载卷属主（NAS 上 ./data、./images
# 常属于 root），入口脚本随即降权到 appuser（1000:1001）再启动应用；
# 应用进程本身始终以非 root 运行。若外部强制 user: 1000:1001 启动，入口脚本
# 检测到非 root 会跳过 chown 直接运行（此时挂载卷需自行 chown 为 1000:1001）。
USER root

EXPOSE 8788

# 登录页为匿名可访问资源，返回 200 即说明 HTTP 服务已就绪
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8788/login', timeout=3).status == 200 else 1)"

# 入口脚本：root 启动时先把挂载卷属主修正为 appuser 再降权，然后 exec 下面的 CMD
ENTRYPOINT ["python", "/app/docker-entrypoint.py"]
CMD ["python", "-u", "web/app.py", "--host", "0.0.0.0", "--port", "8788"]
