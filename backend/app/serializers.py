import json

from sqlalchemy import select

from .models import (
    Dish,
    DisposalTask,
    DiningSession,
    OrderLine,
    OrderRound,
    PackingPlan,
    PackingPlanEntry,
    PickupGrant,
    PickupRecord,
    Seal,
    Staff,
    TakeawayBag,
    TakeawayBox,
    TakeawayDiner,
    TakeawayOrder,
    TakeawayTodo,
    WorkItem,
)
from .services.domain import ACTIVE_ITEM_STATES, available
from .services import takeaway as tk


def staff_out(s: Staff) -> dict:
    return {
        "id": s.id,
        "username": s.username,
        "name": s.name,
        "role": s.role,
        "station": s.station,
    }


def dish_out(d: Dish) -> dict:
    return {
        "code": d.code,
        "name": d.name,
        "station": d.station,
        "cook_seconds": d.cook_seconds,
        "max_wait_seconds": d.max_wait_seconds,
        "daily_total": d.daily_total,
        "reserved": d.reserved,
        "consumed": d.consumed,
        "available": available(d),
        "price": d.price,
        "spec_options": json.loads(d.spec_options),
    }


def item_out(db, i: WorkItem) -> dict:
    line = db.get(OrderLine, i.line_id)
    dish = db.get(Dish, line.dish_code)
    started_by = db.get(Staff, i.started_by) if i.started_by else None
    handed_by = db.get(Staff, i.handed_by) if i.handed_by else None
    served_by = db.get(Staff, i.served_by) if i.served_by else None
    return {
        "id": i.id,
        "code": i.code,
        "line_no": line.line_no,
        "line_id": i.line_id,
        "seq": i.seq,
        "station": i.station,
        "dish_code": line.dish_code,
        "dish_name": line.dish_name_snapshot,
        "spec_text": line.spec_text,
        "cook_seconds": dish.cook_seconds,
        "max_wait_seconds": dish.max_wait_seconds,
        "status": i.status,
        "held": i.held,
        "started_at": i.started_at,
        "cook_due_at": i.cook_due_at,
        "ready_at": i.ready_at,
        "ready_deadline": i.ready_deadline,
        "handed_at": i.handed_at,
        "served_at": i.served_at,
        "started_by": started_by.name if started_by else None,
        "handed_by": handed_by.name if handed_by else None,
        "served_by": served_by.name if served_by else None,
    }


def line_out(db, line: OrderLine) -> dict:
    items = db.scalars(
        select(WorkItem).where(WorkItem.line_id == line.id).order_by(WorkItem.seq)
    ).all()
    served = sum(1 for i in items if i.status == "served")
    in_progress = sum(1 for i in items if i.status in ACTIVE_ITEM_STATES)
    return {
        "id": line.id,
        "line_no": line.line_no,
        "round_id": line.round_id,
        "dish_code": line.dish_code,
        "dish_name": line.dish_name_snapshot,
        "spec": json.loads(line.spec_snapshot),
        "spec_text": line.spec_text,
        "unit_price": line.unit_price,
        "qty": line.qty,
        "original_qty": line.original_qty,
        "remark": line.remark,
        "status": line.status,
        "served_qty": served,
        "in_progress_qty": in_progress,
        "items": [item_out(db, i) for i in items],
    }


def round_out(db, rnd: OrderRound) -> dict:
    lines = db.scalars(
        select(OrderLine).where(OrderLine.round_id == rnd.id).order_by(OrderLine.line_no)
    ).all()
    return {
        "id": rnd.id,
        "round_no": rnd.round_no,
        "dispatch_policy": rnd.dispatch_policy,
        "status": rnd.status,
        "created_at": rnd.created_at,
        "ended_at": rnd.ended_at,
        "lines": [line_out(db, l) for l in lines],
    }


