"""外带分袋 / 封签复核 / 领取 HTTP 路由。

角色：
- packer（打包员）/ manager：装法、逐盒扫码、隔温、封签、开封、换袋、报破、领取、核验；
- manager 专属：报失、改授权模式、待办裁决、结单。
所有写操作支持 Idempotency-Key；领域状态机再做一次状态去重，重传不产生重复效果。
"""
import json

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import select

from .clock import get_now
from .database import get_db
from .models import TakeawayOrder
from .schemas import (
    CollectIn,
    CommitPlanIn,
    DisputeIn,
    NoteIn,
    ScanBoxIn,
    SwitchModeIn,
    TakeawayOrderIn,
    TodoResolveIn,
    VerifySealIn,
)
from .security import current_staff
from .serializers import bag_out, takeaway_order_out, todo_out
from .services import takeaway as tk
from .services.domain import DomainError, idem_get, idem_put

router = APIRouter(prefix="/api/takeaway", tags=["takeaway"])

PACKER_ROLES = {"packer", "manager"}


def _require(staff, roles: set[str], action: str):
    if staff.role not in roles:
        raise HTTPException(403, f"无权执行「{action}」，需要角色 {'/'.join(sorted(roles))}")


def _scope(staff) -> str:
    return f"staff:{staff.id}"


def _get_order_or_404(db, order_id: int) -> TakeawayOrder:
    order = db.get(TakeawayOrder, order_id)
    if order is None:
        raise HTTPException(404, "外带单不存在")
    return order


# ---------------- 外带单 ----------------

@router.post("/orders")
def create_order(body: TakeawayOrderIn, staff=Depends(current_staff), db=Depends(get_db)):
    _require(staff, PACKER_ROLES, "创建外带单")
    try:
        order = tk.create_order(db, body.title, body.model_dump()["diners"],
                                get_now(db))
    except DomainError as e:
        raise HTTPException(e.status_code, e.detail)
    db.commit()
    return takeaway_order_out(db, order, get_now(db))


@router.get("/orders")
def list_orders(staff=Depends(current_staff), db=Depends(get_db)):
    _require(staff, PACKER_ROLES, "查看外带单")
    rows = db.scalars(select(TakeawayOrder).order_by(TakeawayOrder.id.desc())).all()
    now = get_now(db)
    return [takeaway_order_out(db, o, now) for o in rows]


@router.get("/orders/{order_id}")
def get_order(order_id: int, staff=Depends(current_staff), db=Depends(get_db)):
    _require(staff, PACKER_ROLES, "查看外带单")
    order = _get_order_or_404(db, order_id)
    return takeaway_order_out(db, order, get_now(db))


# ---------------- 装法草稿 ----------------

@router.post("/orders/{order_id}/plans")
def generate_plans(order_id: int, staff=Depends(current_staff), db=Depends(get_db),
                   idempotency_key: str | None = Header(default=None)):
    _require(staff, PACKER_ROLES, "生成装法草稿")
    cached = idem_get(db, idempotency_key, _scope(staff))
    if cached:
        return cached[1]
    try:
        plans = tk.generate_plans(db, order_id, get_now(db))
    except DomainError as e:
        raise HTTPException(e.status_code, e.detail)
    idem_put(db, idempotency_key, _scope(staff), 200, plans, get_now(db))
    db.commit()
    return plans


@router.post("/orders/{order_id}/commit")
def commit_plan(order_id: int, body: CommitPlanIn, staff=Depends(current_staff),
                db=Depends(get_db), idempotency_key: str | None = Header(default=None)):
    _require(staff, PACKER_ROLES, "提交装法建袋")
    cached = idem_get(db, idempotency_key, _scope(staff))
    if cached:
        return cached[1]
    try:
        order = tk.commit_plan(db, order_id, body.strategy, staff, get_now(db))
    except DomainError as e:
        raise HTTPException(e.status_code, e.detail)
    out = takeaway_order_out(db, order, get_now(db))
    idem_put(db, idempotency_key, _scope(staff), 200, out, get_now(db))
    db.commit()
    return out


# ---------------- 逐盒扫码 / 隔温 / 封签 ----------------

@router.post("/bags/{bag_id}/scan")
def scan_box(bag_id: int, body: ScanBoxIn, staff=Depends(current_staff),
             db=Depends(get_db), idempotency_key: str | None = Header(default=None)):
    _require(staff, PACKER_ROLES, "逐盒扫码入袋")
    cached = idem_get(db, idempotency_key, _scope(staff))
    if cached:
        return cached[1]
    try:
        box = tk.scan_box(db, bag_id, body.box_code, staff, get_now(db), body.force)
    except DomainError as e:
        # 重复盒码等情形领域内已登记待办审计，提交待办后再返回错误（不回滚审计记录）
        db.commit()
        raise HTTPException(e.status_code, e.detail)
    out = {"box_code": box.box_code, "bag_id": bag_id, "status": box.status}
    idem_put(db, idempotency_key, _scope(staff), 200, out, get_now(db))
    db.commit()
    return out


