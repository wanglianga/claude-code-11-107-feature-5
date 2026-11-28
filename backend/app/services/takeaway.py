"""外带分袋 / 封签复核 / 领取领域服务。

设计约束（对应题面）：
- 草稿（PackingPlan/Entry）只安排装法，不改变盒的实物位置；提交后才建空袋（耗材出库），
  逐盒扫码才写入盒的 current_bag_id。
- 封签不可原地改写：封签只有 active/voided，袋级部分唯一索引保证同一袋至多一条有效封签；
  开封/破袋即作废原签，重封必出新签号，旧签号永不复活。
- 同一盒不能进两个有效封袋：盒单值 current_bag_id + 行锁；封袋中的盒未经开封不能移动。
- 领取核验当前封签、授权范围、实际交出的袋集合，再逐人推导尚欠盒集合。
- 任何异常（破袋、只接一袋、改各领各的、缺袋、错装、重复盒码、旧签重现、争袋）都登记待办，
  交出的袋只增不改，不能靠“取消”远程回台。
"""
import json

from sqlalchemy import select

from ..clock import get_now
from ..models import (
    EventLog,
    PackingPlan,
    PackingPlanEntry,
    PickupGrant,
    PickupRecord,
    Seal,
    TakeawayBag,
    TakeawayBox,
    TakeawayDiner,
    TakeawayOrder,
    TakeawayTodo,
)
from .domain import DomainError, log_event

MAX_BOXES_PER_BAG = 3

BY_PERSON = "by_person"  # 按人分袋
BY_TEMP = "by_temp"      # 按冷热分袋

# 盒状态
BOX_UNPACKED, BOX_IN_OPEN, BOX_SEALED, BOX_DELIVERED = (
    "unpacked", "in_open_bag", "sealed", "delivered",
)
# 袋状态
BAG_OPEN, BAG_SEALED, BAG_OPENED, BAG_BROKEN, BAG_MISSING, BAG_DELIVERED = (
    "open", "sealed", "opened", "broken", "missing", "delivered",
)
# 封签状态
SEAL_ACTIVE, SEAL_VOIDED = "active", "voided"

SHARED, SELF = "shared", "self"


# ---------------------------------------------------------------- 读取辅助

def _lock_order(db, order_id: int) -> TakeawayOrder:
    order = db.scalar(
        select(TakeawayOrder).where(TakeawayOrder.id == order_id).with_for_update()
    )
    if order is None:
        raise DomainError(404, "外带单不存在")
    return order


def _diners(db, order_id: int) -> list[TakeawayDiner]:
    return db.scalars(
        select(TakeawayDiner)
        .where(TakeawayDiner.order_id == order_id)
        .order_by(TakeawayDiner.diner_no)
    ).all()


def _boxes(db, order_id: int) -> list[TakeawayBox]:
    return db.scalars(
        select(TakeawayBox)
        .where(TakeawayBox.order_id == order_id)
        .order_by(TakeawayBox.id)
    ).all()


def _bags(db, order_id: int) -> list[TakeawayBag]:
    return db.scalars(
        select(TakeawayBag)
        .where(TakeawayBag.order_id == order_id)
        .order_by(TakeawayBag.bag_no)
    ).all()


def _lock_bag(db, bag_id: int) -> TakeawayBag:
    bag = db.scalar(
        select(TakeawayBag).where(TakeawayBag.id == bag_id).with_for_update()
    )
    if bag is None:
        raise DomainError(404, "袋不存在")
    return bag


def _bag_boxes(db, bag_id: int) -> list[TakeawayBox]:
    return db.scalars(
        select(TakeawayBox)
        .where(TakeawayBox.current_bag_id == bag_id)
        .order_by(TakeawayBox.id)
    ).all()


def _active_seal(db, bag_id: int) -> Seal | None:
    return db.scalar(
        select(Seal).where(Seal.bag_id == bag_id, Seal.status == SEAL_ACTIVE)
    )


def _add_todo(db, order_id: int, kind: str, detail: str, ts: int,
              ref_bag_id=None, ref_box_code=None) -> TakeawayTodo:
    todo = TakeawayTodo(
        order_id=order_id, kind=kind, status="open", detail=detail[:256],
        ref_bag_id=ref_bag_id, ref_box_code=ref_box_code, created_at=ts,
    )
    db.add(todo)
    db.flush()
    log_event(db, ts, f"takeaway.todo.{kind}", "system", order_id,
              {"todo_id": todo.id, "detail": detail, "bag_id": ref_bag_id,
               "box_code": ref_box_code})
    return todo


