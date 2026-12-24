# GSC 工作台 · HTTPS 部署与反代头透传验证清单

> 适用场景：GSC 工作台通过 **1Panel（Nginx/OpenResty）反向代理** 暴露到公网，
> TLS 在反代层终结，后端 `127.0.0.1:8788` 保持 HTTP 不变。
>
> 本文配合本次安全加固（登录暴力破解锁定、敏感接口限流、CORS 收紧、Cookie Secure）
> 一起使用，确保上线后登录、IP 绑定、Cookie 均正常。

---

## 一、背景：为什么反代头透传是命门

后端 `auth_service._client_ip()` 通过 `X-Forwarded-For` 首个地址判定客户端公网 IP，
并据此做 **IP 绑定**（IP 变化即判定掉线）与 **暴力破解的 IP 维度锁定**。

若反代未正确透传这些头，后端拿到的会是 `127.0.0.1`，导致：

1. 所有用户被当成同一个 IP；
2. 一人触发 IP 维度锁定（跨账号失败 20 次）会**误伤所有人**；
3. `Secure` Cookie 标记依赖 `X-Forwarded-Proto`，漏传则 HTTPS 下 Cookie 不带 Secure。

因此部署后**必须逐项验证透传**，不能只凭 nginx 配置"看起来写了"。

---

## 二、1Panel 反代配置

### 1. 创建网站

1Panel → 网站 → 创建网站 → 类型选 **「反向代理」**（不是"静态网站"）。

- 域名：`gsc.你的域名.com`
- 代理地址：`http://127.0.0.1:8788`

### 2. 反代配置（`location /` 内确保以下项）

```nginx
location / {
    proxy_pass http://127.0.0.1:8788;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;   # ← IP 绑定依赖
    proxy_set_header X-Forwarded-Proto $scheme;                     # ← Secure 标记依赖
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
}
```

### 3. 申请 HTTPS 证书

网站 → HTTPS → 一键申请 **Let's Encrypt**，勾选「自动续签」。

### 4. 安全响应头（可选，建议）

`server` 块内加：

```nginx
add_header X-Content-Type-Options "nosniff" always;
add_header X-Frame-Options "DENY" always;
add_header Referrer-Policy "strict-origin-when-cross-origin" always;
add_header Strict-Transport-Security "max-age=31536000; includeSubDomains; preload" always;
add_header Content-Security-Policy "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self';" always;
```

> ⚠️ 加 CSP 后先自测所有页面（尤其 `/photos/` 照片、字体、图表）是否正常渲染，再正式启用。

### 5. 防火墙收紧

1Panel → 主机 → 防火墙：只放行 `80`、`443`；**不要**放行 `8788`。
（`8788` 只应被本机反代访问，一旦直接暴露公网等于绕过 TLS。）

---

## 三、反代头透传验证

### 方式 1：浏览器直看（推荐）

1. 重启后端服务（`scripts\start.bat` 或 `python web/app.py`）。
2. 用**管理员账号**登录后，浏览器访问：

   ```
   https://你的域名/api/diag/headers
   ```

3. 按下面字段判断：

| 字段 | 正常值 | 异常说明 |
|---|---|---|
| `x_forwarded_for` | 你的真实公网 IP（如 `113.x.x.x`） | 为空或一直 `127.0.0.1` → 反代没传该头 |
| `x_forwarded_proto` | `https` | 为 `http` 或空 → Secure 标记不生效 |
| `resolved_client_ip` | 你的真实公网 IP | IP 绑定实际用的值，必须是真实 IP |
| `is_https` | `true` | `false` → `X-Forwarded-Proto` 没传对 |
| `client_addr` | `127.0.0.1` | 正常（同机反代，直连地址即本机） |

**核心判据**：`x_forwarded_for` 与 `resolved_client_ip` 必须等于真实公网 IP，且 `is_https` 为 `true`。

### 方式 2：手机流量复测（必做）

本机浏览器访问可能是 `127.0.0.1` 短路，测不准。正确做法：

1. 手机**关 WiFi、用 4G/5G 流量**访问 `https://你的域名/api/diag/headers`；
2. 看 `x_forwarded_for` 是否为手机运营商的公网 IP。

同时验证 IP 绑定在真实公网访问下正常（不同 IP 访问不掉线、不误判）。

### 方式 3：命令行模拟（可选）

在服务器上执行，模拟"反代正确透传"的请求，验证后端读取逻辑：

```bash
curl -s http://127.0.0.1:8788/api/diag/headers \
  -H "X-Forwarded-For: 113.1.2.3" \
  -H "X-Forwarded-Proto: https" \
  -H "Cookie: gsc_token=你的登录token"
```

返回的 `x_forwarded_for` 应为 `113.1.2.3`、`is_https` 为 `true`。
若此处正确但真实公网访问不对，说明问题在反代层而非后端。

---

## 四、排查速查表

| 现象 | 原因 | 处理 |
|---|---|---|
| `is_https = false` | 缺 `X-Forwarded-Proto` | 反代加 `proxy_set_header X-Forwarded-Proto $scheme;` |
| `x_forwarded_for` 空或 `127.0.0.1` | 缺 `X-Forwarded-For` | 加 `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;` |
| 头都传了但值不对 | 多层反代 / 负载均衡覆盖头 | 检查是否套了 CDN/多层代理；确认网站类型是「反向代理」 |
| 接口返回 403 | 未登录或非管理员 | 诊断接口仅管理员可见，用管理员账号登录后再访问 |
| 登录后立刻掉线 | IP 绑定拿到的是内网/代理 IP | 按方式 2 手机流量复测，确认 `resolved_client_ip` 为真实公网 IP |

---

## 五、上线前最终自检

- [ ] 反代网站类型选的是「反向代理」
- [ ] `X-Forwarded-For` / `X-Real-IP` / `X-Forwarded-Proto` 三项头均已配置
- [ ] HTTPS 证书已申请且开启自动续签
- [ ] 防火墙只放行 80/443，未暴露 8788
- [ ] `/api/diag/headers` 返回 `is_https = true`、`resolved_client_ip` 为真实公网 IP
- [ ] 手机 4G/5G 流量登录 + 登出正常，会话不闪断
- [ ] Cookie 在 HTTPS 下含 `Secure` 标记（浏览器 DevTools → Application → Cookies 查看）
- [ ] 登录请求体为 `password_enc` 密文而非明文 `password`（DevTools → Network 查看）
- [ ] （待办）`.env` 中 `INSPUR_PASSWORD` 明文凭据已迁移到安全存储并轮换

---

## 六、关联的安全加固改动（本会话）

| 项 | 文件 | 状态 |
|---|---|---|
| 登录暴力破解锁定（两级：账号 5 次 / IP 20 次，锁 15 分钟） | `web/auth_service.py` | ✅ 完成 |
| 登录密码 RSA 加密传输（前端 OAEP/SHA-256 加密 → 后端解密） | `web/auth_service.py`、`web/app.py`、`web/login.html` | ✅ 完成 |
| 敏感接口限流（改密/创建用户/重置密码） | `web/auth_service.py`、`web/app.py` | ✅ 完成 |
| CORS 收紧（移除 `Access-Control-Allow-Origin: *`） | `gsc_core/http_utils.py` | ✅ 完成 |
| Cookie Secure 标记（随 `X-Forwarded-Proto` 动态） | `web/auth_service.py`、`web/app.py` | ✅ 完成 |
| 反代头透传诊断接口 `/api/diag/headers` | `web/app.py` | ✅ 完成 |
| HTTPS 传输加密 | 1Panel 反代配置 | ⏳ 待部署 |
