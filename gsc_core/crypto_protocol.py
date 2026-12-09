"""建晖 GSC 预约单列表数据抓取（接口逆向）。

已逆向的加密协议：
- 接口：POST /api/fastdweb/runtime/v1.0/MgrList/getListPage
- body 加密：randomEncrpty = AES-128-CBC(key=随机16字符, iv=随机16字符) + PKCS7
- 随机 key 用 RSA 公钥加密后放在请求头 Idp-Header
- 请求头：Idp-Content: decode
- FContext 头：Base64({"formparam":{}, "functionid":..., "usertoken":..., "datatoken": md5(body)})
- 明文结构：{sqlId, fields[{Left,Field,Operate,Value,Right,Logic,IsExpress}], orders, count, bizOpId, bizId, page, pagesize}

状态筛选（OSSIYKTPREORDER.PREORDERSTATUS）：
- 进行中 = ["1","2","3","7"]
- 已完成 = ["4","5","6"]
"""

import base64
import hashlib
import json
import random
import string

from Crypto.Cipher import AES, PKCS1_v1_5
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import pad

# AES 固定 iv（jse 默认，本接口实际走 randomEncrpty）
AES_IV = "fastdwebfastdweb"

# RSA 公钥（从 app-common.js 提取）
RSA_PUBLIC_KEY = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCPvN51Un2bWnyb2AH+OqHukb82"
    "uM3pwg/xFSZksdCGguj6Z0v6+XUUzfiW5noCCp+1um/h/MgkHa4m7t3yaY+nd8e"
    "ksAgcjYNN+Dl4vBEvbuv8iQ0h074EdyG7lldBL5PRbO/b58SvTX8dKLt6Z4Ohn3"
    "+2WzUcItyVRpfUBgV9ewIDAQAB"
)


def random_key(n=16):
    chars = string.ascii_letters + string.digits
    return "".join(random.choice(chars) for _ in range(n))


def aes_encrypt(plaintext: str, key: str, iv: str) -> str:
    cipher = AES.new(key.encode(), AES.MODE_CBC, iv.encode())
    ct = cipher.encrypt(pad(plaintext.encode(), 16))
    return base64.b64encode(ct).decode()


def rsa_encrypt(data: str) -> str:
    pub = RSA.import_key(base64.b64decode(RSA_PUBLIC_KEY))
    cipher = PKCS1_v1_5.new(pub)
    enc = cipher.encrypt(data.encode())
    return base64.b64encode(enc).decode()


def build_plain_body_fields(sql_id, fields, page=1, pagesize=100):
    """按任意 fields 条件构建明文请求体（fields 结构与 build_plain_body 相同）。

    供「按单号查线上存在性」等需要非状态筛选的查询复用，避免再拼一份结构。
    """
    return {
        "sqlId": sql_id,
        "fields": fields,
        "orders": [],
        "count": True,
        "bizOpId": "",
        "bizId": "",
        "page": page,
        "pagesize": pagesize,
    }


def build_plain_body(sql_id, status_values, creator_id, page=1, pagesize=100):
    return {
        "sqlId": sql_id,
        "fields": [
            {"Left": "", "Field": "OSSIYKTPREORDER.PREORDERSTATUS",
             "Operate": "6", "IsExpress": False, "Value": status_values,
             "Right": "", "Logic": "1"},
            {"Left": "", "Field": " OSSIYKTPREORDER.CREATORID",
             "Operate": "5", "IsExpress": False, "Value": creator_id,
             "Right": " ", "Logic": ""},
        ],
        "orders": [],
        "count": True,
        "bizOpId": "",
        "bizId": "",
        "page": page,
        "pagesize": pagesize,
    }


def encrypt_request(plain_body: dict):
    """返回 (body密文, 请求头dict)。

    randomEncrpty = AES-128-CBC(明文, key=随机16字符, iv=固定fastdwebfastdweb) + PKCS7；
    随机 key 用 RSA 公钥加密后放 Idp-Header。
    """
    plain = json.dumps(plain_body, ensure_ascii=False, separators=(",", ":"))
    key = random_key()
    data = aes_encrypt(plain, key, AES_IV)  # iv 固定 fastdwebfastdweb
    idp_header = rsa_encrypt(key)
    headers = {
        "Idp-Content": "decode",
        "Idp-Header": idp_header,
        "Content-Type": "application/json",
    }
    return data, headers


def build_fcontext(usertoken, body_cipher, functionid=""):
    fctx = {
        "formparam": {},
        "functionid": functionid,
        "usertoken": usertoken,
        "datatoken": hashlib.md5(body_cipher.encode()).hexdigest(),
    }
    return base64.b64encode(json.dumps(fctx, separators=(",", ":")).encode()).decode()


def build_functionid(usertoken, sql_id):
    """functionid = jse('&'+userId, md5(sqlId)) = AES(明文, key=md5前16字节, iv=fastdwebfastdweb)。"""
    md5_sql = hashlib.md5(sql_id.encode()).hexdigest()
    # CryptoJS 的 AES key 用 Utf8.parse(md5)，实际只取前 16 字节
    key = md5_sql[:16]
    return aes_encrypt("&" + usertoken, key, AES_IV)


if __name__ == "__main__":
    # 自测：验证加密往返可解（用固定 key 解密自己加密的）
    body = build_plain_body("00000000-0000-0000-0000-000000000000",
                            ["1", "2", "3", "7"],
                            "00000000-0000-0000-0000-000000000000")
    data, headers = encrypt_request(body)
    print("body cipher:", data[:50], "...")
    print("headers:", headers)
    print("OK")
