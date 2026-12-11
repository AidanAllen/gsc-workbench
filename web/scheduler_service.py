"""定时任务：TaskRunner（后台线程 + cron 调度）与两个任务的执行逻辑。"""

import json
import os
import sqlite3
import threading
import time
import traceback
from collections import deque
from datetime import datetime
from itertools import islice

from gsc_core import sync_lock
from gsc_core import track as tk
from gsc_core.common import (
    DB_PATH, GROUPS, IMAGE_DIR, IMAGE_EXTS, IN_PROGRESS_STATUS,
    append_skip_record, append_status_event, append_task_log, fetch_all_orders,
    fetch_orders_by_billcodes, get_task_logs, init_orders_table, iter_order_pages,
    latest_receipts, load_credentials, load_task_state, mark_order_deleted,
    save_orders, save_receipt, save_task_state, upsert_order,
)
from gsc_core.http_sso import InspurSsoSession
from gsc_core.scheduler import CronSchedule, CronError, describe


class TaskRunner:
    """单个定时任务：后台线程 + cron 表达式调度 + 状态/日志。"""

    def __init__(self, key, name, desc, default_cron, run_fn, deprecated=False,
                 full_run_fn=None):
        self.key = key
        self.name = name
        self.desc = desc
        self.cron = default_cron          # cron 表达式字符串
        self._schedule = CronSchedule(default_cron)
        self.run_fn = run_fn              # callable(sso, log, owner)->str 结果摘要
        self.full_run_fn = full_run_fn    # 全量执行的 run_fn；为 None 时任务不支持全量
        self.deprecated = deprecated      # 已并入其它任务：保留展示但拒绝启动
        self._stop_event = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._running = False             # 循环是否在跑
        self._executing = False           # 是否正在执行单次
        self.last_run = None              # 上次完成时间 str
        self.last_result = ""             # 上次结果摘要
        self._owner = ""                  # 本轮租约持有者标识（写拦截记录用）
        self.logs = deque(maxlen=200)     # 内存缓存（写库失败时兜底）

    # ---- 状态快照（供 API）----
    def snapshot(self):
        with self._lock:
            try:
                nxt = self._schedule.next_after(datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
            except CronError:
                nxt = None
            state = {
                "key": self.key,
                "name": self.name,
                "desc": self.desc,
                "cron": self.cron,
                "cron_desc": describe(self.cron),
                "next_run": nxt,
                "active": self._running,
                "executing": self._executing,
                "deprecated": self.deprecated,
                "full_supported": bool(self.full_run_fn),
                "last_run": self.last_run,
                "last_result": self.last_result,
            }
        # 日志从数据库读（持久化，最新在前），内存缓存作为兜底
        logs = get_task_logs(self.key, limit=200) or list(reversed(self.logs))
        state["logs"] = logs
        return state

    def _log(self, msg):
        ts = datetime.now().strftime("%m-%d %H:%M:%S")
        with self._lock:
            self.logs.append((ts, msg))
        try:
            append_task_log(self.key, ts, msg)   # 写库失败不影响任务运行
        except Exception:
            pass
        print(f"[{self.name}][{ts}] {msg}")

    # ---- 生命周期 ----
    def _persist(self, active=None):
        """把 cron + 运行开关写入数据库，进程重启后可恢复。"""
        try:
            save_task_state(self.key, self.cron,
                            self._running if active is None else active)
        except Exception:
            pass

    def start(self):
        if self.deprecated:
            return False, "该任务已并入「统一同步」，请启动「统一同步」"
        with self._lock:
            if self._running:
                return False, "任务已在运行"
            self._stop_event.clear()
            self._running = True
            self._thread = threading.Thread(
                target=self._loop, name=f"task-{self.key}", daemon=True)
            self._thread.start()
        self._persist(True)
        nxt = self._schedule.next_after(datetime.now()).strftime("%H:%M:%S")
        self._log(f"任务已启动，cron={self.cron}（下次 {nxt}）")
        return True, "已启动"

    def stop(self):
        with self._lock:
            if not self._running:
                return False, "任务未在运行"
            self._stop_event.set()
            self._running = False
        self._persist(False)
        self._log("收到停止指令，本轮结束后退出")
        return True, "已停止"

    def set_cron(self, expr):
        try:
            new_sched = CronSchedule(expr)
        except CronError as e:
            return False, f"无效 cron 表达式：{e}"
        with self._lock:
            self.cron = expr
            self._schedule = new_sched
        self._persist()
        nxt = new_sched.next_after(datetime.now()).strftime("%H:%M:%S")
        self._log(f"cron 已改为 {expr}（下次 {nxt}）")
        return True, f"cron 已改为 {expr}"

    def restore_state(self):
        """按数据库里记录的状态恢复：cron 表达式 + 上次是否在运行。

        返回 "resumed"（上次在运行，已自动启动）/ "stopped"（保持停止）/
        "deprecated"（已并入其它任务，不再自动启动）/ None（无记录）。
        """
        if self.deprecated:
            return "deprecated"
        # 重启后内存里的「上次结果」是空的，页面会显示「—」，像是从没跑过。
        # 从回执表把上一轮的真实摘要捞回来：数据库里记着才叫「上次」。
        try:
            rec = latest_receipts(self.key, 1)
            if rec:
                with self._lock:
                    self.last_run = rec[0].get("ts")
                    self.last_result = rec[0].get("summary") or ""
        except Exception:
            pass                          # 回执读不到不影响调度恢复
        try:
            st = load_task_state(self.key)
        except Exception:
            return None
        if not st:
            return None

        cron = (st.get("cron") or "").strip()
        if cron and cron != self.cron:
            try:
                self._schedule = CronSchedule(cron)
                self.cron = cron
            except CronError:
                self._log(f"✗ 恢复 cron 失败（{cron}），沿用默认 {self.cron}")

        if st.get("active"):
            ok, _ = self.start()
            if ok:
                self._log("已按上次运行状态自动恢复（重启前为运行中）")
            return "resumed"

        self._persist(False)
        return "stopped"

    def _loop(self):
        while not self._stop_event.is_set():
            with self._lock:
                schedule = self._schedule
            nxt = schedule.next_after(datetime.now())
            # 分段等待，可被 stop 立即打断
            while not self._stop_event.is_set():
                wait = (nxt - datetime.now()).total_seconds()
                if wait <= 0:
                    break
                self._stop_event.wait(min(wait, 60))
            if self._stop_event.is_set():
                break
            self._run_once()
        self._log("任务已停止")

    def _run_once(self, run_fn=None):
        with self._lock:
            if self._executing:
                self._log("上一轮仍在执行，跳过本轮")
                return
            self._executing = True

        # 跨进程单写锁：多开窗口时两个服务各跑一份任务，靠它保证同一时刻只有一方在写
        owner = sync_lock.make_owner(self.key)
        self._owner = owner
        got, holder = sync_lock.acquire(sync_lock.SCOPE_POUND, owner, task_key=self.key)
        if not got:
            msg = "本轮未执行：磅单写锁由 %s 持有（另一任务或另一窗口正在写）" % holder
            self._log(msg)
            try:
                append_skip_record("locked", source_task=self.key, source_owner=owner,
                                   covered_by=holder, detail=msg)
            except Exception:
                pass
            with self._lock:
                self._executing = False
            return

        hb_stop = threading.Event()
        threading.Thread(target=self._heartbeat, args=(owner, hb_stop),
                         name=f"{self.key}-heartbeat", daemon=True).start()
        try:
            u, p = load_credentials()
            if not u or not p:
                self._log("✗ 未配置凭据（.env 缺少 INSPUR_USERNAME/PASSWORD）")
                return
            result = self._exec_with_retry(u, p, run_fn)
            if result is None:
                return
            with self._lock:
                self.last_run = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                self.last_result = result
            self._log(f"本轮完成：{result}")
        except Exception as e:
            self._log(f"✗ 执行出错：{e}")
            self._log(traceback.format_exc().strip().splitlines()[-1])
        finally:
            hb_stop.set()
            try:
                sync_lock.release(sync_lock.SCOPE_POUND, owner)
            except Exception:
                pass
            with self._lock:
                self._executing = False

    def _heartbeat(self, owner, stop_event):
        """执行期间续租：一轮跑太久（照片多）也不该被别人当成过期锁抢走。"""
        while not stop_event.wait(300):
            try:
                sync_lock.renew(sync_lock.SCOPE_POUND, owner)
            except Exception:
                pass

    def _exec_with_retry(self, u, p, run_fn=None):
        """执行任务，遇会话失效/瞬时故障时重新登录重试一次。"""
        fn = run_fn or self.run_fn
        sso = InspurSsoSession(u, p)
        if not sso.login():
            self._log("✗ SSO 登录失败")
            return None
        try:
            return fn(sso, self._log, self._owner)
        except Exception as e:
            msg = str(e)
            transient = ("JSONDecodeError" in type(e).__name__ or "非 JSON" in msg
                         or "HTTP 4" in msg or "HTTP 5" in msg)
            if not transient:
                raise
            self._log(f"  执行遇瞬时故障（{msg}），重新登录重试一次…")
            time.sleep(2)
            sso2 = InspurSsoSession(u, p)
            if sso2.login(force=True):
                return fn(sso2, self._log, self._owner)
            self._log("  重试登录失败")
            return None

    def run_once_now(self):
        """立即执行一次（在独立线程中，避免阻塞 HTTP）。"""
        with self._lock:
            if self._executing:
                return False, "任务正在执行中，请稍候"
        threading.Thread(target=self._run_once, name=f"task-{self.key}-once",
                        daemon=True).start()
        self._log("手动触发一次执行")
        return True, "已触发执行"

    def run_full_once_now(self):
        """全量执行一次（进行中全量 + 已完成固定翻前 10 页，不早停）。

        仅支持绑定了 full_run_fn 的任务；复用 _run_once 的单写锁 / 心跳 / 重试。
        """
        if not self.full_run_fn:
            return False, "该任务不支持全量执行"
        with self._lock:
            if self._executing:
                return False, "任务正在执行中，请稍候"
        threading.Thread(target=self._run_once, args=(self.full_run_fn,),
                         name=f"task-{self.key}-full", daemon=True).start()
        self._log("手动触发全量执行（进行中全量 + 已完成前 10 页）")
        return True, "已触发全量执行"


# ---------------------------------------------------------------------------
# 任务执行逻辑
# ---------------------------------------------------------------------------

def _online_by_id(rows):
    """线上预约单行列表 -> {订单ID: 行}。"""
    return {rid: r for r in rows if (rid := r.get("ID") or r.get("BILLCODE"))}


def _orders_without_license():
    """进行中订单里驾驶证目录还没有图片的 (id, bill_code)。"""
    need = []
    conn = sqlite3.connect(DB_PATH)
    try:
        for rid, bc in conn.execute("SELECT id, bill_code FROM orders WHERE group_name='进行中'"):
            folder = os.path.join(IMAGE_DIR, bc, "license")
            has = (os.path.isdir(folder)
                    and any(f.lower().endswith(IMAGE_EXTS) for f in os.listdir(folder)))
            if not has:
                need.append((rid, bc))
    finally:
        conn.close()
    return need


def run_refresh_orders(sso, log, owner=None):
    """刷新进行中订单 + 同步抓取磅单、照片、驾驶证，返回结果摘要。"""
    # 1. 拉取线上进行中列表
    online = _online_by_id(fetch_all_orders(sso.gsc, IN_PROGRESS_STATUS))

    # 2. 对比本地：状态变更 / 新增 / 移出进行中
    conn = sqlite3.connect(DB_PATH)
    try:
        local = {}
        for rid, raw in conn.execute("SELECT id, raw_json FROM orders WHERE group_name='进行中'"):
            try:
                local[rid] = json.loads(raw).get("PREORDERSTATUS")
            except (TypeError, ValueError):
                local[rid] = None
        bill_codes = dict(conn.execute("SELECT id, bill_code FROM orders"))
    finally:
        conn.close()

    changed = [(rid, local[rid], row.get("PREORDERSTATUS"))
               for rid, row in online.items()
               if rid in local and local[rid] != row.get("PREORDERSTATUS")]
    new_ids = [rid for rid in online if rid not in local]
    removed = [rid for rid in local if rid not in online]

    # 3. 覆盖列表字段（变更 + 新增）
    touched = [c[0] for c in changed] + new_ids
    for rid in touched:
        upsert_order(online[rid])
    for rid, old, new in changed:
        log(f"  状态变更 {online[rid].get('BILLCODE')}（{old}→{new}）")

    # 计数累加器：跳过与失败分开统计，跳过不计入成功
    pound_ok = img_total = skip_cnt = fail_cnt = 0

    def _acc(res):
        nonlocal pound_ok, img_total, skip_cnt, fail_cnt
        pound_ok += res["ok"]
        img_total += res["photos"]
        skip_cnt += res["skip"]
        fail_cnt += res["failed"]

    # 4. 同步抓磅单 + 照片（新增 / 变更 分开走各自的写边界）
    #    new：首次写入磅单，全列可写；transition：状态跃迁，同样全列但空值不覆盖，
    #    两者分别打 last_sync_source 标记，事后能查出这行是哪条路径写的。
    if touched:
        log(f"  同步抓磅单（新增 {len(new_ids)} / 变更 {len(changed)}）…")
        if new_ids:
            _acc(tk.fetch_pound_for_orders(
                sso.gsc, [(rid, online[rid].get("BILLCODE") or rid) for rid in new_ids],
                with_images=True, log=log, scope="new",
                task_key="orders", owner=owner))
        if changed:
            _acc(tk.fetch_pound_for_orders(
                sso.gsc, [(rid, online[rid].get("BILLCODE") or rid) for rid, _o, _n in changed],
                with_images=True, log=log, scope="transition",
                task_key="orders", owner=owner))

    # 5. 补抓驾驶证照片：驾驶证用订单 ID 查，未取号/已取号订单也有，且不依赖质检 ID
    license_count = 0
    if need_license := _orders_without_license():
        log(f"  补抓驾驶证照片（{len(need_license)} 笔）…")
        for rid, bc in need_license:
            try:
                license_count += tk.fetch_license_photos(sso.gsc, rid, bc)
            except Exception as e:
                log(f"    {bc} 驾驶证照片抓取失败({e})")
            time.sleep(0.15)

    # 5b. 补抓「已入场」但本地仍缺磅单的进行中订单
    # 入场当轮抓的时候可能还没过磅（无质检ID），之后状态一直是「已入场」不再变化，
    # 不会触发第 4 步的变更抓取，所以每轮对这类订单重试，直到抓到磅单为止
    retry = [rid for rid, row in online.items()
             if rid not in touched and str(row.get("PREORDERSTATUS")) == "3"
             and not tk.has_pound(rid)]
    if retry:
        log(f"  补抓已入场但缺磅单的订单（{len(retry)} 笔）…")
        _acc(tk.fetch_pound_for_orders(
            sso.gsc, [(rid, online[rid].get("BILLCODE") or rid) for rid in retry],
            with_images=True, log=log, scope="new", task_key="orders", owner=owner))

    # 6. 补抓「移出进行中」订单的磅单（变成已完成，之前可能未抓磅单）
    removed_missing = [(rid, bill_codes.get(rid) or rid) for rid in removed
                       if not tk.has_pound(rid)]
    if removed_missing:
        log(f"  补抓移出进行中订单的磅单（{len(removed_missing)} 笔）…")
        _acc(tk.fetch_pound_for_orders(
            sso.gsc, removed_missing, with_images=True, log=log, scope="new",
            task_key="orders", owner=owner))

    return (f"线上 {len(online)} 条 | 变更 {len(changed)} | 新增 {len(new_ids)} | "
            f"移出 {len(removed)} | 磅单写入 {pound_ok} | 跳过 {skip_cnt} | 失败 {fail_cnt} "
            f"| 照片 {img_total} 张 | 驾驶证 {license_count} 张")


def run_fetch_completed(sso, log, owner=None):
    """增量抓取「已完成」磅单：只翻最新的若干页，遇到已抓过的就停，避免全量请求。

    线上 getListPage 按创建时间倒序返回，越往后越老。每批拉 3 页（BATCH_PAGES），
    若这批里没有任何缺磅单的订单，说明更老的都是已抓过的，停止翻页。
    """
    PAGE_SIZE = 100
    BATCH_PAGES = 3          # 每批拉 3 页
    MAX_PAGES = 50           # 安全上限，防止异常时无限翻页

    rows, new_ids, scanned_pages = [], [], 0
    stopped_early = False
    pages = iter_order_pages(sso.gsc, GROUPS["已完成"], PAGE_SIZE)
    while scanned_pages < MAX_PAGES:
        batch = list(islice(pages, min(BATCH_PAGES, MAX_PAGES - scanned_pages)))
        if not batch:
            break
        batch_rows = [r for page in batch for r in page]
        first = scanned_pages + 1
        scanned_pages += len(batch)
        rows.extend(batch_rows)

        # 同步这批订单到 orders 表，识别新增订单
        conn = sqlite3.connect(DB_PATH)
        try:
            init_orders_table(conn)
            before = {r[0] for r in conn.execute("SELECT id FROM orders WHERE group_name='已完成'")}
            save_orders(conn, "已完成", batch_rows)
        finally:
            conn.close()
        new_ids += [rid for r in batch_rows if (rid := r.get("ID") or r.get("BILLCODE")) not in before]

        # 这批里缺磅单的订单：有则继续翻页；没有说明更老的都是已抓过的，停止
        missing_now = [r for r in batch_rows if not tk.has_pound(r.get("ID") or r.get("BILLCODE"))]
        if missing_now:
            log(f"  第 {first}-{scanned_pages} 页发现 {len(missing_now)} 笔缺磅单，继续翻页…")
        else:
            log(f"  第 {first}-{scanned_pages} 页无缺磅单，停止翻页（已扫描 {scanned_pages} 页）")
            stopped_early = True
            break

    summary = f"扫描 {scanned_pages} 页 | 新增订单 {len(new_ids)}"
    missing = [(rid, r.get("BILLCODE") or rid) for r in rows
               if (rid := r.get("ID") or r.get("BILLCODE")) and not tk.has_pound(rid)]
    ok = skip = img_total = fail = 0
    if missing:
        log(f"  共发现 {len(missing)} 笔缺磅单的已完成订单，开始抓取…")
        res = tk.fetch_pound_for_orders(
            sso.gsc, missing, with_images=True, log=log, scope="new",
            task_key="completed", owner=owner)
        ok, skip, img_total, fail = res["ok"], res["skip"], res["photos"], res["failed"]
    else:
        summary += " | 无缺磅单订单" + (" | 提前停止" if stopped_early else "")

    # 重抓「已有磅单但仍未结算」的订单：
    # 过磅当刻抓到的是待质检空壳（结算重量/扣点为空），GSC 数小时后才写入结算数据，
    # 这类单已有磅单记录，not has_pound() 会永远跳过，导致结算字段一直停在旧值。
    # 每轮只抓仍未结算的（结算后自动退出列表），photos 有文件去重不会重复下载。
    unsettled = tk.unsettled_pound_orders()
    recheck = 0
    if unsettled:
        log(f"  重抓未结算磅单（{len(unsettled)} 笔）…")
        # scope=unsettled：只允许改写结算类列，毛皮净 / 车牌 / 照片一律不碰，
        # 避免「过磅当刻的空壳值」把跃迁时写入的结算数据冲掉。
        res = tk.fetch_pound_for_orders(
            sso.gsc, unsettled, with_images=True, log=log, scope="unsettled",
            task_key="completed", owner=owner)
        ok += res["ok"]
        skip += res["skip"]
        fail += res["failed"]
        img_total += res["photos"]
        recheck = len(unsettled) - len(tk.unsettled_pound_orders())

    return (f"{summary} | 磅单写入 {ok} | 跳过 {skip} | 失败 {fail} | 照片 {img_total} 张"
            + (f" | 重抓未结算 {len(unsettled)} 笔，其中已转结算 {recheck} 笔" if unsettled else "")
            + (" | 提前停止" if stopped_early else ""))


# ---------------------------------------------------------------------------
# 统一同步（S4）：一轮同时完成「进行中刷新」与「已完成磅单抓取」
# ---------------------------------------------------------------------------

UNSETTLED_LIMIT = 50             # 每轮最多重抓多少笔未结算单
EARLY_STOP_IDLE_BATCHES = 3      # 已完成扫描：连续多少批无新增/无缺口才停
COMPLETED_BATCH_PAGES = 3        # 已完成扫描：每批拉 3 页
COMPLETED_MAX_PAGES = 50
FULL_COMPLETED_PAGES = 10        # 全量执行：已完成固定翻满前 N 页（不早停）


def run_unified_sync(sso, log, owner=None, full=False):
    """五段式统一同步，一个任务覆盖原来的两个任务。

    ① 拉取  进行中全量 + 已完成按批扫描（带早停）
    ② 判定  与本地比对出 新增 / 状态变更 / 移出进行中
    ③ 分派  new→scope=new；changed 与 **移出进行中** →scope=transition
    ④ 兜底  本地已有磅单但未结算的 → scope=unsettled（受 limit 与账龄约束）
    ⑤ 回执  写 sync_receipt；跳过与失败单列，不并入成功

    ③ 是这次整合的关键：旧实现里「移出进行中」的订单只补缺磅单的，
    已有磅单但结算字段为空的一律不碰，全靠另一个任务兜底，而那个任务
    又会提前停止——「状态变了但磅单没更新」就是这么来的。

    full=True 为「全量执行」：已完成固定翻满前 FULL_COMPLETED_PAGES 页、
    不早停，用于一次性补全历史已完成数据（进行中仍是全量）。
    """
    t0 = time.time()
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    st = {"ok": 0, "skip": 0, "fail": 0, "photos": 0, "written": 0}

    def acc(res):
        st["ok"] += res["ok"]
        st["skip"] += res["skip"]
        st["fail"] += res["failed"]
        st["photos"] += res["photos"]
        st["written"] += res["written"]

    # ---- ① 拉取进行中（全量） ----
    online = _online_by_id(fetch_all_orders(sso.gsc, IN_PROGRESS_STATUS))

    # ---- ② 判定 ----
    conn = sqlite3.connect(DB_PATH)
    try:
        local = {}
        for rid, raw, bc in conn.execute(
                "SELECT id, raw_json, bill_code FROM orders WHERE group_name='进行中'"):
            try:
                local[rid] = (json.loads(raw).get("PREORDERSTATUS"), bc)
            except (TypeError, ValueError):
                local[rid] = (None, bc)
        all_codes = dict(conn.execute("SELECT id, bill_code FROM orders"))
    finally:
        conn.close()

    changed = [(rid, old, online[rid].get("PREORDERSTATUS"))
               for rid, (old, _bc) in local.items()
               if rid in online and str(old) != str(online[rid].get("PREORDERSTATUS"))]
    new_ids = [rid for rid in online if rid not in local]
    removed = [rid for rid in local if rid not in online]

    for rid in new_ids:
        row = online[rid]
        upsert_order(row)
        append_status_event(rid, row.get("BILLCODE"), None, row.get("PREORDERSTATUS"),
                            "sync", "resync_pound")
    for rid, old, new in changed:
        row = online[rid]
        upsert_order(row)
        log(f"  状态变更 {row.get('BILLCODE')}（{old}→{new}）")
        append_status_event(rid, row.get("BILLCODE"), old, new, "sync", "resync_pound")
    # 「移出进行中」未必是变已完成，也可能是被删除（线上彻底查不到）。
    # 先按单号回查线上，存在 → 已完成/作废（刷新）；查不到 → 标记已删除并隐藏。
    removed_rows = fetch_orders_by_billcodes(
        sso.gsc, [all_codes.get(rid) or rid for rid in removed])
    removed_active = []
    for rid in removed:
        bc = all_codes.get(rid) or rid
        row = removed_rows.get(bc)
        if row:
            upsert_order(row)  # 按新状态归组 + 刷新 raw_json
            removed_active.append(rid)
            log(f"  移出进行中 {bc}（转 {row.get('PREORDERSTATUS') or '已完成'}，刷新磅单）")
            append_status_event(rid, bc, local[rid][0],
                                row.get("PREORDERSTATUS"), "sync", "resync_pound")
        else:
            # 线上查不到：已删除，隐藏不再展示。group_name 留在已完成，仅打 deleted 标记。
            mark_order_deleted(rid)
            log(f"  移出进行中 {bc}（线上已删除，隐藏）")
            append_status_event(rid, bc, local[rid][0], "deleted", "sync", "resync_pound")

    # ---- ③ 分派抓取 ----
    if new_ids:
        log(f"  新增订单抓磅单（{len(new_ids)} 笔）…")
        acc(tk.fetch_pound_for_orders(
            sso.gsc, [(rid, online[rid].get("BILLCODE") or rid) for rid in new_ids],
            with_images=True, log=log, scope="new", task_key="sync", owner=owner))
    if changed:
        log(f"  状态变更抓磅单（{len(changed)} 笔）…")
        acc(tk.fetch_pound_for_orders(
            sso.gsc, [(rid, online[rid].get("BILLCODE") or rid) for rid, _o, _n in changed],
            with_images=True, log=log, scope="transition", task_key="sync", owner=owner))
    if removed_active:
        log(f"  移出进行中抓磅单（{len(removed_active)} 笔，含已有磅单但结算为空的）…")
        acc(tk.fetch_pound_for_orders(
            sso.gsc, [(rid, all_codes.get(rid) or rid) for rid in removed_active],
            with_images=True, log=log, scope="transition", task_key="sync", owner=owner))

    # ---- ④ 已完成：按批扫描，连续 N 批既无新增也无缺口才停 ----
    # 全量执行（full）时不早停，固定翻满前 FULL_COMPLETED_PAGES 页。
    pages = iter_order_pages(sso.gsc, GROUPS["已完成"], 100)
    scanned = idle = 0
    stopped_early = False
    completed_rows, new_completed = [], []
    max_pages = FULL_COMPLETED_PAGES if full else COMPLETED_MAX_PAGES
    batch_size = 1 if full else COMPLETED_BATCH_PAGES
    while scanned < max_pages:
        batch = list(islice(pages, batch_size))
        if not batch:
            break
        batch_rows = [r for page in batch for r in page]
        first = scanned + 1
        scanned += len(batch)
        completed_rows.extend(batch_rows)
        conn = sqlite3.connect(DB_PATH)
        try:
            init_orders_table(conn)
            before = {r[0] for r in conn.execute(
                "SELECT id FROM orders WHERE group_name='已完成'")}
            save_orders(conn, "已完成", batch_rows)
        finally:
            conn.close()
        fresh = []
        for r in batch_rows:
            rid = r.get("ID") or r.get("BILLCODE")
            if rid and rid not in before:
                fresh.append(rid)
        new_completed += fresh
        lacking = [r for r in batch_rows
                   if not tk.has_pound(r.get("ID") or r.get("BILLCODE") or "")]
        if full:
            # 全量执行：逐页推进，不因无新增/无缺口提前停止
            log(f"  已完成 第 {scanned} 页：新增 {len(fresh)} / 缺磅单 {len(lacking)}")
            continue
        if fresh or lacking:
            idle = 0
            log(f"  已完成 第 {first}-{scanned} 页：新增 {len(fresh)} / 缺磅单 {len(lacking)}，继续")
        else:
            idle += 1
            log(f"  已完成 第 {first}-{scanned} 页：无新增无缺口"
                f"（连续 {idle}/{EARLY_STOP_IDLE_BATCHES}）")
            if idle >= EARLY_STOP_IDLE_BATCHES:
                stopped_early = True
                break

    missing = [(rid, r.get("BILLCODE") or rid) for r in completed_rows
               if (rid := (r.get("ID") or r.get("BILLCODE"))) and not tk.has_pound(rid)]
    if missing:
        log(f"  已完成缺磅单抓取（{len(missing)} 笔）…")
        acc(tk.fetch_pound_for_orders(
            sso.gsc, missing, with_images=True, log=log, scope="new",
            task_key="sync", owner=owner))

    # ---- ⑤ 兜底：本地已有磅单但仍未结算 ----
    unsettled = tk.unsettled_pound_orders(limit=UNSETTLED_LIMIT)
    recheck = 0
    if unsettled:
        log(f"  重抓未结算磅单（{len(unsettled)} 笔，上限 {UNSETTLED_LIMIT}）…")
        acc(tk.fetch_pound_for_orders(
            sso.gsc, unsettled, with_images=True, log=log, scope="unsettled",
            task_key="sync", owner=owner))
        recheck = len(unsettled) - len(tk.unsettled_pound_orders(limit=UNSETTLED_LIMIT))

    # 驾驶证照片（用订单 ID 查，不依赖质检 ID）
    license_count = 0
    try:
        need_license = _orders_without_license()
    except Exception:
        need_license = []
    if need_license:
        log(f"  补抓驾驶证照片（{len(need_license)} 笔）…")
        for rid, bc in need_license:
            try:
                license_count += tk.fetch_license_photos(sso.gsc, rid, bc)
            except Exception:
                pass
            time.sleep(0.15)

    # ---- ⑥ 回执 ----
    dur = int(time.time() - t0)
    summary = (f"进行中 {len(online)} 条（新增 {len(new_ids)} / 变更 {len(changed)} / "
               f"移出 {len(removed)}，其中删除 {len(removed) - len(removed_active)}）"
               f" | 已完成扫描 {scanned} 页（新增 {len(new_completed)}"
               f"{'，提前停止' if stopped_early else ''}"
               f"{'，全量' if full else ''}）"
               f" | 磅单写入 {st['written']} | 跳过 {st['skip']} | 失败 {st['fail']}"
               f" | 照片 {st['photos']} 张 | 驾驶证 {license_count} 张"
               f" | 未结算重抓 {len(unsettled)}（转结算 {recheck}）| 用时 {dur}s")
    try:
        save_receipt(run_id, "sync", summary,
                     new_cnt=len(new_ids) + len(new_completed),
                     upd_cnt=len(changed) + len(removed),
                     skip_cnt=st["skip"], pound_written=st["written"],
                     img_updated=st["photos"], settled_cnt=recheck,
                     unsettled_left=len(tk.unsettled_pound_orders(limit=UNSETTLED_LIMIT)),
                     failed_cnt=st["fail"], duration_s=dur)
    except Exception as e:
        log(f"  回执写入失败：{e}")
    return summary


def run_full_sync(sso, log, owner=None):
    """全量执行：进行中全量 + 已完成固定翻前 FULL_COMPLETED_PAGES 页（不早停）。

    供「全量执行」按钮一次性补全历史已完成数据用，不参与 cron 调度。
    """
    return run_unified_sync(sso, log, owner, full=True)


TASKS = {
    "sync": TaskRunner(
        "sync", "统一同步",
        "一轮同时完成「进行中订单刷新」与「已完成磅单抓取」：拉进行中全量比对状态，"
        "新增/变更/**移出进行中**的订单统一刷新磅单与照片，再按批扫描已完成（连续 3 批无变化才停），"
        "最后重抓本地已有磅单但未结算的订单（受每轮上限与账龄约束）；三条路径共用幂等写入口，"
        "跨进程单写锁保护，跳过与失败分开计数并留痕",
        "0 8-23 * * *", run_unified_sync, full_run_fn=run_full_sync),
    "orders": TaskRunner(
        "orders", "进行中订单刷新（已并入统一同步）",
        "旧入口，已并入「统一同步」。保留仅为兼容与回滚，启动会被拒绝；"
        "cron 与运行开关升级时自动迁移到 sync",
        "0 8-23 * * *", run_refresh_orders, deprecated=True),
    "completed": TaskRunner(
        "completed", "已完成磅单抓取（已并入统一同步）",
        "旧入口，已并入「统一同步」。保留仅为兼容与回滚，启动会被拒绝",
        "1 8-22 * * *", run_fetch_completed, deprecated=True),
}