# ---------------------------------------------------------------- 建单（含题给三食客六盒）

def create_order(db, title: str, diners: list[dict], ts: int,
                 code: str | None = None) -> TakeawayOrder:
    """diners: [{name, pickup_mode, authorized_pickup, boxes:[{box_code,temp,dish_name,dish_code}]}]"""
    if not diners:
        raise DomainError(422, "外带单至少要有一位食客")
    total = db.query(TakeawayOrder).count()
    order = TakeawayOrder(
        code=code or f"TK-{1001 + total}",
        title=title or "外带单",
        status="draft", created_at=ts,
    )
    db.add(order)
    db.flush()

    seen_codes = set()
    for no, d in enumerate(diners, start=1):
        boxes = d.get("boxes", [])
        if not boxes:
            raise DomainError(422, f"食客 {d['name']} 至少要有一个盒")
        temps = {b["temp_attr"] for b in boxes}
        if not temps <= {"hot", "cold"}:
            raise DomainError(422, "盒冷热属性只能是 hot/cold")
        diner = TakeawayDiner(
            order_id=order.id, diner_no=no, name=d["name"],
            pickup_mode=d.get("pickup_mode", SHARED),
            authorized_pickup=d.get("authorized_pickup", ""),
        )
        db.add(diner)
        db.flush()
        for b in boxes:
            if b["box_code"] in seen_codes:
                # 重复盒码在录入阶段即被拒绝，保证“一盒一码”
                raise DomainError(409, f"重复盒码 {b['box_code']}，同一外带单内盒码必须唯一")
            seen_codes.add(b["box_code"])
            db.add(TakeawayBox(
                order_id=order.id, diner_id=diner.id, box_code=b["box_code"],
                temp_attr=b["temp_attr"], dish_name=b["dish_name"],
                dish_code=b.get("dish_code", ""), status=BOX_UNPACKED,
            ))
        # 授权：共同领取人挂全单授权；各领各的挂食客本人
        if diner.pickup_mode == SHARED and diner.authorized_pickup:
            db.add(PickupGrant(
                order_id=order.id, diner_id=None,
                grant_name=diner.authorized_pickup, scope=SHARED, created_at=ts,
            ))
        else:
            db.add(PickupGrant(
                order_id=order.id, diner_id=diner.id,
                grant_name=diner.authorized_pickup or diner.name,
                scope=SELF, created_at=ts,
            ))
    db.flush()
    log_event(db, ts, "takeaway.order_created", "system", order.id,
              {"code": order.code, "diners": len(diners),
               "boxes": sum(len(d["boxes"]) for d in diners)})
    return order


# ---------------------------------------------------------------- 装法草稿

def _group_bags(box_rows: list[TakeawayBox], key_fn, label_fn) -> list[dict]:
    """按 key_fn 分组，每组按 MAX_BOXES_PER_BAG 切袋，返回计划袋元数据。"""
    groups: dict = {}
    order_keys = []
    for box in box_rows:
        k = key_fn(box)
        if k not in groups:
            groups[k] = []
            order_keys.append(k)
        groups[k].append(box)
    bags = []
    seq = 0
    for k in order_keys:
        members = groups[k]
        for i in range(0, len(members), MAX_BOXES_PER_BAG):
            seq += 1
            chunk = members[i:i + MAX_BOXES_PER_BAG]
            temps = {b.temp_attr for b in chunk}
            bags.append({
                "seq": seq,
                "label": label_fn(k, i, len(members)),
                "needs_divider": len(temps) == 2,
                "box_ids": [b.id for b in chunk],
            })
    return bags


def _compute_plan(db, order: TakeawayOrder, strategy: str) -> list[dict]:
    box_rows = _boxes(db, order.id)
    diner_by_id = {d.id: d for d in _diners(db, order.id)}
    if strategy == BY_PERSON:
        return _group_bags(
            box_rows,
            key_fn=lambda b: b.diner_id,
            label_fn=lambda diner_id, i, total:
                f"P{diner_by_id[diner_id].diner_no}"
                + (f"-{i // MAX_BOXES_PER_BAG + 1}" if total > MAX_BOXES_PER_BAG else ""),
        )
    if strategy == BY_TEMP:
        return _group_bags(
            box_rows,
            key_fn=lambda b: b.temp_attr,
            label_fn=lambda temp, i, total: ("HOT" if temp == "hot" else "COLD")
            + (f"-{i // MAX_BOXES_PER_BAG + 1}" if total > MAX_BOXES_PER_BAG else ""),
        )
    raise DomainError(422, f"未知装法 {strategy}")