def session_out(db, s: DiningSession, now: int) -> dict:
    rounds = db.scalars(
        select(OrderRound)
        .where(OrderRound.session_id == s.id)
        .order_by(OrderRound.round_no)
    ).all()
    items = db.scalars(
        select(WorkItem).where(WorkItem.session_id == s.id)
    ).all()
    # 顾客尚未收到：仍在流程中的份 + 转处置（永远收不到）的份
    not_received = [
        item_out(db, i)
        for i in items
        if i.status in ACTIVE_ITEM_STATES or i.status == "disposal"
    ]
    return {
        "id": s.id,
        "code": s.code,
        "physical_table_no": s.physical_table_no,
        "status": s.status,
        "created_at": s.created_at,
        "ended_at": s.ended_at,
        "sim_now": now,
        "rounds": [round_out(db, r) for r in rounds],
        "not_received_count": len(not_received),
        "not_received": not_received,
    }


def disposal_out(db, t: DisposalTask) -> dict:
    item = db.get(WorkItem, t.work_item_id)
    line = db.get(OrderLine, item.line_id)
    confirmer = db.get(Staff, t.confirmed_by) if t.confirmed_by else None
    return {
        "id": t.id,
        "work_item_code": item.code,
        "line_no": line.line_no,
        "session_code": db.get(DiningSession, t.session_id).code,
        "reason": t.reason,
        "status": t.status,
        "created_at": t.created_at,
        "confirmed_at": t.confirmed_at,
        "confirmed_by": confirmer.name if confirmer else None,
        "note": t.note,
    }


# ---------------- 外带分袋 / 封签 / 领取 ----------------

def box_out(db, b: TakeawayBox) -> dict:
    diner = db.get(TakeawayDiner, b.diner_id)
    bag = db.get(TakeawayBag, b.current_bag_id) if b.current_bag_id else None
    return {
        "id": b.id,
        "box_code": b.box_code,
        "diner_no": diner.diner_no,
        "diner_name": diner.name,
        "temp_attr": b.temp_attr,
        "dish_name": b.dish_name,
        "dish_code": b.dish_code,
        "status": b.status,
        "current_bag_id": b.current_bag_id,
        "current_bag_label": bag.label if bag else None,
        "packed_at": b.packed_at,
        "delivered_at": b.delivered_at,
    }


def seal_out(s: Seal) -> dict:
    return {
        "id": s.id,
        "seal_code": s.seal_code,
        "bag_id": s.bag_id,
        "status": s.status,
        "kind": s.kind,
        "void_reason": s.void_reason,
        "created_at": s.created_at,
        "voided_at": s.voided_at,
    }


def bag_out(db, bag: TakeawayBag) -> dict:
    boxes = db.scalars(
        select(TakeawayBox)
        .where(TakeawayBox.current_bag_id == bag.id)
        .order_by(TakeawayBox.id)
    ).all()
    seals = db.scalars(
        select(Seal).where(Seal.bag_id == bag.id).order_by(Seal.id)
    ).all()
    active = next((s for s in seals if s.status == "active"), None)
    temps = sorted({b.temp_attr for b in boxes})
    return {
        "id": bag.id,
        "bag_no": bag.bag_no,
        "plan_seq": bag.plan_seq,
        "label": bag.label,
        "strategy": bag.strategy,
        "status": bag.status,
        "needs_divider": bag.needs_divider,
        "divider_attached": bag.divider_attached,
        "max_boxes": bag.max_boxes,
        "box_count": len(boxes),
        "temps": temps,
        "mixed_temp": len(temps) == 2,
        "sealed_at": bag.sealed_at,
        "delivered_at": bag.delivered_at,
        "active_seal": seal_out(active) if active else None,
        "seal_history": [seal_out(s) for s in seals],
        "boxes": [box_out(db, b) for b in boxes],
    }


def grant_out(g: PickupGrant) -> dict:
    return {
        "id": g.id,
        "diner_id": g.diner_id,
        "grant_name": g.grant_name,
        "scope": g.scope,
        "revoked_at": g.revoked_at,
        "active": g.revoked_at is None,
    }


