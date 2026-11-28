from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    text,
)
from sqlalchemy.orm import DeclarativeBase, relationship

from .config import settings


class Base(DeclarativeBase):
    pass


class SimClock(Base):
    __tablename__ = "sim_clock"
    id = Column(Integer, primary_key=True)
    now = Column(Integer, nullable=False, default=0)  # 模拟秒，自模拟纪元起


class Dish(Base):
    """虚构菜单。可售份数 = daily_total - reserved - consumed。"""

    __tablename__ = "menu_dishes"

    code = Column(String(16), primary_key=True)
    name = Column(String(64), nullable=False)
    station = Column(String(16), nullable=False)  # HOT/STM/CLD/STD
    cook_seconds = Column(Integer, nullable=False)
    max_wait_seconds = Column(Integer, nullable=False)  # 做好后允许等待，超出转处置
    daily_total = Column(Integer, nullable=False)
    reserved = Column(Integer, nullable=False, default=0)
    consumed = Column(Integer, nullable=False, default=0)
    price = Column(Integer, nullable=False)
    spec_options = Column(Text, nullable=False)  # JSON: {"辣度": [...], "份量": [...]}


class Staff(Base):
    __tablename__ = "staff"

    id = Column(Integer, primary_key=True)
    username = Column(String(32), unique=True, nullable=False)
    password = Column(String(64), nullable=False)
    name = Column(String(32), nullable=False)
    role = Column(String(16), nullable=False)  # chef / runner / manager
    station = Column(String(16), nullable=True)  # 厨师所属工位


class DiningSession(Base):
    """桌次：标识一次实际用餐，不复用永久桌号。"""

    __tablename__ = "dining_sessions"

    id = Column(Integer, primary_key=True)
    code = Column(String(16), unique=True, nullable=False)  # 稳定桌次号，如 T-1001
    physical_table_no = Column(String(16), nullable=False)  # 物理桌号仅作记录
    status = Column(String(16), nullable=False, default="active")  # active/ended
    next_line_no = Column(Integer, nullable=False, default=1)
    created_at = Column(Integer, nullable=False)
    ended_at = Column(Integer, nullable=True)


class OrderRound(Base):
    """一轮：顾客一次确认生成一轮。"""

    __tablename__ = "order_rounds"
    __table_args__ = (UniqueConstraint("session_id", "round_no"),)

    id = Column(Integer, primary_key=True)
    session_id = Column(Integer, ForeignKey("dining_sessions.id"), nullable=False)
    round_no = Column(Integer, nullable=False)
    dispatch_policy = Column(String(16), nullable=False, default="batch")  # batch/immediate
    status = Column(String(16), nullable=False, default="open")  # open/ended
    created_at = Column(Integer, nullable=False)
    ended_at = Column(Integer, nullable=True)


class OrderLine(Base):
    """点单行：稳定行号 + 菜品/规格快照。"""

    __tablename__ = "order_lines"
    __table_args__ = (UniqueConstraint("session_id", "line_no"),)

    id = Column(Integer, primary_key=True)
    session_id = Column(Integer, ForeignKey("dining_sessions.id"), nullable=False)
    round_id = Column(Integer, ForeignKey("order_rounds.id"), nullable=False)
    line_no = Column(Integer, nullable=False)  # 桌次内稳定编号，撤单后不复用
    dish_code = Column(String(16), nullable=False)
    dish_name_snapshot = Column(String(64), nullable=False)
    spec_snapshot = Column(Text, nullable=False)  # JSON 快照
    spec_text = Column(String(128), nullable=False)
    unit_price = Column(Integer, nullable=False)
    qty = Column(Integer, nullable=False)  # 当前有效份数（改单减少后更新）
    original_qty = Column(Integer, nullable=False)
    remark = Column(String(256), nullable=False, default="")
    status = Column(String(24), nullable=False, default="draft")
    # draft / active / fully_served / cancelled
    created_at = Column(Integer, nullable=False)