def generate_plans(db, order_id: int, ts: int) -> dict:
    """生成两种装法草稿并对照耗材；草稿不动实物。仅草稿态可（重新）生成。"""
    order = _lock_order(db, order_id)
    if order.status != "draft":
        raise DomainError(409, f"外带单 {order.code} 已提交装法，草稿不可再改")
    box_rows = _boxes(db, order.id)

    out = {}
    for strategy in (BY_PERSON, BY_TEMP):
        old = db.scalars(
            select(PackingPlan).where(
                PackingPlan.order_id == order.id, PackingPlan.strategy == strategy
            )
        ).all()
        for p in old:
            db.query(PackingPlanEntry).filter_by(plan_id=p.id).delete()
            db.delete(p)
        plan_bags = _compute_plan(db, order, strategy)
        plan = PackingPlan(
            order_id=order.id, strategy=strategy,
            bag_count=len(plan_bags),
            divider_count=sum(1 for b in plan_bags if b["needs_divider"]),
            created_at=ts,
        )
        db.add(plan)
        db.flush()
        for meta in plan_bags:
            for bid in meta["box_ids"]:
                db.add(PackingPlanEntry(
                    plan_id=plan.id, order_id=order.id, box_id=bid,
                    plan_bag_seq=meta["seq"],
                ))
        out[strategy] = {
            "bag_count": plan.bag_count, "divider_count": plan.divider_count,
            "bags": [{"seq": b["seq"], "label": b["label"],
                      "needs_divider": b["needs_divider"],
                      "box_codes": [next(x.box_code for x in box_rows if x.id == bid)
                                    for bid in b["box_ids"]]} for b in plan_bags],
        }
    db.flush()
    log_event(db, ts, "takeaway.plan_generated", "system", order.id,
              {"by_person": out[BY_PERSON]["bag_count"],
               "by_temp": out[BY_TEMP]["bag_count"]})
    return out


def _box_plan_seq(db, plan_id: int, box_id: int) -> int:
    entry = db.scalar(select(PackingPlanEntry).where(
        PackingPlanEntry.plan_id == plan_id, PackingPlanEntry.box_id == box_id))
    return entry.plan_bag_seq if entry else -1


def commit_plan(db, order_id: int, strategy: str, staff, ts: int) -> TakeawayOrder:
    """提交装法：据草稿建空袋（耗材出库），此后逐盒扫码才改变盒位置。"""
    order = _lock_order(db, order_id)
    if order.status != "draft":
        raise DomainError(409, f"外带单 {order.code} 已提交，不能重复建袋")
    plan = db.scalar(select(PackingPlan).where(
        PackingPlan.order_id == order.id, PackingPlan.strategy == strategy))
    if plan is None:
        raise DomainError(409, "该装法草稿不存在，请先生成装法")
    plan_bags = _compute_plan(db, order, strategy)
    next_bag_no = 1
    for meta in plan_bags:
        db.add(TakeawayBag(
            order_id=order.id, bag_no=next_bag_no, plan_seq=meta["seq"],
            label=meta["label"], strategy=strategy, status=BAG_OPEN,
            needs_divider=meta["needs_divider"], divider_attached=False,
            max_boxes=MAX_BOXES_PER_BAG, created_at=ts,
        ))
        next_bag_no += 1
    order.strategy = strategy
    order.status = "packing"
    order.plan_locked_at = ts
    db.flush()
    log_event(db, ts, "takeaway.plan_committed", staff.username, order.id,
              {"strategy": strategy, "bags": len(plan_bags),
               "dividers": plan.divider_count})
    return order


# ---------------------------------------------------------------- 逐盒扫码 / 隔温 / 封签