def todo_out(db, t: TakeawayTodo) -> dict:
    bag = db.get(TakeawayBag, t.ref_bag_id) if t.ref_bag_id else None
    return {
        "id": t.id,
        "kind": t.kind,
        "status": t.status,
        "detail": t.detail,
        "ref_bag_id": t.ref_bag_id,
        "ref_bag_label": bag.label if bag else None,
        "ref_box_code": t.ref_box_code,
        "created_at": t.created_at,
        "resolved_at": t.resolved_at,
        "resolved_note": t.resolved_note,
    }


def pickup_record_out(r: PickupRecord) -> dict:
    return {
        "id": r.id,
        "claimer": r.claimer,
        "bag_ids": json.loads(r.bag_ids),
        "bag_labels": json.loads(r.bag_codes),
        "result": json.loads(r.result),
        "note": r.note,
        "created_at": r.created_at,
    }


def plan_out(db, plan) -> dict:
    entries = db.scalars(
        select(PackingPlanEntry).where(PackingPlanEntry.plan_id == plan.id)
    ).all()
    box_by_id = {b.id: b for b in db.scalars(
        select(TakeawayBox).where(TakeawayBox.order_id == plan.order_id)).all()}
    bags: dict = {}
    for e in entries:
        bags.setdefault(e.plan_bag_seq, []).append(box_by_id[e.box_id].box_code)
    return {
        "id": plan.id,
        "strategy": plan.strategy,
        "bag_count": plan.bag_count,
        "divider_count": plan.divider_count,
        "bags": [{"plan_seq": seq, "box_codes": sorted(bags[seq])}
                 for seq in sorted(bags)],
    }


def takeaway_order_out(db, order: TakeawayOrder, now: int) -> dict:
    diners = db.scalars(
        select(TakeawayDiner)
        .where(TakeawayDiner.order_id == order.id)
        .order_by(TakeawayDiner.diner_no)
    ).all()
    boxes = db.scalars(
        select(TakeawayBox)
        .where(TakeawayBox.order_id == order.id)
        .order_by(TakeawayBox.id)
    ).all()
    bags = db.scalars(
        select(TakeawayBag)
        .where(TakeawayBag.order_id == order.id)
        .order_by(TakeawayBag.bag_no)
    ).all()
    plans = db.scalars(
        select(PackingPlan).where(PackingPlan.order_id == order.id)
    ).all()
    grants = db.scalars(
        select(PickupGrant).where(PickupGrant.order_id == order.id)
    ).all()
    todos = db.scalars(
        select(TakeawayTodo)
        .where(TakeawayTodo.order_id == order.id)
        .order_by(TakeawayTodo.id.desc())
    ).all()
    records = db.scalars(
        select(PickupRecord)
        .where(PickupRecord.order_id == order.id)
        .order_by(PickupRecord.id)
    ).all()

    # 耗材对账：计划 vs 实际
    divider_used = sum(1 for g in bags if g.divider_attached)
    return {
        "id": order.id,
        "code": order.code,
        "title": order.title,
        "status": order.status,
        "strategy": order.strategy,
        "plan_locked_at": order.plan_locked_at,
        "created_at": order.created_at,
        "closed_at": order.closed_at,
        "sim_now": now,
        "diners": [
            {"id": d.id, "diner_no": d.diner_no, "name": d.name,
             "pickup_mode": d.pickup_mode, "authorized_pickup": d.authorized_pickup}
            for d in diners
        ],
        "boxes": [box_out(db, b) for b in boxes],
        "bags": [bag_out(db, g) for g in bags],
        "plans": [plan_out(db, p) for p in plans],
        "grants": [grant_out(g) for g in grants],
        "todos": [todo_out(db, t) for t in todos],
        "pickup_records": [pickup_record_out(r) for r in records],
        "material_usage": {
            "bag_total": len(bags),
            "divider_total": divider_used,
            "seal_total": db.query(Seal).filter_by(order_id=order.id).count(),
            "active_seal_total": db.query(Seal).filter_by(
                order_id=order.id, status="active").count(),
            "voided_seal_total": db.query(Seal).filter_by(
                order_id=order.id, status="voided").count(),
        },
        "fulfillment": tk.diner_fulfillment(db, order.id),
    }
