"""重置管理员密码（本地救急脚本，绕过 Web 登录）。

使用场景：
- 普通用户忘记密码：管理员在网页「用户管理」面板重置即可，不需要本脚本。
- 管理员忘记密码：管理员已是最高权限、无人可代为重置，需在本机运行本脚本
  直接改写 data/logs/auth.json 重置 admin 密码。

用法：
    python scripts/reset_admin_password.py                    # 交互式输入新密码（推荐，密码不回显）
    python scripts/reset_admin_password.py --password 新密码   # 命令行直接指定（密码可能留在历史记录）
    python scripts/reset_admin_password.py --username zhangsan # 重置指定账号（默认 admin）

安全说明：
- 本脚本只能在本机运行，等价于拥有本机文件访问权；能运行它即拥有最高权限。
- 密码哈希算法与 Web 服务完全一致（web/auth_service.py），重置后立即可用新密码登录。
- 重置后该账号的所有会话立即失效，必须用新密码重新登录。
- 采纳旧格式账号（纯哈希字符串）会自动升级为规范格式，不影响角色与昵称。
"""

import argparse
import getpass
import os
import sys
import time

# 允许从任意目录运行：把项目根目录加入模块搜索路径
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from web import auth_service  # noqa: E402


def _read_new_password(arg_password, username):
    """取新密码：优先命令行参数，否则交互式输入两次（不回显）。"""
    if arg_password:
        return arg_password
    print("重置账号：%s" % username)
    pwd = getpass.getpass("请输入新密码（至少 6 位）：")
    pwd2 = getpass.getpass("请再输入一次新密码：")
    if pwd != pwd2:
        print("错误：两次输入的密码不一致。", file=sys.stderr)
        return None
    return pwd


def main():
    ap = argparse.ArgumentParser(description="重置工作台管理员密码（本地救急脚本）")
    ap.add_argument("--username", default="admin", help="要重置的账号，默认 admin")
    ap.add_argument("--password", default="", help="新密码；不传则交互式输入（推荐）")
    ap.add_argument("--auth-file", default=auth_service.AUTH_FILE,
                    help="认证文件路径（默认 data/logs/auth.json，一般不用改）")
    ap.add_argument("--no-revoke", action="store_true",
                    help="重置后不清理该账号会话（默认清理，强制重新登录）")
    args = ap.parse_args()

    username = (args.username or "").strip()
    if not username:
        print("错误：账号不能为空。", file=sys.stderr)
        return 1

    # 自定义认证文件路径（测试 / 特殊部署用）；会话文件取同目录
    if os.path.abspath(args.auth_file) != os.path.abspath(auth_service.AUTH_FILE):
        auth_service.AUTH_FILE = args.auth_file
        auth_service.SESSIONS_FILE = os.path.join(
            os.path.dirname(os.path.abspath(args.auth_file)), "sessions.json")

    new_pwd = _read_new_password(args.password, username)
    if new_pwd is None:
        return 1
    if len(new_pwd) < 6:
        print("错误：新密码至少 6 位。", file=sys.stderr)
        return 1

    accounts = auth_service._load_accounts()
    if username not in accounts:
        # 管理员账号不存在（如 auth.json 丢失）：重建一个规范的管理员账号
        if username == "admin":
            accounts[username] = {"hash": "", "role": "admin",
                                  "nickname": "管理员", "created": time.time()}
        else:
            print("错误：账号「%s」不存在。普通账号请在网页「用户管理」中创建/重置。" % username,
                  file=sys.stderr)
            return 1

    # 设置新哈希（与 Web 端算法一致）；旧格式账号在此一并规范化为 dict
    accounts[username]["hash"] = auth_service._hash_password(new_pwd)
    accounts[username]["role"] = "admin" if username == "admin" else accounts[username].get("role", "user")
    auth_service._save_accounts(accounts)

    # 重置密码后清理该账号会话，强制重新登录
    revoked = 0
    if not args.no_revoke:
        sessions = auth_service._load_sessions()
        kept = {k: v for k, v in sessions.items() if v.get("username") != username}
        revoked = len(sessions) - len(kept)
        if revoked:
            auth_service._save_sessions(kept)

    # 回读校验，确保写入正确、新密码可登录
    check = auth_service._load_accounts().get(username, {})
    ok = bool(check.get("hash")) and auth_service._verify_password(new_pwd, check["hash"])
    if not ok:
        print("错误：密码写入校验失败，请检查日志文件权限。", file=sys.stderr)
        return 1

    print("✅ 账号「%s」密码已重置成功。" % username)
    print("   新密码：%s" % ("（命令行指定）" if args.password else "（刚才输入）"))
    print("   角色：%s" % check.get("role", "user"))
    if revoked:
        print("   已清理该账号 %d 个旧会话，需用新密码重新登录。" % revoked)
    else:
        print("   请用新密码重新登录。")
    print("   认证文件：%s" % os.path.abspath(auth_service.AUTH_FILE))
    return 0


if __name__ == "__main__":
    sys.exit(main())