def scan_box(db, bag_id: int, box_code: str, staff, ts: int,
             force: bool = False) -> TakeawayBox:
    """打包员逐盒扫码入袋。校验容量、计划位置（防错装）与唯一有效位置。"""
    bag = _lock_bag(db, bag_id)
    order = _lock_order(db, bag.order_id)
    box = db.scalar(
        select(TakeawayBox)
        .where(TakeawayBox.order_id == order.id, TakeawayBox.box_code == box_code)
        .with_for_update()
    )
    if box is None:
        _add_todo(db, order.id, "duplicate_box",
                  f"扫码盒码 {box_code} 在本单查无对应盒（疑似重复/外来盒码）",
                  ts, ref_bag_id=bag.id, ref_box_code=box_code)
        raise DomainError(404, f"盒码 {box_code} 不属于本外带单，已登记待办")
    if bag.status not in (BAG_OPEN, BAG_OPENED):
        raise DomainError(409, f"袋 {bag.label} 当前 {bag.status}，不能再扫码入盒")
    if box.status == BOX_SEALED:
        raise DomainError(409, f"盒 {box_code} 已在有效封袋中，须先开封才能移动")
    if box.status == BOX_DELIVERED:
        raise DomainError(409, f"盒 {box_code} 已交付，不能再装袋")

    current = db.get(TakeawayBag, box.current_bag_id) if box.current_bag_id else None
    if current and current.id == bag.id and box.status == BOX_IN_OPEN:
        raise DomainError(409, f"盒 {box_code} 已在袋 {bag.label} 中，重复扫码不重复计入")

    # 容量
    occupants = _bag_boxes(db, bag.id)
    if len(occupants) >= bag.max_boxes:
        raise DomainError(409, f"袋 {bag.label} 已达上限 {bag.max_boxes} 盒")

    # 对照草稿计划位置，防止热盒错装进冷袋等错位
    plan = db.scalar(select(PackingPlan).where(
        PackingPlan.order_id == order.id, PackingPlan.strategy == order.strategy))
    expect_seq = _box_plan_seq(db, plan.id, box.id)
    if expect_seq != bag.plan_seq and not force:
        raise DomainError(
            409,
            f"错装：盒 {box_code} 按 {order.strategy} 装法应进计划第 {expect_seq} 袋，"
            f"当前是第 {bag.plan_seq} 袋（{bag.label}）；如需强制请走经理异常登记",
        )
    if expect_seq != bag.plan_seq and force:
        _add_todo(db, order.id, "mispack",
                  f"经理强制把盒 {box_code} 装入 {bag.label}，与装法计划位置不一致",
                  ts, ref_bag_id=bag.id, ref_box_code=box_code)

    if current is not None:
        # 在两个“未封”袋之间调整：从原袋移除，保证一盒同时只在一个袋
        log_event(db, ts, "takeaway.box_moved", staff.username, order.id,
                  {"box_code": box_code, "from": current.label, "to": bag.label})
    box.current_bag_id = bag.id
    box.status = BOX_IN_OPEN
    box.packed_at = ts
    db.flush()
    log_event(db, ts, "takeaway.box_scanned", staff.username, order.id,
              {"box_code": box_code, "bag": bag.label})
    return box


def attach_divider(db, bag_id: int, staff, ts: int) -> TakeawayBag:
    bag = _lock_bag(db, bag_id)
    if bag.status not in (BAG_OPEN, BAG_OPENED):
        raise DomainError(409, f"袋 {bag.label} 已封/异常，不能加装隔温组件")
    occupants = _bag_boxes(db, bag.id)
    temps = {b.temp_attr for b in occupants}
    if not bag.needs_divider and len(temps) < 2:
        raise DomainError(409, f"袋 {bag.label} 非冷热同袋，不需要隔温组件（避免浪费耗材）")
    if bag.divider_attached:
        raise DomainError(409, f"袋 {bag.label} 已安装隔温组件，重复操作不重复出库")
    bag.divider_attached = True
    db.flush()
    log_event(db, ts, "takeaway.divider_attached", staff.username, bag.order_id,
              {"bag": bag.label})
    return bag


def _seal_code(db, bag: TakeawayBag) -> str:
    seq = db.query(Seal).filter_by(bag_id=bag.id).count() + 1
    return f"SEAL-T{bag.order_id}-B{bag.bag_no}-{seq}"


def seal_bag(db, bag_id: int, staff, ts: int) -> Seal:
    """复核封签：清单齐、容量、隔温组件合格才发封签；封后清单与封签号不可原地改写。"""
    bag = _lock_bag(db, bag_id)
    if bag.status not in (BAG_OPEN, BAG_OPENED):
        raise DomainError(409, f"袋 {bag.label} 当前 {bag.status}，不能封签")
    occupants = _bag_boxes(db, bag.id)
    if not occupants:
        raise DomainError(409, f"袋 {bag.label} 为空，不能封签")
    if len(occupants) > bag.max_boxes:
        raise DomainError(409, f"袋 {bag.label} 超出 {bag.max_boxes} 盒上限")
    temps = {b.temp_attr for b in occupants}
    if len(temps) == 2 and not bag.divider_attached:
        raise DomainError(409, f"袋 {bag.label} 冷热同袋却无合格隔温组件，拒绝封签")
    if _active_seal(db, bag.id) is not None:
        raise DomainError(409, f"袋 {bag.label} 已存在有效封签，不能重复封签")

    kind = "reseal" if bag.status == BAG_OPENED else "issue"
    seal = Seal(
        bag_id=bag.id, order_id=bag.order_id, seal_code=_seal_code(db, bag),
        status=SEAL_ACTIVE, kind=kind, created_at=ts, created_by=staff.id,
    )
    db.add(seal)
    bag.status = BAG_SEALED
    bag.sealed_at = ts
    for b in occupants:
        b.status = BOX_SEALED
    db.flush()
    log_event(db, ts, "takeaway.bag_sealed", staff.username, bag.order_id,
              {"bag": bag.label, "seal": seal.seal_code, "kind": kind,
               "boxes": [b.box_code for b in occupants],
               "divider": bag.divider_attached})
    return seal