class WorkItem(Base):
    """厨房工作项，一份一行；仅顾客确认后生成。"""

    __tablename__ = "work_items"

    id = Column(Integer, primary_key=True)
    code = Column(String(24), unique=True, nullable=False)  # 稳定编号 WI-{line_no}-{seq}
    line_id = Column(Integer, ForeignKey("order_lines.id"), nullable=False)
    session_id = Column(Integer, ForeignKey("dining_sessions.id"), nullable=False)
    round_id = Column(Integer, ForeignKey("order_rounds.id"), nullable=False)
    station = Column(String(16), nullable=False)
    seq = Column(Integer, nullable=False)  # 该行内第几份
    # queued 待开做 / cooking 制作中 / ready 做好待传 / serving 传菜员已接手
    # / served 到桌 / cancelled 未开做退单释放 / disposal 转处置
    status = Column(String(16), nullable=False, default="queued")
    held = Column(Boolean, nullable=False, default=False)  # 齐套策略下暂存
    started_by = Column(Integer, ForeignKey("staff.id"), nullable=True)
    started_at = Column(Integer, nullable=True)
    cook_due_at = Column(Integer, nullable=True)  # 应做好时刻
    ready_at = Column(Integer, nullable=True)
    ready_deadline = Column(Integer, nullable=True)  # ready_at + max_wait
    handed_by = Column(Integer, ForeignKey("staff.id"), nullable=True)
    handed_at = Column(Integer, nullable=True)
    served_by = Column(Integer, ForeignKey("staff.id"), nullable=True)
    served_at = Column(Integer, nullable=True)


class DisposalTask(Base):
    """处置事项：开做后撤单 / 等待超限。耗用数不退回可售。"""

    __tablename__ = "disposal_tasks"

    id = Column(Integer, primary_key=True)
    work_item_id = Column(Integer, ForeignKey("work_items.id"), nullable=False)
    session_id = Column(Integer, ForeignKey("dining_sessions.id"), nullable=False)
    reason = Column(String(32), nullable=False)  # line_cancelled / wait_exceeded
    status = Column(String(16), nullable=False, default="open")  # open/confirmed
    created_at = Column(Integer, nullable=False)
    confirmed_at = Column(Integer, nullable=True)
    confirmed_by = Column(Integer, ForeignKey("staff.id"), nullable=True)
    note = Column(String(256), nullable=False, default="")


class EventLog(Base):
    __tablename__ = "event_log"

    id = Column(Integer, primary_key=True)
    ts = Column(Integer, nullable=False)
    session_id = Column(Integer, nullable=True)
    kind = Column(String(48), nullable=False)
    actor = Column(String(64), nullable=False, default="system")
    payload = Column(Text, nullable=False, default="{}")


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"
    __table_args__ = (PrimaryKeyConstraint("key", "scope"),)

    key = Column(String(96), nullable=False)
    scope = Column(String(64), nullable=False)  # staff id 或 customer:session:x
    status_code = Column(Integer, nullable=False)
    body = Column(Text, nullable=False)
    created_at = Column(Integer, nullable=False)


# ==========================================================================
# 外带分袋 / 封签复核 / 领取（不依赖支付或候补，独立于堂食工作项状态机）
# ==========================================================================

class TakeawayOrder(Base):
    """一张外带单：含若干食客，每位食客有自己的盒集合与领取授权。"""

    __tablename__ = "takeaway_orders"

    id = Column(Integer, primary_key=True)
    code = Column(String(24), unique=True, nullable=False)  # 稳定单号 TK-1001
    title = Column(String(64), nullable=False, default="")
    status = Column(String(16), nullable=False, default="draft")
    # draft 草稿装法 / packing 逐盒扫码封袋中 / ready 全部封袋待领 /
    # partial 部分领取（仍有欠盒）/ collected 全部交齐 / closed 结单
    strategy = Column(String(16), nullable=True)  # by_person 按人 / by_temp 按冷热
    plan_locked_at = Column(Integer, nullable=True)  # 草稿提交（建袋）时刻
    created_at = Column(Integer, nullable=False)
    closed_at = Column(Integer, nullable=True)


class TakeawayDiner(Base):
    """食客：盒归属主体；授权方式决定谁能领走 ta 的盒。"""

    __tablename__ = "takeaway_diners"
    __table_args__ = (UniqueConstraint("order_id", "diner_no"),)

    id = Column(Integer, primary_key=True)
    order_id = Column(Integer, ForeignKey("takeaway_orders.id"), nullable=False)
    diner_no = Column(Integer, nullable=False)  # 单内稳定序号 1..n
    name = Column(String(32), nullable=False)
    # shared 共同领取人（全单共用一个授权名）/ self 各领各的（凭本人名）
    pickup_mode = Column(String(16), nullable=False, default="shared")
    authorized_pickup = Column(String(64), nullable=False, default="")


