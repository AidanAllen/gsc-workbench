"""容器入口：以 root 启动时自动修正挂载卷属主，再降权为 appuser 运行。

背景：在 fnOS / 群晖等 NAS 上用 root 执行 docker-compose 时，宿主机 ./data、./images
常被建成 root 属主（uid 0），而应用以非 root 的 appuser（1000:1001，对应 fnOS 的
admin 用户）运行，直接写库 / 存照片会报 Permission denied。这里在每次容器启动、
且当前为 root 时：

1. 把 /app/data、/app/images 下属主不是 appuser 的条目改成 appuser（只改属主，
   不动内容；已是 appuser 的条目直接跳过，重复启动无副作用）；
2. 降权到 appuser（1000:1001）后 exec 原命令（CMD）。

以非 root 启动（如 compose 里显式写了 user:）则不做任何处理，直接 exec 原命令。
"""

import os
import pwd
import sys

APP_USER = "appuser"
WRITABLE_DIRS = ("/app/data", "/app/images")


def _chown_tree(path, uid, gid):
    """递归把 path 下属主不一致的条目改为 uid:gid；失败不阻断启动。"""
    try:
        st = os.lstat(path)
        if st.st_uid != uid or st.st_gid != gid:
            os.lchown(path, uid, gid)
    except OSError:
        return
    for root, dirs, files in os.walk(path):
        for name in dirs + files:
            p = os.path.join(root, name)
            try:
                st = os.lstat(p)
                if st.st_uid != uid or st.st_gid != gid:
                    os.lchown(p, uid, gid)
            except OSError:
                pass


def _drop_privileges(pw):
    os.environ["HOME"] = pw.pw_dir
    os.environ["USER"] = APP_USER
    os.environ["LOGNAME"] = APP_USER
    try:
        os.initgroups(APP_USER, pw.pw_gid)
    except OSError:
        os.setgroups([])
    os.setgid(pw.pw_gid)
    os.setuid(pw.pw_uid)


def main():
    if os.geteuid() == 0:
        try:
            pw = pwd.getpwnam(APP_USER)
        except KeyError:
            pw = None
        if pw is not None:
            for d in WRITABLE_DIRS:
                if os.path.isdir(d):
                    _chown_tree(d, pw.pw_uid, pw.pw_gid)
            _drop_privileges(pw)

    argv = sys.argv[1:]
    if not argv:
        argv = ["python", "-u", "web/app.py", "--host", "0.0.0.0", "--port", "8788"]
    os.execvp(argv[0], argv)


if __name__ == "__main__":
    main()
