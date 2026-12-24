"""GSC_USE_PROXY 代理配置解析测试。

验证 .env 里 GSC_USE_PROXY 直接填代理地址（http:// / socks5:// / 省略协议）时
会写入 requests 会话的 proxies；留空或 0 强制直连；旧开关 1 仍兼容。

用法：python tests/test_proxy.py
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gsc_core import http_sso  # noqa: E402

RESULTS = []


def check(label, actual, expect):
    ok = actual == expect
    RESULTS.append((label, ok))
    print("%-4s %-44s %s" % ("PASS" if ok else "FAIL", label,
          "" if ok else "得到 %r，期望 %r" % (actual, expect)))


def probe(value):
    """在指定 GSC_USE_PROXY 下创建会话，返回 (trust_env, http代理, https代理)。"""
    old = os.environ.get("GSC_USE_PROXY")
    os.environ["GSC_USE_PROXY"] = value
    try:
        s = http_sso._new_session()
        return (s.trust_env, s.proxies.get("http"), s.proxies.get("https"))
    finally:
        if old is None:
            os.environ.pop("GSC_USE_PROXY", None)
        else:
            os.environ["GSC_USE_PROXY"] = old


def main():
    check("留空 -> 强制直连", probe(""), (False, None, None))
    check("0 -> 强制直连", probe("0"), (False, None, None))
    check("false -> 强制直连", probe("false"), (False, None, None))
    check("旧开关 1 -> 跟随系统/环境代理", probe("1"), (True, None, None))

    check("http 代理地址应用到 http/https",
          probe("http://127.0.0.1:7890"),
          (False, "http://127.0.0.1:7890", "http://127.0.0.1:7890"))
    check("socks5 代理地址应用到 http/https",
          probe("socks5://127.0.0.1:7890"),
          (False, "socks5://127.0.0.1:7890", "socks5://127.0.0.1:7890"))
    check("省略协议前缀按 http:// 补全",
          probe("127.0.0.1:7890"),
          (False, "http://127.0.0.1:7890", "http://127.0.0.1:7890"))
    check("带账号密码与首尾空格",
          probe("  http://user:pass@proxy.example.com:8443  "),
          (False, "http://user:pass@proxy.example.com:8443",
           "http://user:pass@proxy.example.com:8443"))

    passed = sum(1 for _, ok in RESULTS if ok)
    print("\n合计 %d 项，通过 %d 项" % (len(RESULTS), passed))
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
