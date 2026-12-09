"""轻量 cron 表达式解析与调度（零第三方依赖）。

仅支持标准的 5 段 cron 表达式：
    ┌──────────── 分 (0-59)
    │ ┌────────── 时 (0-23)
    │ │ ┌──────── 日 (1-31)
    │ │ │ ┌────── 月 (1-12)
    │ │ │ │ ┌──── 星期 (0-6，0=周日)
    │ │ │ │ │
    * * * * *

支持字段语法：* 、数字、范围 a-b 、步进 */n 、列表 a,b（可组合，如 8-23、*/15、1,15,30）。

本项目主要使用：`0 8-23 * * *`（每天 8:00 至 23:00 整点，每小时一次）。
"""

from datetime import datetime, timedelta

# 各字段的取值范围与名称
_FIELD_RANGES = {
    "minute": (0, 59),
    "hour": (0, 23),
    "day": (1, 31),
    "month": (1, 12),
    "weekday": (0, 6),
}


class CronError(ValueError):
    pass


def _parse_field(expr, lo, hi):
    """解析单个 cron 字段表达式，返回排序去重后的允许值集合。"""
    if expr == "*":
        return set(range(lo, hi + 1))

    values = set()
    for part in expr.split(","):
        part = part.strip()
        if not part:
            raise CronError(f"空字段片段：{expr!r}")

        # 步进
        step = 1
        if "/" in part:
            base, _, step_s = part.partition("/")
            if not step_s.isdigit() or int(step_s) <= 0:
                raise CronError(f"非法步进：{part!r}")
            step = int(step_s)
            part = base

        # 范围 或 单值 或 通配
        if "-" in part:
            a, _, b = part.partition("-")
            if not (a.isdigit() and b.isdigit()):
                raise CronError(f"非法范围：{part!r}")
            start, end = int(a), int(b)
            if start < lo or end > hi or start > end:
                raise CronError(f"范围越界：{part!r}")
            values.update(range(start, end + 1, step))
        elif part == "*":
            values.update(range(lo, hi + 1, step))
        elif part.isdigit():
            v = int(part)
            if v < lo or v > hi:
                raise CronError(f"数值越界：{part!r}")
            values.add(v)
        else:
            raise CronError(f"无法解析片段：{part!r}")

    return values


def _days_in_month(year, month):
    if month == 12:
        nxt = datetime(year + 1, 1, 1)
    else:
        nxt = datetime(year, month + 1, 1)
    return (nxt - timedelta(days=1)).day


class CronSchedule:
    """解析一个 5 段 cron 表达式，并计算下一次触发时间。"""

    def __init__(self, expr):
        parts = expr.split()
        if len(parts) != 5:
            raise CronError(f"需要 5 段 cron 表达式，实际 {len(parts)} 段：{expr!r}")
        self.expr = expr
        self.minutes = _parse_field(parts[0], 0, 59)
        self.hours = _parse_field(parts[1], 0, 23)
        self.days = _parse_field(parts[2], 1, 31)
        self.months = _parse_field(parts[3], 1, 12)
        self.weekdays = _parse_field(parts[4], 0, 6)

    def _matches_date(self, dt):
        """判断某个日期（日/月/星期）是否满足 cron 的日期约束。"""
        # cron 中「日」与「星期」是 OR 关系（只要其一为 * 则按另一字段约束）；
        # 本实现采用常见简化：两者都非通配时需同时满足（AND），
        # 任一为通配时由另一字段决定。对本项目 `* *` 场景无影响。
        # cron 星期 0=周日；datetime.weekday() 0=周一，需换算
        day_ok = dt.day in self.days
        weekday_ok = (dt.weekday() + 1) % 7 in self.weekdays

        if self.days == set(range(1, 32)) and self.weekdays == set(range(0, 7)):
            return True
        if self.days == set(range(1, 32)):
            return weekday_ok
        if self.weekdays == set(range(0, 7)):
            return day_ok
        return day_ok and weekday_ok

    def next_after(self, after_dt):
        """返回严格晚于 after_dt 的下一次触发时间（datetime）。"""
        dt = after_dt.replace(second=0, microsecond=0) + timedelta(minutes=1)
        # 最多向后搜索 4 年（涵盖闰年），避免死循环
        limit = after_dt + timedelta(days=366 * 4)
        while dt <= limit:
            if dt.month not in self.months:
                dt = dt.replace(month=dt.month + 1 if dt.month < 12 else 1,
                                day=1, hour=0, minute=0) \
                    if dt.month < 12 else dt.replace(year=dt.year + 1, month=1,
                                                     day=1, hour=0, minute=0)
                continue
            if dt.hour not in self.hours:
                dt = (dt + timedelta(hours=1)).replace(minute=0)
                continue
            if dt.minute not in self.minutes:
                dt = (dt + timedelta(minutes=1)).replace(second=0, microsecond=0)
                continue
            # 检查日期是否合法（超出当月天数则跳到下月）
            if dt.day > _days_in_month(dt.year, dt.month):
                if dt.month == 12:
                    dt = dt.replace(year=dt.year + 1, month=1, day=1, hour=0, minute=0)
                else:
                    dt = dt.replace(month=dt.month + 1, day=1, hour=0, minute=0)
                continue
            if self._matches_date(dt):
                return dt
            # 当天不满足，跳到下一天 00:00
            dt = (dt.replace(hour=0, minute=0) + timedelta(days=1))
        raise CronError(f"在时间范围内未找到触发点：{self.expr}")


def describe(expr):
    """生成 cron 表达式的可读描述（供日志/前端展示）。"""
    try:
        sched = CronSchedule(expr)
    except CronError as e:
        return f"无效表达式（{e}）"

    def fmt_hours():
        hs = sorted(sched.hours)
        if hs == list(range(0, 24)):
            return "每小时"
        if hs == list(range(8, 24)):
            return "每天 8 至 23 点"
        # 检测连续区间
        ranges = []
        start = prev = hs[0]
        for h in hs[1:]:
            if h == prev + 1:
                prev = h
            else:
                ranges.append((start, prev))
                start = prev = h
        ranges.append((start, prev))
        return "每天 " + "、".join(
            f"{a} 点" if a == b else f"{a} 至 {b} 点" for a, b in ranges)

    minutes = sorted(sched.minutes)
    if minutes == [0]:
        min_desc = "整点"
    elif minutes == list(range(0, 60)):
        min_desc = "每分钟"
    else:
        min_desc = f"{','.join(map(str, minutes))} 分"
    return f"{fmt_hours()}的 {min_desc}"
