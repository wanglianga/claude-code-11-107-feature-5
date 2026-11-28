import json

from sqlalchemy import select

from .clock import get_now
from .database import session_scope
from .models import Dish, Staff, TakeawayOrder
from .services import takeaway as tk

# 题给外带场景：三位食客，各 1 热盒 + 1 冷盒，共 6 盒；三人授权同一共同领取人。
DEMO_TAKEAWAY_CODE = "TK-DEMO"
DEMO_PICKUP_PERSON = "骆霞"
DEMO_TAKEAWAY = {
    "title": "三食客外带单（各一热盒一冷盒）",
    "diners": [
        {
            "name": "顾岚", "pickup_mode": "shared", "authorized_pickup": DEMO_PICKUP_PERSON,
            "boxes": [
                {"box_code": "H-101", "temp_attr": "hot", "dish_code": "XH01", "dish_name": "星焰小炒皇"},
                {"box_code": "C-201", "temp_attr": "cold", "dish_code": "BG05", "dish_name": "冰霜鲜果杯"},
            ],
        },
        {
            "name": "岑远", "pickup_mode": "shared", "authorized_pickup": DEMO_PICKUP_PERSON,
            "boxes": [
                {"box_code": "H-102", "temp_attr": "hot", "dish_code": "TL03", "dish_name": "铁板黑椒牛柳"},
                {"box_code": "C-202", "temp_attr": "cold", "dish_code": "DH06", "dish_name": "招牌手作豆花"},
            ],
        },
        {
            "name": "温棠", "pickup_mode": "shared", "authorized_pickup": DEMO_PICKUP_PERSON,
            "boxes": [
                {"box_code": "H-103", "temp_attr": "hot", "dish_code": "SH04", "dish_name": "山泉老火汤"},
                {"box_code": "C-203", "temp_attr": "cold", "dish_code": "BG05", "dish_name": "冰霜鲜果杯"},
            ],
        },
    ],
}

DISHES = [
    {
        "code": "XH01",
        "name": "星焰小炒皇",
        "station": "HOT",
        "cook_seconds": 480,
        "max_wait_seconds": 600,
        "daily_total": 3,
        "price": 4800,
        "spec_options": {"辣度": ["微辣", "标准辣", "加倍辣"], "份量": ["标准份"]},
    },
    {
        "code": "JD02",
        "name": "翡翠水晶饺",
        "station": "STM",
        "cook_seconds": 120,
        "max_wait_seconds": 600,
        "daily_total": 5,
        "price": 2600,
        "spec_options": {"蘸料": ["姜醋", "红油"], "份量": ["标准份", "加量份"]},
    },
    {
        "code": "TL03",
        "name": "铁板黑椒牛柳",
        "station": "HOT",
        "cook_seconds": 420,
        "max_wait_seconds": 480,
        "daily_total": 2,
        "price": 6800,
        "spec_options": {"熟度": ["七分熟", "全熟"], "辣度": ["不辣", "微辣"]},
    },
    {
        "code": "SH04",
        "name": "山泉老火汤",
        "station": "STM",
        "cook_seconds": 600,
 "max_wait_seconds": 900,
        "daily_total": 4,
        "price": 3200,
        "spec_options": {"咸淡": ["清淡", "标准"]},
    },
    {
        "code": "BG05",
        "name": "冰霜鲜果杯",
        "station": "CLD",
        "cook_seconds": 60,
        "max_wait_seconds": 300,
        "daily_total": 6,
        "price": 1800,
        "spec_options": {"甜度": ["三分糖", "标准糖"]},
    },
    {
        "code": "DH06",
        "name": "招牌手作豆花",
        "station": "CLD",
        "cook_seconds": 90,
        "max_wait_seconds": 240,
        "daily_total": 4,
        "price": 1500,
        "spec_options": {"配料": ["红豆", "珍珠", "两者都要"]},
    },
]

STAFF = [
    ("chef_hot", "123456", "贺灶", "chef", "HOT"),
    ("chef_hot2", "123456", "侯焱", "chef", "HOT"),
    ("chef_stm", "123456", "沈蒸", "chef", "STM"),
    ("chef_cld", "123456", "梁凉", "chef", "CLD"),
    ("runner_a", "123456", "阮传", "runner", None),
    ("runner_b", "123456", "饶达", "runner", None),
    ("packer_a", "123456", "包妥", "packer", None),
    ("packer_b", "123456", "封稳", "packer", None),
    ("manager", "123456", "管掌柜", "manager", None),
]


def seed():
    with session_scope() as db:
        if db.scalar(select(Dish).limit(1)) is None:
            for d in DISHES:
                db.add(
                    Dish(
                        code=d["code"],
                        name=d["name"],
                        station=d["station"],
                        cook_seconds=d["cook_seconds"],
                        max_wait_seconds=d["max_wait_seconds"],
                        daily_total=d["daily_total"],
                        reserved=0,
                        consumed=0,
                        price=d["price"],
                        spec_options=json.dumps(d["spec_options"], ensure_ascii=False),
                    )
                )
        existing = {s.username for s in db.scalars(select(Staff)).all()}
        for username, pw, name, role, station in STAFF:
            if username not in existing:
                db.add(
                    Staff(
                        username=username,
                        password=pw,
                        name=name,
                        role=role,
                        station=station,
                    )
                )
        now = get_now(db)
        # 题给三食客六盒外带演示单（固定单号，已存在则不重复建）
        if db.scalar(select(TakeawayOrder).where(
                TakeawayOrder.code == DEMO_TAKEAWAY_CODE)) is None:
            tk.create_order(
                db,
                title=DEMO_TAKEAWAY["title"],
                diners=DEMO_TAKEAWAY["diners"],
                ts=now,
                code=DEMO_TAKEAWAY_CODE,
            )