@router.post("/bags/{bag_id}/divider")
def attach_divider(bag_id: int, body: NoteIn, staff=Depends(current_staff),
                   db=Depends(get_db), idempotency_key: str | None = Header(default=None)):
    _require(staff, PACKER_ROLES, "加装隔温组件")
    cached = idem_get(db, idempotency_key, _scope(staff))
    if cached:
        return cached[1]
    try:
        bag = tk.attach_divider(db, bag_id, staff, get_now(db))
    except DomainError as e:
        raise HTTPException(e.status_code, e.detail)
    out = bag_out(db, bag)
    idem_put(db, idempotency_key, _scope(staff), 200, out, get_now(db))
    db.commit()
    return out


@router.post("/bags/{bag_id}/seal")
def seal_bag(bag_id: int, staff=Depends(current_staff), db=Depends(get_db),
             idempotency_key: str | None = Header(default=None)):
    _require(staff, PACKER_ROLES, "复核封签")
    cached = idem_get(db, idempotency_key, _scope(staff))
    if cached:
        return cached[1]
    try:
        seal = tk.seal_bag(db, bag_id, staff, get_now(db))
    except DomainError as e:
        raise HTTPException(e.status_code, e.detail)
    out = {"seal_code": seal.seal_code, "bag_id": bag_id, "status": seal.status,
           "kind": seal.kind}
    idem_put(db, idempotency_key, _scope(staff), 200, out, get_now(db))
    db.commit()
    return out


@router.post("/bags/{bag_id}/reopen")
def reopen_bag(bag_id: int, body: NoteIn, staff=Depends(current_staff),
               db=Depends(get_db), idempotency_key: str | None = Header(default=None)):
    _require(staff, PACKER_ROLES, "漏装开封")
    cached = idem_get(db, idempotency_key, _scope(staff))
    if cached:
        return cached[1]
    try:
        bag = tk.reopen_bag(db, bag_id, staff, get_now(db), body.note)
    except DomainError as e:
        raise HTTPException(e.status_code, e.detail)
    out = bag_out(db, bag)
    idem_put(db, idempotency_key, _scope(staff), 200, out, get_now(db))
    db.commit()
    return out


@router.post("/bags/{bag_id}/broken")
def report_broken(bag_id: int, body: NoteIn, staff=Depends(current_staff),
                  db=Depends(get_db), idempotency_key: str | None = Header(default=None)):
    _require(staff, PACKER_ROLES, "袋破登记")
    cached = idem_get(db, idempotency_key, _scope(staff))
    if cached:
        return cached[1]
    try:
        todo = tk.report_broken_bag(db, bag_id, staff, get_now(db), body.note)
    except DomainError as e:
        raise HTTPException(e.status_code, e.detail)
    out = todo_out(db, todo)
    idem_put(db, idempotency_key, _scope(staff), 200, out, get_now(db))
    db.commit()
    return out


@router.post("/bags/{bag_id}/replace")
def replace_bag(bag_id: int, staff=Depends(current_staff), db=Depends(get_db),
                idempotency_key: str | None = Header(default=None)):
    _require(staff, PACKER_ROLES, "破袋换袋")
    cached = idem_get(db, idempotency_key, _scope(staff))
    if cached:
        return cached[1]
    try:
        new_bag = tk.replace_broken_bag(db, bag_id, staff, get_now(db))
    except DomainError as e:
        raise HTTPException(e.status_code, e.detail)
    out = bag_out(db, new_bag)
    idem_put(db, idempotency_key, _scope(staff), 200, out, get_now(db))
    db.commit()
    return out


@router.post("/bags/{bag_id}/missing")
def report_missing(bag_id: int, body: NoteIn, staff=Depends(current_staff),
                   db=Depends(get_db), idempotency_key: str | None = Header(default=None)):
    _require(staff, {"manager"}, "冷袋报失")
    cached = idem_get(db, idempotency_key, _scope(staff))
    if cached:
        return cached[1]
    try:
        todo = tk.report_missing_bag(db, bag_id, staff, get_now(db), body.note)
    except DomainError as e:
        raise HTTPException(e.status_code, e.detail)
    out = todo_out(db, todo)
    idem_put(db, idempotency_key, _scope(staff), 200, out, get_now(db))
    db.commit()
    return out