def _void_active_seal(db, bag: TakeawayBag, reason: str, ts: int):
    seal = _active_seal(db, bag.id)
    if seal is not None:
        seal.status = SEAL_VOIDED
        seal.void_reason = reason
        seal.voided_at = ts


def reopen_bag(db, bag_id: int, staff, ts: int, note: str = "") -> TakeawayBag:
    """漏装开封：作废原封签（留痕），袋回到可调整态；重封会发新签号。"""
    bag = _lock_bag(db, bag_id)
    if bag.status != BAG_SEALED:
        raise DomainError(409, f"袋 {bag.label} 当前 {bag.status}，无有效封签可开")
    old = _active_seal(db, bag.id)
    _void_active_seal(db, bag, "reopen", ts)
    bag.status = BAG_OPENED
    for b in _bag_boxes(db, bag.id):
        b.status = BOX_IN_OPEN
    db.flush()
    _add_todo(db, bag.order_id, "reopen",
              f"袋 {bag.label} 漏装开封，原封签 {old.seal_code} 作废，待补装后重新复核"
              + (f"；{note}" if note else ""),
              ts, ref_bag_id=bag.id)
    log_event(db, ts, "takeaway.bag_reopened", staff.username, bag.order_id,
              {"bag": bag.label, "voided_seal": old.seal_code})
    return bag


def report_broken_bag(db, bag_id: int, staff, ts: int, note: str = "") -> TakeawayTodo:
    """袋破：作废封签、登记待办；实物袋保留审计，需换袋后重新装封。"""
    bag = _lock_bag(db, bag_id)
    if bag.status == BAG_DELIVERED:
        raise DomainError(409, f"袋 {bag.label} 已交付，不能报破")
    seal = _active_seal(db, bag.id)
    _void_active_seal(db, bag, "broken", ts)
    bag.status = BAG_BROKEN
    for b in _bag_boxes(db, bag.id):
        b.status = BOX_IN_OPEN
    db.flush()
    todo = _add_todo(
        db, bag.order_id, "bag_broken",
        f"袋 {bag.label} 破损" + (f"（{note}）" if note else "")
        + (f"，原封签 {seal.seal_code} 作废" if seal else ""),
        ts, ref_bag_id=bag.id)
    return todo


def replace_broken_bag(db, broken_bag_id: int, staff, ts: int) -> TakeawayBag:
    """换全新袋承接原盒：新袋袋号递增、计划序号不变；破袋保留，盒不丢归属。"""
    old = _lock_bag(db, broken_bag_id)
    if old.status != BAG_BROKEN:
        raise DomainError(409, f"袋 {old.label} 非破损态，不能换袋")
    max_no = db.scalar(select(TakeawayBag.bag_no)
                       .where(TakeawayBag.order_id == old.order_id)
                       .order_by(TakeawayBag.bag_no.desc()).limit(1)) or 0
    new_bag = TakeawayBag(
        order_id=old.order_id, bag_no=max_no + 1, plan_seq=old.plan_seq,
        label=old.label, strategy=old.strategy, status=BAG_OPEN,
        needs_divider=old.needs_divider, divider_attached=False,
        max_boxes=old.max_boxes, created_at=ts,
    )
    db.add(new_bag)
    db.flush()
    for b in _bag_boxes(db, old.id):
        b.current_bag_id = new_bag.id
        b.status = BOX_IN_OPEN
    db.flush()
    log_event(db, ts, "takeaway.bag_replaced", staff.username, old.order_id,
              {"old_bag": old.label, "new_bag": new_bag.label,
               "boxes": [b.box_code for b in _bag_boxes(db, new_bag.id)]})
    return new_bag


