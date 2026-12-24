"""GSC 平台数据抓取核心库（纯接口，零浏览器）。

- config.py          平台配置
- storage.py         数据目录（data/）布局与旧路径自动迁移
- common.py          公共常量 + 凭据加载 + 数据库访问 + 线上预约单列表查询
- crypto_protocol.py 加密协议（AES + RSA）
- http_sso.py        浪潮 InspurId CAS SSO 登录
- track.py           磅单字段 + 照片抓取核心
- deduct.py          质检扣点「值」的统一口径（抓取/网站/导出共用）
- export_excel.py    Excel 导出（对账单 / 结算单）
- scheduler.py       轻量 cron 表达式调度
- http_utils.py      Web 服务公共基类
"""