# ---------------- 封签核验 / 授权 / 争议 ----------------

@router.post("/orders/{order_id}/verify-seal")
def verify_seal(order_id: int, body: VerifySealIn, staff=Depends(current_staff),
                db=Depends(get_db)):
    _require(staff, PACKER_ROLES, "封签核验")
    try:
        result = tk.verify_seal(db, order_id, body.seal_code, get_now(db))
    except DomainError as e:
        raise HTTPException(e.status_code, e.detail)
    db.commit()
    return result


@router.post("/orders/{order_id}/pickup-mode")
def switch_mode(order_id: int, body: SwitchModeIn, staff=Depends(current_staff),
                db=Depends(get_db), idempotency_key: str | None = Header(default=None)):
    _require(staff, {"manager"}, "改领取授权模式")
    cached = idem_get(db, idempotency_key, _scope(staff))
    if cached:
        return cached[1]
    try:
        order = tk.switch_pickup_mode(db, order_id, staff, get_now(db),
                                      body.mode, body.note)
    except DomainError as e:
        raise HTTPException(e.status_code, e.detail)
    out = takeaway_order_out(db, order, get_now(db))
    idem_put(db, idempotency_key, _scope(staff), 200, out, get_now(db))
    db.commit()
    return out


@router.post("/orders/{order_id}/dispute")
def report_dispute(order_id: int, body: DisputeIn, staff=Depends(current_staff),
                   db=Depends(get_db), idempotency_key: str | None = Header(default=None)):
    _require(staff, PACKER_ROLES, "争袋登记")
    cached = idem_get(db, idempotency_key, _scope(staff))
    if cached:
        return cached[1]
    try:
        todo = tk.report_dispute(db, order_id, body.bag_id, staff, get_now(db),
                                 body.claimer_a, body.claimer_b)
    except DomainError as e:
        raise HTTPException(e.status_code, e.detail)
    out = todo_out(db, todo)
    idem_put(db, idempotency_key, _scope(staff), 200, out, get_now(db))
    db.commit()
    return out


# ---------------- 领取交出 ----------------

@router.post("/orders/{order_id}/collect")
def collect(order_id: int, body: CollectIn, staff=Depends(current_staff),
            db=Depends(get_db), idempotency_key: str | None = Header(default=None)):
    _require(staff, PACKER_ROLES, "领取交出")
    cached = idem_get(db, idempotency_key, _scope(staff))
    if cached:
        return cached[1]
    try:
        record = tk.collect_bags(db, order_id, body.bag_ids, body.claimer,
                                 staff, get_now(db), body.note)
        order = _get_order_or_404(db, order_id)
    except DomainError as e:
        # 各领各跨人袋等拒绝情形可能已登记待办，提交审计后再返回错误
        db.commit()
        raise HTTPException(e.status_code, e.detail)
    out = {
        "record": {
            "id": record.id, "claimer": record.claimer,
            "bag_labels": json.loads(record.bag_codes),
            "result": json.loads(record.result),
        },
        "order": takeaway_order_out(db, order, get_now(db)),
    }
    idem_put(db, idempotency_key, _scope(staff), 200, out, get_now(db))
    db.commit()
    return out


# ---------------- 待办 / 结单 ----------------

@router.post("/todos/{todo_id}/resolve")
def resolve_todo(todo_id: int, body: TodoResolveIn, staff=Depends(current_staff),
                 db=Depends(get_db), idempotency_key: str | None = Header(default=None)):
    _require(staff, {"manager"}, "裁决待办")
    cached = idem_get(db, idempotency_key, _scope(staff))
    if cached:
        return cached[1]
    try:
        todo = tk.resolve_todo(db, todo_id, staff, get_now(db), body.note)
    except DomainError as e:
        raise HTTPException(e.status_code, e.detail)
    out = todo_out(db, todo)
    idem_put(db, idempotency_key, _scope(staff), 200, out, get_now(db))
    db.commit()
    return out


@router.post("/orders/{order_id}/close")
def close_order(order_id: int, staff=Depends(current_staff), db=Depends(get_db),
                idempotency_key: str | None = Header(default=None)):
    _require(staff, {"manager"}, "外带结单")
    cached = idem_get(db, idempotency_key, _scope(staff))
    if cached:
        return cached[1]
    try:
        order = tk.close_order(db, order_id, staff, get_now(db))
    except DomainError as e:
        raise HTTPException(e.status_code, e.detail)
    out = takeaway_order_out(db, order, get_now(db))
    idem_put(db, idempotency_key, _scope(staff), 200, out, get_now(db))
    db.commit()
    return out
