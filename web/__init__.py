"""统一 Web 服务的业务逻辑层（不含 HTTP 路由，路由只在 app.py）。

- orders_service      预约单查询 + 供货跟踪数据
- scheduler_service   定时任务（TaskRunner 与两个任务的执行逻辑）
- session_service     GSC 会话状态 / 刷新 / 接口探测
"""