class TakeawayBox(Base):
    """餐盒：一盒一码，归属某食客，带冷热属性与菜品快照；同一时刻只能在一个有效封袋里。"""

    __tablename__ = "takeaway_boxes"
    __table_args__ = (
        UniqueConstraint("order_id", "box_code"),
        CheckConstraint("temp_attr IN ('hot','cold')", name="ck_box_temp"),
        CheckConstraint(
            "status IN ('unpacked','in_open_bag','sealed','delivered')",
            name="ck_box_status",
        ),
    )

    id = Column(Integer, primary_key=True)
    order_id = Column(Integer, ForeignKey("takeaway_orders.id"), nullable=False)
    diner_id = Column(Integer, ForeignKey("takeaway_diners.id"), nullable=False)
    box_code = Column(String(32), nullable=False)  # 盒码（题给盒号），单内唯一
    temp_attr = Column(String(8), nullable=False)  # hot 热盒 / cold 冷盒
    dish_name = Column(String(64), nullable=False)
    dish_code = Column(String(16), nullable=False, default="")
    status = Column(String(16), nullable=False, default="unpacked")
    # 实物当前所在袋；草稿不改它，逐盒扫码才写入。一个盒同一时刻只指向一个袋
    current_bag_id = Column(Integer, ForeignKey("takeaway_bags.id"), nullable=True)
    packed_at = Column(Integer, nullable=True)
    delivered_at = Column(Integer, nullable=True)


class PackingPlan(Base):
    """装法草稿：只安排“准备怎么装”，不改变盒的实物位置；提交后据此建袋。"""

    __tablename__ = "packing_plans"
    __table_args__ = (UniqueConstraint("order_id", "strategy"),)

    id = Column(Integer, primary_key=True)
    order_id = Column(Integer, ForeignKey("takeaway_orders.id"), nullable=False)
    strategy = Column(String(16), nullable=False)  # by_person / by_temp
    bag_count = Column(Integer, nullable=False)
    divider_count = Column(Integer, nullable=False)  # 隔温组件需求数
    note = Column(String(256), nullable=False, default="")
    created_at = Column(Integer, nullable=False)


class PackingPlanEntry(Base):
    """草稿明细：某盒计划放进第几个计划袋（plan_bag_seq），仅计划、不动实物。"""

    __tablename__ = "packing_plan_entries"
    __table_args__ = (UniqueConstraint("plan_id", "box_id"),)

    id = Column(Integer, primary_key=True)
    plan_id = Column(Integer, ForeignKey("packing_plans.id"), nullable=False)
    order_id = Column(Integer, ForeignKey("takeaway_orders.id"), nullable=False)
    box_id = Column(Integer, ForeignKey("takeaway_boxes.id"), nullable=False)
    plan_bag_seq = Column(Integer, nullable=False)  # 该计划内袋序号 1..bag_count


class TakeawayBag(Base):
    """实物袋：耗材。封袋后挂当前有效封签；破袋/漏装开封会作废封签并可重封。"""

    __tablename__ = "takeaway_bags"
    __table_args__ = (
        UniqueConstraint("order_id", "bag_no"),
        CheckConstraint(
            "status IN ('open','sealed','opened','broken','missing','delivered')",
            name="ck_bag_status",
        ),
    )

    id = Column(Integer, primary_key=True)
    order_id = Column(Integer, ForeignKey("takeaway_orders.id"), nullable=False)
    bag_no = Column(Integer, nullable=False)  # 单内稳定袋号，作废不复用
    plan_seq = Column(Integer, nullable=False)  # 对应草稿计划袋序号；破袋换袋后保持不变
    label = Column(String(32), nullable=False, default="")  # 如 P1 / HOT / COLD
    strategy = Column(String(16), nullable=False)
    # open 空/装袋中可扫码 / sealed 已封签 / opened 开封（原签作废，可调整后重封）
    # / broken 破袋待办 / delivered 已实际交出
    status = Column(String(16), nullable=False, default="open")
    needs_divider = Column(Boolean, nullable=False, default=False)  # 冷热同袋需隔温组件
    divider_attached = Column(Boolean, nullable=False, default=False)
    max_boxes = Column(Integer, nullable=False, default=3)  # 每袋最多 3 盒
    created_at = Column(Integer, nullable=False)
    sealed_at = Column(Integer, nullable=True)
    delivered_at = Column(Integer, nullable=True)