def report_missing_bag(db, bag_id: int, staff, ts: int, note: str = "") -> TakeawayTodo:
    """冷袋丢失：袋标记 missing 并作废其封签，登记缺袋待办；领取时按未交出处理。"""
    bag = _lock_bag(db, bag_id)
    if bag.status == BAG_DELIVERED:
        raise DomainError(409, f"袋 {bag.label} 已交付，不能报失")
    seal = _active_seal(db, bag.id)
    _void_active_seal(db, bag, "lost", ts)
    bag.status = BAG_MISSING
    db.flush()
    todo = _add_todo(
        db, bag.order_id, "missing_bag",
        f"袋 {bag.label} 丢失" + (f"（{note}）" if note else "")
        + (f"，封签 {seal.seal_code} 随袋作废" if seal else ""),
        ts, ref_bag_id=bag.id)
    return todo


# ---------------------------------------------------------------- 封签核验

def verify_seal(db, order_id: int, seal_code: str, ts: int) -> dict:
    """核验封签回执：未知先查原袋，绝不另造一条可能同时有效的封签。"""
    order = _lock_order(db, order_id)
    seal = db.scalar(select(Seal).where(Seal.seal_code == seal_code))
    if seal is None:
        _add_todo(db, order.id, "seal_unknown",
                  f"封签回执 {seal_code} 查无记录，先查原袋，不另造有效封签",
                  ts, ref_box_code=seal_code)
        return {"valid": False, "reason": "unknown", "seal_code": seal_code,
                "current_seal": None}
    bag = db.get(TakeawayBag, seal.bag_id)
    if seal.status == SEAL_VOIDED:
        current = _active_seal(db, seal.bag_id)
        current_bag = bag
        if current is None:
            # 破袋换袋：当前有效封签在同计划序号的承接袋上，按 plan_seq 查回原袋的替代袋
            repl = db.scalar(
                select(TakeawayBag).where(
                    TakeawayBag.order_id == bag.order_id,
                    TakeawayBag.plan_seq == bag.plan_seq,
                    TakeawayBag.id != bag.id,
                ).order_by(TakeawayBag.bag_no.desc())
            )
            if repl is not None:
                current = _active_seal(db, repl.id)
                current_bag = repl
        _add_todo(db, order.id, "stale_seal",
                  f"旧封签 {seal_code} 已作废（{seal.void_reason}）重现，"
                  f"原袋 {bag.label} 当前有效封签为 {current.seal_code if current else '无'}",
                  ts, ref_bag_id=bag.id, ref_box_code=seal_code)
        return {"valid": False, "reason": "voided", "seal_code": seal_code,
                "void_reason": seal.void_reason,
                "bag": bag.label,
                "current_bag": current_bag.label,
                "current_seal": current.seal_code if current else None}
    # 有效封签还要看袋体状态
    if bag.status in (BAG_BROKEN, BAG_MISSING):
        _add_todo(db, order.id, "stale_seal",
                  f"封签 {seal_code} 形式有效但袋 {bag.label} 已 {bag.status}，不能据此交付",
                  ts, ref_bag_id=bag.id, ref_box_code=seal_code)
        return {"valid": False, "reason": f"bag_{bag.status}", "seal_code": seal_code,
                "bag": bag.label, "current_seal": seal.seal_code}
    return {"valid": True, "reason": "active", "seal_code": seal.seal_code,
            "bag": bag.label, "bag_status": bag.status,
            "current_seal": seal.seal_code}


# ---------------------------------------------------------------- 授权模式

