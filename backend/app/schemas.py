from typing import Optional

from pydantic import BaseModel, Field


class LoginIn(BaseModel):
    username: str
    password: str


class DishOut(BaseModel):
    code: str
    name: str
    station: str
    cook_seconds: int
    max_wait_seconds: int
    daily_total: int
    reserved: int
    consumed: int
    available: int
    price: int
    spec_options: dict


class SessionIn(BaseModel):
    physical_table_no: str = Field(min_length=1, max_length=16)


class ConfirmLineIn(BaseModel):
    dish_code: str
    spec: dict
    qty: int = Field(ge=1, le=20)
    remark: str = Field(default="", max_length=256)


class ConfirmIn(BaseModel):
    dispatch_policy: str = Field(default="batch", pattern="^(batch|immediate)$")
    lines: list[ConfirmLineIn] = Field(min_length=1)


class ModifyLineIn(BaseModel):
    qty: Optional[int] = Field(default=None, ge=1, le=20)
    remark: Optional[str] = Field(default=None, max_length=256)


class ItemIdsIn(BaseModel):
    item_ids: list[int] = Field(min_length=1)


class DisposalConfirmIn(BaseModel):
    note: str = Field(default="", max_length=256)


class AdvanceIn(BaseModel):
    seconds: int = Field(ge=1, le=7200)


# ---------------- 外带分袋 / 封签 / 领取 ----------------

class BoxIn(BaseModel):
    box_code: str = Field(min_length=1, max_length=32)
    temp_attr: str = Field(pattern="^(hot|cold)$")
    dish_name: str = Field(min_length=1, max_length=64)
    dish_code: str = Field(default="", max_length=16)


class DinerIn(BaseModel):
    name: str = Field(min_length=1, max_length=32)
    pickup_mode: str = Field(default="shared", pattern="^(shared|self)$")
    authorized_pickup: str = Field(default="", max_length=64)
    boxes: list[BoxIn] = Field(min_length=1)


class TakeawayOrderIn(BaseModel):
    title: str = Field(default="外带单", max_length=64)
    diners: list[DinerIn] = Field(min_length=1)


class CommitPlanIn(BaseModel):
    strategy: str = Field(pattern="^(by_person|by_temp)$")


class ScanBoxIn(BaseModel):
    box_code: str = Field(min_length=1, max_length=32)
    force: bool = False


class NoteIn(BaseModel):
    note: str = Field(default="", max_length=256)


class VerifySealIn(BaseModel):
    seal_code: str = Field(min_length=1, max_length=40)


class CollectIn(BaseModel):
    bag_ids: list[int] = Field(min_length=1)
    claimer: str = Field(min_length=1, max_length=64)
    note: str = Field(default="", max_length=256)


class SwitchModeIn(BaseModel):
    mode: str = Field(pattern="^(shared|self)$")
    note: str = Field(default="", max_length=256)


class DisputeIn(BaseModel):
    bag_id: int
    claimer_a: str = Field(min_length=1, max_length=64)
    claimer_b: str = Field(min_length=1, max_length=64)


class TodoResolveIn(BaseModel):
    note: str = Field(default="", max_length=256)
