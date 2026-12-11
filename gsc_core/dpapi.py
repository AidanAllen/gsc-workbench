"""跨平台会话凭据加密封装（AES-256-GCM + PBKDF2，基于 pycryptodome）。

用于加密敏感凭据（如 GSC 会话 Cookie），替代明文落盘。与「DPAPI 绑定单台 Windows
机器」不同，本实现**跨 Windows / Linux 通用**——这是硬性要求：项目既在本机 Windows
开发调试，也要部署到 Linux（1Panel）生产环境，两套环境必须用同一套加解密逻辑，
否则一边加密的文件在另一边解不开。

安全模型（如实说明，避免误以为"万无一失"）：
  * 密钥存项目根 `.gsc_cookie_key`（已 gitignore，不入库），首次启动自动生成 32 字节
    随机密钥，Linux 下 chmod 600 收紧。
  * 密文格式自描述（含 salt / nonce / tag），跨平台、跨重启均可解。
  * **边界**：密钥与密文同机存放，防的是「单独拷走 session_cookie.json 后离线还原」，
    以及「文件泄露到备份/共享/日志」这类场景；它**不能**阻止同机的、能读密钥文件的
    进程读取（那是文件系统权限与账户隔离的职责）。若需更强的本机防护，应进一步把
    密钥迁移到系统凭据管理器（Windows 凭据管理器 / Linux secret-service）或 KMS。

用法：
    from gsc_core import dpapi  # 模块名沿用旧名，避免改动调用方
    cipher = dpapi.protect(b"明文")     # -> 自描述字符串
    plain  = dpapi.unprotect(cipher)    # -> bytes，失败抛 dpapi.DpapiError
"""

import base64
import json
import os

from Crypto.Cipher import AES
from Crypto.Protocol.KDF import PBKDF2
from Crypto.Random import get_random_bytes

from . import config

# 密钥文件：项目根 .gsc_cookie_key，随 .gitignore 排除
_KEY_FILE = os.path.join(config.BASE_DIR, ".gsc_cookie_key")

# PBKDF2 参数（密钥从随机盐派生，抗彩虹表；迭代次数取兼顾性能与强度的折中）
_KDF_ITER = 120_000
_SALT_BYTES = 16
_NONCE_BYTES = 12
_TAG_BYTES = 16
_KEY_BYTES = 32

# 密文格式：v1:<b64salt>:<b64nonce>:<b64ciphertext+tag>
_MAGIC = "v1"


class DpapiError(Exception):
    """加解密失败（密钥缺失/不匹配、密文损坏、跨机迁移未带密钥等）。"""


def _key_path() -> str:
    return _KEY_FILE


def _load_or_create_key() -> bytes:
    """读取密钥文件；不存在则生成并落盘。密钥 32 字节，存 base64。"""
    if os.path.exists(_KEY_FILE):
        with open(_KEY_FILE, "r", encoding="utf-8") as f:
            raw = f.read().strip()
        try:
            key = base64.b64decode(raw)
            if len(key) == _KEY_BYTES:
                return key
        except Exception:
            pass
        # 密钥文件损坏：视为缺失，重新生成（旧密文将无法解密，属预期降级）
    key = get_random_bytes(_KEY_BYTES)
    _write_key(key)
    return key


def _write_key(key: bytes):
    try:
        os.makedirs(os.path.dirname(_KEY_FILE), exist_ok=True)
        tmp = _KEY_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(base64.b64encode(key).decode("ascii"))
        os.replace(tmp, _KEY_FILE)
        # Linux/类 Unix 收紧权限；Windows 下 chmod 是空操作，忽略
        try:
            os.chmod(_KEY_FILE, 0o600)
        except OSError:
            pass
    except Exception:
        # 密钥落盘失败仅记录，不阻断（本次进程内存里仍持有 key）
        pass


def _derive_key(salt: bytes, master: bytes) -> bytes:
    return PBKDF2(master, salt, dkLen=_KEY_BYTES, count=_KDF_ITER)


def protect(data: bytes) -> str:
    """加密字节，返回自描述字符串 v1:<salt>:<nonce>:<ct+tag>。"""
    if not isinstance(data, bytes):
        data = str(data).encode("utf-8")
    master = _load_or_create_key()
    salt = get_random_bytes(_SALT_BYTES)
    nonce = get_random_bytes(_NONCE_BYTES)
    key = _derive_key(salt, master)
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
    ct, tag = cipher.encrypt_and_digest(data)
    return ":".join([
        _MAGIC,
        base64.b64encode(salt).decode("ascii"),
        base64.b64encode(nonce).decode("ascii"),
        base64.b64encode(ct + tag).decode("ascii"),
    ])


def unprotect(cipher_text: str) -> bytes:
    """解密 protect() 产出的字符串，返回明文；失败抛 DpapiError。"""
    if not cipher_text:
        raise DpapiError("空密文")
    parts = cipher_text.split(":")
    if len(parts) != 4 or parts[0] != _MAGIC:
        raise DpapiError("密文格式不符（非本模块产出）")
    try:
        salt = base64.b64decode(parts[1])
        nonce = base64.b64decode(parts[2])
        blob = base64.b64decode(parts[3])
    except Exception as e:
        raise DpapiError("密文 Base64 解码失败: %s" % e)
    if len(blob) < _TAG_BYTES:
        raise DpapiError("密文长度异常")
    ct, tag = blob[:-_TAG_BYTES], blob[-_TAG_BYTES:]
    master = _load_or_create_key()
    key = _derive_key(salt, master)
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
    try:
        return cipher.decrypt_and_verify(ct, tag)
    except ValueError:
        # GCM 校验失败：密钥不匹配或密文被篡改
        raise DpapiError("解密校验失败（密钥不匹配或密文被篡改）")