def switch_pickup_mode(db, order_id: int, staff, ts: int,
                       mode: str, note: str = "") -> TakeawayOrder:
    """临时改各领各的：共同授权作废留痕，每位食客改为凭本人领取，登记待办。

    再切回共同领取时：本人授权作废，按历史共同授权名重建一条新的有效共同授权
    （历史授权记录保留，不原地复活，与封签的“作废不复活”一致）。
    """
    order = _lock_order(db, order_id)
    if mode not in (SHARED, SELF):
        raise DomainError(422, "授权模式只能是 shared/self")
    diners = _diners(db, order_id)
    grants = db.scalars(select(PickupGrant)
                        .where(PickupGrant.order_id == order_id)).all()
    if mode == SELF:
        for g in grants:
            if g.scope == SHARED and g.revoked_at is None:
                g.revoked_at = ts
        for d in diners:
            d.pickup_mode = SELF
            d.authorized_pickup = d.name
            if not db.scalar(select(PickupGrant).where(
                    PickupGrant.order_id == order_id,
                    PickupGrant.diner_id == d.id,
                    PickupGrant.revoked_at.is_(None))):
                db.add(PickupGrant(
                    order_id=order_id, diner_id=d.id, grant_name=d.name,
                    scope=SELF, created_at=ts))
    else:
        # 从最近一条历史共同授权恢复被授权人姓名
        last_shared = next((g for g in reversed(grants) if g.scope == SHARED), None)
        if last_shared is None:
            raise DomainError(409, "本单没有历史共同领取人，无法恢复共同领取")
        shared_name = last_shared.grant_name
        for g in grants:
            if g.scope == SELF and g.revoked_at is None:
                g.revoked_at = ts
        for d in diners:
            d.pickup_mode = SHARED
            d.authorized_pickup = shared_name
        if not _active_shared_grant(db, order_id, shared_name):
            db.add(PickupGrant(
                order_id=order_id, diner_id=None, grant_name=shared_name,
                scope=SHARED, created_at=ts))
    db.flush()
    _add_todo(db, order_id, "pickup_mode_changed",
              f"领取授权临时改为{'各领各的' if mode == SELF else '共同领取'}"
              + (f"；{note}" if note else ""), ts)
    log_event(db, ts, "takeaway.pickup_mode_changed", staff.username, order_id,
              {"mode": mode})
    return order


def report_dispute(db, order_id: int, bag_id: int, staff, ts: int,
                   claimer_a: str, claimer_b: str) -> TakeawayTodo:
    """两人争同袋：登记待办；并发交出仍由袋行锁保证只有一笔成功。"""
    bag = _lock_bag(db, bag_id)
    return _add_todo(db, order_id, "bag_dispute",
                     f"袋 {bag.label} 出现 {claimer_a} 与 {claimer_b} 两人主张领取，待人工裁决",
                     ts, ref_bag_id=bag.id)


# ---------------------------------------------------------------- 领取交出

def _active_shared_grant(db, order_id: int, name: str) -> PickupGrant | None:
    return db.scalar(select(PickupGrant).where(
        PickupGrant.order_id == order_id, PickupGrant.scope == SHARED,
        PickupGrant.grant_name == name, PickupGrant.revoked_at.is_(None)))


def _diner_self_grant(db, order_id: int, name: str) -> list[TakeawayDiner]:
    return db.scalars(select(TakeawayDiner).where(
        TakeawayDiner.order_id == order_id,
        TakeawayDiner.pickup_mode == SELF,
        TakeawayDiner.authorized_pickup == name)).all()


def diner_fulfillment(db, order_id: int) -> list[dict]:
    """逐人推导：依赖哪些袋、已交盒、尚欠盒集合。六盒总数对上不等于归属正确。"""
    diners = _diners(db, order_id)
    out = []
    for d in diners:
        boxes = db.scalars(select(TakeawayBox)
                           .where(TakeawayBox.diner_id == d.id)
                           .order_by(TakeawayBox.id)).all()
        depends_bags, delivered, owed = set(), [], []
        for b in boxes:
            bag = db.get(TakeawayBag, b.current_bag_id) if b.current_bag_id else None
            if bag:
                depends_bags.add(bag.label)
            if b.status == BOX_DELIVERED or (bag and bag.status == BAG_DELIVERED):
                delivered.append(b.box_code)
            else:
                owed.append(b.box_code)
        out.append({
            "diner_no": d.diner_no, "name": d.name,
            "pickup_mode": d.pickup_mode, "authorized_pickup": d.authorized_pickup,
            "depends_on_bags": sorted(depends_bags),
            "delivered_boxes": delivered, "owed_boxes": owed,
            "complete": not owed,
        })
    return out