class Seal(Base):
    """封签：一个袋可有多条历史封签，但同一袋至多一条 active（部分唯一索引保证）。"""

    __tablename__ = "takeaway_seals"
    __table_args__ = (
        UniqueConstraint("seal_code"),
        CheckConstraint("status IN ('active','voided')", name="ck_seal_status"),
        Index(
            "ux_seal_one_active_per_bag",
            "bag_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )

    id = Column(Integer, primary_key=True)
    bag_id = Column(Integer, ForeignKey("takeaway_bags.id"), nullable=False)
    order_id = Column(Integer, ForeignKey("takeaway_orders.id"), nullable=False)
    seal_code = Column(String(40), nullable=False)  # 封签号，全局唯一，作废不复活
    status = Column(String(8), nullable=False, default="active")
    # issue 首次封袋 / reseal 开封后重封
    kind = Column(String(8), nullable=False, default="issue")
    void_reason = Column(String(32), nullable=True)  # reopen 漏装开封 / broken 破袋
    created_at = Column(Integer, nullable=False)
    voided_at = Column(Integer, nullable=True)
    created_by = Column(Integer, ForeignKey("staff.id"), nullable=True)


class PickupGrant(Base):
    """领取授权：领取时核验来人是否在授权范围内。"""

    __tablename__ = "pickup_grants"

    id = Column(Integer, primary_key=True)
    order_id = Column(Integer, ForeignKey("takeaway_orders.id"), nullable=False)
    diner_id = Column(Integer, ForeignKey("takeaway_diners.id"), nullable=True)  # null=全单共同授权
    grant_name = Column(String(64), nullable=False)  # 被授权领取人姓名/口令
    scope = Column(String(16), nullable=False, default="shared")  # shared / diner
    created_at = Column(Integer, nullable=False)
    revoked_at = Column(Integer, nullable=True)  # 临时改各领各的：共同授权作废留痕


class PickupRecord(Base):
    """一次实际交出：记录交出的袋集合与来人和逐人交齐推导结果；交出不可远程取消回台。"""

    __tablename__ = "pickup_records"

    id = Column(Integer, primary_key=True)
    order_id = Column(Integer, ForeignKey("takeaway_orders.id"), nullable=False)
    claimer = Column(String(64), nullable=False)  # 实际来人
    bag_ids = Column(Text, nullable=False)  # JSON：本次交出的袋 id 列表
    bag_codes = Column(Text, nullable=False)  # JSON：袋标签快照
    result = Column(Text, nullable=False)  # JSON：逐人 {diner, complete, delivered/owed 盒码}
    note = Column(String(256), nullable=False, default="")
    created_at = Column(Integer, nullable=False)
    staff_id = Column(Integer, ForeignKey("staff.id"), nullable=True)


class TakeawayTodo(Base):
    """待办：破袋、只接一袋、临时改各领各的、缺袋等异常都必须留痕，不能静默处理。"""

    __tablename__ = "takeaway_todos"

    id = Column(Integer, primary_key=True)
    order_id = Column(Integer, ForeignKey("takeaway_orders.id"), nullable=False)
    kind = Column(String(32), nullable=False)
    # bag_broken 破袋 / partial_pickup 只接一袋 / pickup_mode_changed 改各领各的
    # / missing_bag 缺袋 / duplicate_box 重复盒码 / stale_seal 旧封签重现 /
    # bag_dispute 两人争同袋 / mispack 错装 / seal_unknown 封签回执未知
    status = Column(String(16), nullable=False, default="open")  # open / resolved
    detail = Column(String(256), nullable=False, default="")
    ref_bag_id = Column(Integer, ForeignKey("takeaway_bags.id"), nullable=True)
    ref_box_code = Column(String(32), nullable=True)
    created_at = Column(Integer, nullable=False)
    resolved_at = Column(Integer, nullable=True)
    resolved_note = Column(String(256), nullable=False, default="")


def build_engine():
    return create_engine(
        settings.database_url,
        pool_size=10,
        max_overflow=20,
        connect_args={"options": "-c statement_timeout=5000"},
    )


engine = build_engine()
