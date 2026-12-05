# -*- coding: utf-8 -*-
"""差旅报销 Mock 状态机（境内差旅报销，不含采购/供应商付款/接待/境外差旅）。

范围：本地演示。不写真实系统、不发银行指令、无登录鉴权。

七环节与决定的对应（来自需求表）：
    环节            动作                                  留痕                  做决定的人                        决定什么
    1 出差申请      员工填任务/地点/时间/预计费用/拟承担项目  获批申请              部门负责人                      这次行程及预计支出是否获准
    2 员工提交      交费用明细/票据/住宿明细/工作确认/供餐声明 申请与附件            员工                            提交哪些材料；临时填写项目不能当最终归属
    3 财务初检      核票据/标准/重复报销/项目信息             已核/仍缺             财务审核员 唐映秋               缺件退回；超标核减或例外；承担不清转确认
    4 项目确认      单项目负责人确认；联合项目需双方          项目/金额比例/意见     项目负责人 贺衡/傅景/邵宁        哪些费用记入哪个项目
    5 财务审核      结合项目意见核预算/费用/材料              可审批版本与核定金额   财务审核员 唐映秋               金额核对完成；未决事项明确处理人和缺口
    6 正式批准      部门负责人；>5000 追加；例外按权限        与版本金额对应的批准   部门负责人；>5000 由财务负责人顾明岚 当前版本和金额是否获准
    7 付款归档      核批准与收款信息/编清单/按批次发送        回执与归档            出纳 叶书                      是否发起并取得成功回执

关键边界：
  - 项目确认 ≠ 部门批准：同一人也要分开做两次（C001 的贺衡）。
  - FINANCE_PASSED（金额核对完成）≠ 整单审核通过：C003 calculated 已算、approved_amount 仍为 null。
  - 批准 ≠ 到账：付款批次周二/周五 15:00 发起、13:00 截单（C007）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from enum import Enum


# ---------------------------------------------------------------------------
# 状态语义：申报 / 核定 / 批准 / 支付 / 付款候选 / 暂停，不能用一个"已完成"概括
# ---------------------------------------------------------------------------
class Status(str, Enum):
    DRAFT = "draft"                      # 申报（未提交）
    SUBMITTED = "submitted"              # 已提交待财务初检
    RETURNED = "returned"                # 退回补件（材料返回）
    HELD = "held"                        # 未决挂起（重复票据待核实 / 例外未选 / 无代理）
    PENDING_PROJECT = "pending_project"  # 待项目确认（决定未形成，非退回）
    PENDING_FINANCE = "pending_finance"  # 项目已确认，待财务审核出可审批版本
    PENDING_APPROVAL = "pending_approval"  # 待正式批准
    PENDING_ADDITIONAL = "pending_additional"  # 待财务负责人追加批准（>5000）
    APPROVED = "approved"                # 已批准，付款候选（等批次）
    SUSPENDED = "suspended"              # 付款暂停（批准后更正等）
    PAID = "paid"                        # 已支付（成功回执）


class TransitionError(Exception):
    """actorMatches 或状态前置不满足时抛出。"""


# ---------------------------------------------------------------------------
# 身份：批准权来自组织授权，不来自模型。用 capability 做 actorMatches。
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Actor:
    name: str
    capabilities: frozenset[str]

    def matches(self, capability: str) -> bool:
        return capability in self.capabilities


ACTORS: dict[str, Actor] = {
    "员工": Actor("员工", frozenset({"submit"})),
    "唐映秋": Actor("唐映秋", frozenset({"finance_audit"})),
    "顾明岚": Actor("顾明岚", frozenset({"finance_head", "additional_approve"})),
    "贺衡": Actor("贺衡", frozenset({"project_owner:P101", "dept_approve:算法研究部"})),
    "傅景": Actor("傅景", frozenset({"project_owner:P102", "dept_approve:系统验证部"})),
    "邵宁": Actor("邵宁", frozenset({"project_owner:P103", "dept_approve:项目工程部"})),
    "叶书": Actor("叶书", frozenset({"cashier"})),
}


# ---------------------------------------------------------------------------
# 付款批次：周二/周五 15:00 发起，13:00 截止
# ---------------------------------------------------------------------------
BATCH_WEEKDAYS = (1, 4)   # Monday=0 -> 周二=1, 周五=4
BATCH_CUTOFF = time(13, 0)
BATCH_SEND = time(15, 0)


def next_batch(approved_at: datetime) -> datetime:
    """给出该批准时刻赶上的最近一个付款批次发起时刻；错过截单则排下一批。"""
    day = approved_at.date()
    for offset in range(14):
        candidate = day + timedelta(days=offset)
        if candidate.weekday() not in BATCH_WEEKDAYS:
            continue
        cutoff = datetime.combine(candidate, BATCH_CUTOFF)
        if approved_at <= cutoff:
            return datetime.combine(candidate, BATCH_SEND)
    raise RuntimeError("14 天内找不到付款批次")


# ---------------------------------------------------------------------------
# 单据
# ---------------------------------------------------------------------------
@dataclass
class Claim:
    id: str
    amount_cents: int
    projects: tuple[str, ...]            # 单项目一个；联合项目多个（需双方确认）
    department: str
    employee: str = "员工"
    trip_approved: bool = True           # 环节1：部门负责人已批准行程及预计支出

    # 材料（环节2）
    has_tickets: bool = True
    has_lodging_detail: bool = True
    has_work_confirm: bool = True
    has_meal_declaration: bool = True
    duplicate_ticket: bool = False
    over_standard: bool = False
    exception_chosen: bool = False

    # 环节3/4
    calculated_cents: int | None = None   # 财务核对金额（FINANCE_PASSED）
    missing_items: list[str] = field(default_factory=list)
    hold_reason: str | None = None
    project_confirmations: dict[str, tuple[str, str]] = field(default_factory=dict)  # project -> (actor, note)

    # 环节5/6
    approved_amount_cents: int | None = None
    approvals: list[dict] = field(default_factory=list)
    additional_approval: dict | None = None

    # 环节7
    payment_batch: datetime | None = None
    paid_at: datetime | None = None
    suspension_reason: str | None = None

    status: Status = Status.DRAFT
    history: list[str] = field(default_factory=list)


class ReimbursementSM:
    """把七环节落成可执行的转移；每次转移都校验身份与前置状态。"""

    def __init__(self, claim: Claim):
        self.c = claim

    # ---- 内部校验 ---------------------------------------------------------
    def _need_status(self, *allowed: Status) -> None:
        if self.c.status not in allowed:
            got = self.c.status.value
            want = "/".join(s.value for s in allowed)
            raise TransitionError(f"{self.c.id}: 当前状态 {got}，期望 {want}")

    def _need_actor(self, actor: Actor, capability: str) -> None:
        if not actor.matches(capability):
            raise TransitionError(
                f"{self.c.id}: {actor.name} 不具备 {capability}，actorMatches 失败"
            )

    def _log(self, action: str, actor: Actor, at: datetime, detail: str = "") -> None:
        self.c.history.append(
            f"{at:%m-%d %H:%M} | {action} | {actor.name} | {detail} | → {self.c.status.value}"
        )

    # ---- 环节1/2：出差申请 + 员工提交 --------------------------------------
    def submit(self, actor: Actor, at: datetime) -> None:
        """环节2：员工提交材料。环节1 的行程批准作为前置条件校验。"""
        self._need_actor(actor, "submit")
        self._need_status(Status.DRAFT)
        if not self.c.trip_approved:
            raise TransitionError(f"{self.c.id}: 行程未获部门负责人批准，不能提交报销")
        self.c.status = Status.SUBMITTED
        self._log("员工提交（申请与附件）", actor, at, "票据/住宿明细/工作确认/供餐声明")

    def resubmit(self, actor: Actor, at: datetime, **fixes: bool) -> None:
        """退回后补件重交：临时填写的项目不能当最终归属，仍需环节4确认。"""
        self._need_actor(actor, "submit")
        self._need_status(Status.RETURNED)
        for key, value in fixes.items():
            setattr(self.c, key, value)
        self.c.missing_items = []
        self.c.hold_reason = None
        self.c.status = Status.SUBMITTED
        self._log("补件重交", actor, at, f"补齐 {list(fixes)}")

    # ---- 环节3：财务初检 ---------------------------------------------------
    def finance_initial_check(self, actor: Actor, at: datetime) -> None:
        """核票据/标准/重复报销/项目信息。缺件退回；超标转例外；承担不清转确认。"""
        self._need_actor(actor, "finance_audit")
        self._need_status(Status.SUBMITTED)

        missing = []
        if not self.c.has_tickets:
            missing.append("票据")
        if not self.c.has_lodging_detail:
            missing.append("住宿明细")
        if not self.c.has_work_confirm:
            missing.append("工作确认")
        if not self.c.has_meal_declaration:
            missing.append("供餐声明")
        self.c.missing_items = missing

        if missing:
            self.c.status = Status.RETURNED
            self._log("财务初检", actor, at, f"缺件退回：{'、'.join(missing)}")
            return
        if self.c.duplicate_ticket:
            self.c.status = Status.HELD
            self.c.hold_reason = "重复票据待核实"
            self._log("财务初检", actor, at, "有效控制触发：重复票据待核实")
            return
        if self.c.over_standard and not self.c.exception_chosen:
            self.c.status = Status.HELD
            self.c.hold_reason = "标准调整/例外未选"
            self._log("财务初检", actor, at, "超标且例外路径未选")
            return

        # 金额核对完成（FINANCE_PASSED）——不等于整单审核通过
        self.c.calculated_cents = self.c.amount_cents
        confirmed = all(p in self.c.project_confirmations for p in self.c.projects)
        self.c.status = Status.PENDING_FINANCE if confirmed else Status.PENDING_PROJECT
        self._log(
            "财务初检", actor, at,
            f"金额核对完成 calculated={self.c.calculated_cents}；"
            f"approved_amount={self.c.approved_amount_cents}；承担{'已清' if confirmed else '不清→转项目确认'}",
        )

    # ---- 环节4：项目确认 ---------------------------------------------------
    def confirm_project(self, actor: Actor, at: datetime, project: str, note: str) -> None:
        """单项目负责人确认；联合项目需双方。员工和财务不能自定比例。"""
        self._need_status(Status.PENDING_PROJECT)
        self._need_actor(actor, f"project_owner:{project}")
        if project not in self.c.projects:
            raise TransitionError(f"{self.c.id}: {project} 不在本单项目列表")

        self.c.project_confirmations[project] = (actor.name, note)
        confirmed = all(p in self.c.project_confirmations for p in self.c.projects)
        if confirmed:
            self.c.status = Status.PENDING_FINANCE
        self._log(
            "项目确认", actor, at,
            f"{project} 承担确认：{note}；"
            f"{'双方齐备' if confirmed else f'仍缺 {[p for p in self.c.projects if p not in self.c.project_confirmations]}'}",
        )

    # ---- 环节5：财务审核 ---------------------------------------------------
    def finance_review(self, actor: Actor, at: datetime) -> None:
        """结合项目意见核预算/费用/材料，产出可审批版本与核定金额。"""
        self._need_actor(actor, "finance_audit")
        self._need_status(Status.PENDING_FINANCE)
        self.c.approved_amount_cents = self.c.calculated_cents
        self.c.status = Status.PENDING_APPROVAL
        self._log(
            "财务审核", actor, at,
            f"可审批版本已生成 approved_amount={self.c.approved_amount_cents}；未决事项无",
        )

    # ---- 环节6：正式批准 ---------------------------------------------------
    def approve(self, actor: Actor, at: datetime) -> None:
        """有权负责人批准当前版本和金额；>5000 由财务负责人追加。代理须先有效授权。"""
        self._need_status(Status.PENDING_APPROVAL)
        self._need_actor(actor, f"dept_approve:{self.c.department}")
        self.c.approvals.append({
            "actor": actor.name, "at": at,
            "amount_cents": self.c.approved_amount_cents,
        })
        if self.c.approved_amount_cents and self.c.approved_amount_cents > 500_000:
            self.c.status = Status.PENDING_ADDITIONAL
            self._log("部门批准", actor, at, "总额>5000，转财务负责人追加审批")
        else:
            self.c.payment_batch = next_batch(at)
            self.c.status = Status.APPROVED
            self._log("部门批准", actor, at, f"批准通过，付款候选批次 {self.c.payment_batch:%m-%d %H:%M}")

    def additional_approve(self, actor: Actor, at: datetime) -> None:
        self._need_status(Status.PENDING_ADDITIONAL)
        self._need_actor(actor, "additional_approve")
        self.c.additional_approval = {"actor": actor.name, "at": at}
        self.c.payment_batch = next_batch(at)
        self.c.status = Status.APPROVED
        self._log("追加批准", actor, at, f">5000 追加通过，付款候选批次 {self.c.payment_batch:%m-%d %H:%M}")

    # ---- 环节7：付款归档 ---------------------------------------------------
    def pay(self, actor: Actor, at: datetime) -> None:
        """核有效批准/收款人/版本，按批次发送；错过批次排下一批。"""
        self._need_actor(actor, "cashier")
        self._need_status(Status.APPROVED)
        if self.c.suspension_reason:
            raise TransitionError(f"{self.c.id}: 付款已暂停：{self.c.suspension_reason}")
        if at < self.c.payment_batch:
            self._log("付款检查", actor, at, f"未到批次 {self.c.payment_batch:%m-%d %H:%M}，继续排队")
            return
        self.c.paid_at = at
        self.c.status = Status.PAID
        self._log("付款归档", actor, at, "成功回执，归档完成")

    # ---- 批准后更正：付款暂停 ---------------------------------------------
    def correct(self, actor: Actor, at: datetime, new_amount_cents: int, reason: str) -> None:
        """C009：批准后金额更正，旧批准不再匹配新版本，付款暂停。"""
        self._need_status(Status.APPROVED, Status.SUSPENDED)
        self.c.amount_cents = new_amount_cents
        self.c.calculated_cents = new_amount_cents
        self.c.approved_amount_cents = None
        self.c.suspension_reason = reason
        self.c.payment_batch = None
        self.c.status = Status.SUSPENDED
        self._log("更正", actor, at, f"旧批准失效，金额改 {new_amount_cents}，付款暂停：{reason}")


# ---------------------------------------------------------------------------
# 演示：十笔分支地图全部跑通
# ---------------------------------------------------------------------------
def T(day: int, hour: int, minute: int = 0) -> datetime:
    """构造 2026 年 9 月某日的时刻，便于对照案例日期。"""
    return datetime(2026, 9, day, hour, minute)


def run_cases() -> list[tuple[str, Status, str]]:
    results: list[tuple[str, Status, str]] = []
    A = ACTORS

    # C001 560 正常短途；贺衡同日先确认承担，次日再以部门负责人批准
    c = Claim("C001", 56_000, ("P101",), "算法研究部")
    s = ReimbursementSM(c)
    s.submit(A["员工"], T(10, 9))
    s.finance_initial_check(A["唐映秋"], T(10, 12))
    s.confirm_project(A["贺衡"], T(10, 13), "P101", "560元记入P101")
    s.finance_review(A["唐映秋"], T(10, 14))
    s.approve(A["贺衡"], T(11, 10))
    s.pay(A["叶书"], T(11, 15))
    assert c.status == Status.PAID and c.paid_at == T(11, 15)
    assert c.approvals[0]["actor"] == "贺衡" and c.project_confirmations["P101"][0] == "贺衡"
    results.append((c.id, c.status, "低金额正常；确认与批准两次分开做"))

    # C010 8450 高金额正常，触发追加审批
    c = Claim("C010", 845_000, ("P101",), "算法研究部")
    s = ReimbursementSM(c)
    s.submit(A["员工"], T(10, 9))
    s.finance_initial_check(A["唐映秋"], T(10, 11))
    s.confirm_project(A["贺衡"], T(10, 13), "P101", "南京长驻场记入P101")
    s.finance_review(A["唐映秋"], T(10, 15))
    s.approve(A["贺衡"], T(11, 10, 0))
    assert c.status == Status.PENDING_ADDITIONAL
    s.additional_approve(A["顾明岚"], T(11, 10, 10))
    s.pay(A["叶书"], T(11, 15, 10))
    assert c.status == Status.PAID and c.additional_approval["actor"] == "顾明岚"
    results.append((c.id, c.status, "步骤多≠问题多；>5000 追加"))

    # C002 1906 退回补住宿明细
    c = Claim("C002", 190_600, ("P101",), "算法研究部", has_lodging_detail=False)
    s = ReimbursementSM(c)
    s.submit(A["员工"], T(10, 9))
    s.finance_initial_check(A["唐映秋"], T(10, 11))
    assert c.status == Status.RETURNED and c.missing_items == ["住宿明细"]
    results.append((c.id, c.status, "缺件退回，通知不清"))

    # C003 4330 联合项目承担待确认；金额已核对但无正式退回
    c = Claim("C003", 433_000, ("P101", "P102"), "算法研究部")
    s = ReimbursementSM(c)
    s.submit(A["员工"], T(10, 9))
    s.finance_initial_check(A["唐映秋"], T(10, 12))
    assert c.calculated_cents == 433_000 and c.approved_amount_cents is None
    assert c.status == Status.PENDING_PROJECT
    s.confirm_project(A["贺衡"], T(10, 13), "P101", "P101承担一半")
    assert c.status == Status.PENDING_PROJECT  # 缺傅景，意见不齐则等待
    results.append((c.id, c.status, "联合项目双方确认；非退回，是决定未形成"))

    # C004 2294 重复票据待核实（有效控制触发）
    c = Claim("C004", 229_400, ("P101",), "算法研究部", duplicate_ticket=True)
    s = ReimbursementSM(c)
    s.submit(A["员工"], T(10, 9))
    s.finance_initial_check(A["唐映秋"], T(10, 11))
    assert c.status == Status.HELD and c.hold_reason == "重复票据待核实"
    results.append((c.id, c.status, "有效控制触发"))

    # C005 2386 标准调整/例外未选
    c = Claim("C005", 238_600, ("P101",), "算法研究部", over_standard=True, exception_chosen=False)
    s = ReimbursementSM(c)
    s.submit(A["员工"], T(10, 9))
    s.finance_initial_check(A["唐映秋"], T(10, 11))
    assert c.status == Status.HELD and c.hold_reason == "标准调整/例外未选"
    results.append((c.id, c.status, "规则理解+核算"))

    # C006 3260 部门审批待处理：负责人外出无代理，越权者不能代批
    c = Claim("C006", 326_000, ("P103",), "项目工程部")
    s = ReimbursementSM(c)
    s.submit(A["员工"], T(10, 9))
    s.finance_initial_check(A["唐映秋"], T(10, 11))
    s.confirm_project(A["邵宁"], T(10, 13), "P103", "P103承担")
    s.finance_review(A["唐映秋"], T(10, 15))
    assert c.status == Status.PENDING_APPROVAL
    try:
        s.approve(A["贺衡"], T(11, 9))  # 贺衡不是项目工程部负责人
    except TransitionError:
        pass
    else:
        raise AssertionError("C006: 越权代批未被拦截")
    assert c.status == Status.PENDING_APPROVAL
    results.append((c.id, c.status, "负责人外出无代理，批准权不越权"))

    # C007 980 已批准但错过截单，排下一批
    c = Claim("C007", 98_000, ("P103",), "项目工程部")
    s = ReimbursementSM(c)
    s.submit(A["员工"], T(10, 9))
    s.finance_initial_check(A["唐映秋"], T(10, 11))
    s.confirm_project(A["邵宁"], T(10, 13), "P103", "P103承担")
    s.finance_review(A["唐映秋"], T(10, 15))
    s.approve(A["邵宁"], T(11, 16))  # 16:00 > 13:00 截单
    assert c.status == Status.APPROVED and c.payment_batch > T(11, 16)
    s.pay(A["叶书"], T(11, 16, 30))
    assert c.status == Status.APPROVED and c.paid_at is None
    results.append((c.id, c.status, f"非材料/金额问题，排下一批 {c.payment_batch:%m-%d %H:%M}"))

    # C008 2760 补件后正常排队
    c = Claim("C008", 276_000, ("P102",), "系统验证部", has_lodging_detail=False)
    s = ReimbursementSM(c)
    s.submit(A["员工"], T(10, 9))
    s.finance_initial_check(A["唐映秋"], T(10, 10))
    assert c.status == Status.RETURNED
    s.resubmit(A["员工"], T(10, 14), has_lodging_detail=True)
    s.finance_initial_check(A["唐映秋"], T(10, 15))
    s.confirm_project(A["傅景"], T(10, 16), "P102", "P102承担")
    s.finance_review(A["唐映秋"], T(10, 17))
    s.approve(A["傅景"], T(11, 10))
    assert c.status == Status.APPROVED
    results.append((c.id, c.status, "补件后正常待复核，合理排队"))

    # C009 3908→3508 批准后更正，付款暂停
    c = Claim("C009", 390_800, ("P101",), "算法研究部")
    s = ReimbursementSM(c)
    s.submit(A["员工"], T(10, 9))
    s.finance_initial_check(A["唐映秋"], T(10, 11))
    s.confirm_project(A["贺衡"], T(10, 13), "P101", "P101承担")
    s.finance_review(A["唐映秋"], T(10, 15))
    s.approve(A["贺衡"], T(11, 10))
    assert c.status == Status.APPROVED
    s.correct(A["唐映秋"], T(11, 11), 350_800, "成果遗漏，金额更正待确认")
    assert c.status == Status.SUSPENDED and c.approved_amount_cents is None
    try:
        s.pay(A["叶书"], T(11, 15))
    except TransitionError:
        pass
    else:
        raise AssertionError("C009: 暂停后仍被付款")
    results.append((c.id, c.status, "旧批准，更正待确认，付款暂停"))

    return results


def main() -> None:
    results = run_cases()
    print("差旅报销 Mock 状态机 — 十笔分支跑通结果")
    print("=" * 72)
    print(f"{'单据':<6}{'金额(元)':>10}  {'终态':<20}说明")
    print("-" * 72)
    # 金额按案例顺序打印（与 run_cases 顺序一致）
    amounts = [560, 8450, 1906, 4330, 2294, 2386, 3260, 980, 2760, 3508]
    for (cid, status, note), amount in zip(results, amounts):
        print(f"{cid:<6}{amount:>10}  {status.value:<20}{note}")
    print("-" * 72)
    assert len(results) == 10
    assert all(s is not None for _, s, _ in results)
    print(f"全部 {len(results)} 笔跑通，无越权、无状态错位。")


if __name__ == "__main__":
    main()