def collect_bags(db, order_id: int, bag_ids: list[int], claimer: str,
                 staff, ts: int, note: str = "") -> PickupRecord:
    """领取：核验封签 + 授权范围 + 实际交出袋集合，登记领取记录并逐人推导交齐情况。"""
    order = _lock_order(db, order_id)
    if order.status in ("draft", "closed"):
        raise DomainError(409, f"外带单 {order.code} 当前 {order.status}，不能领取")
    if not bag_ids:
        raise DomainError(422, "至少要交出一个袋")

    # 排序加锁，避免并发死锁；同一袋不能被两笔领取同时交出
    bags = [_lock_bag(db, bid) for bid in sorted(set(bag_ids))]
    for bag in bags:
        if bag.order_id != order.id:
            raise DomainError(409, f"袋 {bag.label} 不属于本外带单")
        if bag.status == BAG_DELIVERED:
            raise DomainError(409, f"袋 {bag.label} 已交出，不能重复领取，也不能远程取消回台")
        if bag.status != BAG_SEALED:
            raise DomainError(409, f"袋 {bag.label} 当前 {bag.status}，非有效封袋不能交出")
        if _active_seal(db, bag.id) is None:
            raise DomainError(409, f"袋 {bag.label} 缺少当前有效封签，拒绝交出")

    # 授权范围核验
    shared = _active_shared_grant(db, order.id, claimer)
    self_diners = _diner_self_grant(db, order.id, claimer)
    handed_boxes = [b for bag in bags for b in _bag_boxes(db, bag.id)]
    if shared is None and not self_diners:
        raise DomainError(403, f"来人 {claimer} 不在本单有效授权范围内，拒绝交出")
    if self_diners:
        allowed_diner_ids = {d.id for d in self_diners}
        foreign = [b.box_code for b in handed_boxes if b.diner_id not in allowed_diner_ids]
        if foreign:
            _add_todo(db, order.id, "partial_pickup",
                      f"各领各模式下 {claimer} 主张的袋含他人盒 {foreign}，整笔拒绝待裁决",
                      ts, ref_bag_id=bags[0].id)
            raise DomainError(
                403,
                f"各领各模式：来人 {claimer} 只能领本人盒，但目标袋还含他人盒 {foreign}，"
                "跨人袋不能整袋交一人",
            )

    seal_codes, bag_labels = [], []
    for bag in bags:
        seal_codes.append(_active_seal(db, bag.id).seal_code)
        bag_labels.append(bag.label)
        bag.status = BAG_DELIVERED
        bag.delivered_at = ts
        for b in _bag_boxes(db, bag.id):
            b.status = BOX_DELIVERED
            b.delivered_at = ts

    result = diner_fulfillment(db, order.id)
    record = PickupRecord(
        order_id=order.id, claimer=claimer,
        bag_ids=json.dumps(sorted(set(bag_ids))),
        bag_codes=json.dumps(bag_labels, ensure_ascii=False),
        result=json.dumps(result, ensure_ascii=False),
        note=note[:256], created_at=ts, staff_id=staff.id,
    )
    db.add(record)

    all_complete = all(r["complete"] for r in result)
    any_delivered = any(r["delivered_boxes"] for r in result)
    order.status = "collected" if all_complete else ("partial" if any_delivered else order.status)

    # 只接一袋 / 仍有欠袋：留待办，不靠取消回台
    if not all_complete:
        owed_summary = {r["name"]: r["owed_boxes"] for r in result if r["owed_boxes"]}
        _add_todo(db, order.id, "partial_pickup",
                  f"本次仅交出 {bag_labels}，仍有欠盒：{json.dumps(owed_summary, ensure_ascii=False)}",
                  ts, ref_bag_id=bags[0].id)
    db.flush()
    log_event(db, ts, "takeaway.collected", staff.username, order.id,
              {"claimer": claimer, "bags": bag_labels, "seals": seal_codes,
               "all_complete": all_complete})
    return record


def resolve_todo(db, todo_id: int, staff, ts: int, note: str = "") -> TakeawayTodo:
    todo = db.get(TakeawayTodo, todo_id)
    if todo is None:
        raise DomainError(404, "待办不存在")
    if todo.status == "resolved":
        raise DomainError(409, "待办已处理，重复提交不改变记录")
    todo.status = "resolved"
    todo.resolved_at = ts
    todo.resolved_note = note[:256]
    db.flush()
    log_event(db, ts, "takeaway.todo_resolved", staff.username, todo.order_id,
              {"todo_id": todo.id, "kind": todo.kind})
    return todo


def close_order(db, order_id: int, staff, ts: int) -> TakeawayOrder:
    """结单：所有食客交齐且无未决待办才允许。"""
    order = _lock_order(db, order_id)
    open_todos = db.scalars(select(TakeawayTodo).where(
        TakeawayTodo.order_id == order_id, TakeawayTodo.status == "open")).all()
    if open_todos:
        raise DomainError(409, f"仍有 {len(open_todos)} 条未决待办，不能结单")
    fulfillment = diner_fulfillment(db, order.id)
    if not fulfillment or any(not r["complete"] for r in fulfillment):
        raise DomainError(409, "仍有食客未交齐，不能结单")
    order.status = "closed"
    order.closed_at = ts
    db.flush()
    log_event(db, ts, "takeaway.order_closed", staff.username, order.id, {})
    return order
