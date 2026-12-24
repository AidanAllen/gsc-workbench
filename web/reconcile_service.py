"""完成对账：导出日志与已对账日期标记的业务封装（纯逻辑，不依赖 HTTP 对象）。

路由层只负责取会话身份、解析参数与回写 JSON；校验与落库在 gsc_core/reconcile.py。
"""

from gsc_core import reconcile


def record_export(username, nickname, direction, filters, supplier_name="",
                  period_no=None, filename="", row_count=0):
    """导出成功后留痕：谁、何时、导出哪类对账单、覆盖什么范围。"""
    filters = filters or {}
    return reconcile.append_export_log(
        username=username,
        nickname=nickname,
        direction=direction,
        date_start=filters.get("enter_date_start") or "",
        date_end=filters.get("enter_date_end") or "",
        date_type=filters.get("date_type") or "pound",
        supplier_name=supplier_name or "",
        period_no=period_no,
        keyword=filters.get("keyword") or "",
        product_type=filters.get("product_type") or "",
        bill_status=filters.get("status") or "",
        filename=filename or "",
        row_count=row_count,
    )


def get_logs(page=1, pagesize=20, direction=None, keyword=None):
    try:
        return reconcile.query_export_logs(
            page=page, pagesize=pagesize,
            direction=direction or None, keyword=keyword or None)
    except ValueError as e:
        return {"error": str(e)}


def get_marks():
    """已对账日期总览：逐日标记（日历用）+ 天数与首末日期汇总。"""
    return reconcile.mark_overview()


def set_mark(date_start, date_end, action, username, nickname="", reconciled_on=""):
    """标记 / 取消标记某日期范围为已对账（上下游同时对账）。

    reconciled_on：用户选择的对账日期（mark 时生效，留空默认今天）。
    返回 (ok, message, affected_days)。
    """
    act = (action or "mark").strip().lower()
    try:
        if act == "mark":
            n = reconcile.mark_range(date_start, date_end, username, nickname,
                                     reconciled_on=reconciled_on)
            return True, f"已将 {n} 天标记为已对账", n
        if act == "unmark":
            n = reconcile.unmark_range(date_start, date_end)
            if n == 0:
                return False, "所选范围内没有已对账标记", 0
            return True, f"已取消 {n} 天的已对账标记", n
    except ValueError as e:
        return False, str(e), 0
    return False, "操作无效（仅支持 mark / unmark）", 0
