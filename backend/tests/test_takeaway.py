"""外带分袋 / 封签复核 / 领取场景测试。

覆盖题面全部要点：
- 两种装法真实盒到袋分配与耗材对照（按人 3 袋 3 组件 vs 按冷热 2 袋 0 组件）；
- 六盒总数与逐人归属；草稿不动实物、逐盒扫码才移位；
- 逐盒扫码、隔温组件强制、容量上限、错装拦截与强制登记；
- 封签不可原地改写、漏装开封废签重封、同盒唯一有效封袋、旧封签重现、未知封签查原袋；
- 破袋换袋、冷袋丢失、只接一袋、临时改各领各的、两人争同袋待办；
- 领取核验当前封签/授权范围/实际袋集合，逐人推导尚欠盒；交出不可远程回台。
"""
from concurrent.futures import ThreadPoolExecutor

from tests.conftest import h

DEMO_CODE = "TK-DEMO"
PICKUP_PERSON = "骆霞"


# ---------------- 辅助函数 ----------------

def demo_order(client, token):
    rows = client.get("/api/takeaway/orders", headers=h(token)).json()
    return next(o for o in rows if o["code"] == DEMO_CODE)


def create_order(client, token, diners, title="自定义外带单"):
    r = client.post("/api/takeaway/orders", json={"title": title, "diners": diners},
                    headers=h(token))
    assert r.status_code == 200, r.text
    return r.json()


def three_diner_payload():
    return [
        {"name": "顾岚", "pickup_mode": "shared", "authorized_pickup": PICKUP_PERSON,
         "boxes": [
             {"box_code": "H-101", "temp_attr": "hot", "dish_code": "XH01", "dish_name": "星焰小炒皇"},
             {"box_code": "C-201", "temp_attr": "cold", "dish_code": "BG05", "dish_name": "冰霜鲜果杯"},
         ]},
        {"name": "岑远", "pickup_mode": "shared", "authorized_pickup": PICKUP_PERSON,
         "boxes": [
             {"box_code": "H-102", "temp_attr": "hot", "dish_code": "TL03", "dish_name": "铁板黑椒牛柳"},
             {"box_code": "C-202", "temp_attr": "cold", "dish_code": "DH06", "dish_name": "招牌手作豆花"},
         ]},
        {"name": "温棠", "pickup_mode": "shared", "authorized_pickup": PICKUP_PERSON,
         "boxes": [
             {"box_code": "H-103", "temp_attr": "hot", "dish_code": "SH04", "dish_name": "山泉老火汤"},
             {"box_code": "C-203", "temp_attr": "cold", "dish_code": "BG05", "dish_name": "冰霜鲜果杯"},
         ]},
    ]


def gen_plans(client, token, oid):
    r = client.post(f"/api/takeaway/orders/{oid}/plans", headers=h(token, "plan"))
    assert r.status_code == 200, r.text
    return r.json()


def commit(client, token, oid, strategy):
    r = client.post(f"/api/takeaway/orders/{oid}/commit", json={"strategy": strategy},
                    headers=h(token, f"commit-{strategy}"))
    assert r.status_code == 200, r.text
    return client.get(f"/api/takeaway/orders/{oid}", headers=h(token)).json()


def plan_seq_map(order, strategy):
    plan = next(p for p in order["plans"] if p["strategy"] == strategy)
    return {b["plan_seq"]: sorted(b["box_codes"]) for b in plan["bags"]}


def pack_and_seal(client, token, order, strategy, idem_prefix="k"):
    """按计划逐盒扫码、按需加隔温组件、逐袋封签，返回完成后的订单详情。"""
    oid = order["id"]
    order = commit(client, token, oid, strategy)
    seq_map = plan_seq_map(order, strategy)
    for bag in order["bags"]:
        for code in seq_map[bag["plan_seq"]]:
            r = client.post(f"/api/takeaway/bags/{bag['id']}/scan",
                            json={"box_code": code}, headers=h(token, f"{idem_prefix}-scan-{code}"))
            assert r.status_code == 200, r.text
        if bag["needs_divider"]:
            r = client.post(f"/api/takeaway/bags/{bag['id']}/divider", json={"note": ""},
                            headers=h(token, f"{idem_prefix}-div-{bag['id']}"))
            assert r.status_code == 200, r.text
        r = client.post(f"/api/takeaway/bags/{bag['id']}/seal",
                        headers=h(token, f"{idem_prefix}-seal-{bag['id']}"))
        assert r.status_code == 200, r.text
    return client.get(f"/api/takeaway/orders/{oid}", headers=h(token)).json()


_collect_seq = 0


def collect(client, token, oid, bag_ids, claimer, note=""):
    global _collect_seq
    _collect_seq += 1
    return client.post(f"/api/takeaway/orders/{oid}/collect",
                       json={"bag_ids": bag_ids, "claimer": claimer, "note": note},
                       headers=h(token, f"collect-{_collect_seq}"))


def open_todo_kinds(order):
    return [t["kind"] for t in order["todos"] if t["status"] == "open"]


# ---------------- 基础数据 ----------------

def test_demo_order_six_boxes_three_diners(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    assert order["status"] == "draft"
    assert len(order["diners"]) == 3
    assert len(order["boxes"]) == 6
    codes = sorted(b["box_code"] for b in order["boxes"])
    assert codes == ["C-201", "C-202", "C-203", "H-101", "H-102", "H-103"]
    # 每位食客恰好 1 热盒 1 冷盒
    for d in order["diners"]:
        own = [b for b in order["boxes"] if b["diner_no"] == d["diner_no"]]
        assert sorted(b["temp_attr"] for b in own) == ["cold", "hot"]
        assert all(b["status"] == "unpacked" and b["current_bag_id"] is None for b in own)
    # 共同领取人授权
    shared = [g for g in order["grants"] if g["scope"] == "shared" and g["active"]]
    assert {g["grant_name"] for g in shared} == {PICKUP_PERSON}


def test_duplicate_box_code_rejected_at_creation(client, tokens):
    payload = [{
        "name": "甲", "pickup_mode": "shared", "authorized_pickup": PICKUP_PERSON,
        "boxes": [
            {"box_code": "DUP-1", "temp_attr": "hot", "dish_name": "菜A"},
            {"box_code": "DUP-1", "temp_attr": "cold", "dish_name": "菜B"},
        ],
    }]
    r = client.post("/api/takeaway/orders", json={"title": "重复盒码", "diners": payload},
                    headers=h(tokens["packer_a"]))
    assert r.status_code == 409 and "重复盒码" in r.json()["detail"]


# ---------------- 两种装法与耗材 ----------------

def test_plan_materials_by_person_vs_by_temp(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    plans = gen_plans(client, tokens["packer_a"], order["id"])

    person, temp = plans["by_person"], plans["by_temp"]
    # 按人：3 袋，每袋冷热各一 → 3 个隔温组件
    assert person["bag_count"] == 3 and person["divider_count"] == 3
    assert all(b["needs_divider"] for b in person["bags"])
    # 按冷热：2 袋，纯热/纯冷 → 0 组件，省耗材但每人订单跨袋
    assert temp["bag_count"] == 2 and temp["divider_count"] == 0
    assert not any(b["needs_divider"] for b in temp["bags"])
    hot = next(b for b in temp["bags"] if "HOT" in b["label"])
    cold = next(b for b in temp["bags"] if "COLD" in b["label"])
    assert sorted(hot["box_codes"]) == ["H-101", "H-102", "H-103"]
    assert sorted(cold["box_codes"]) == ["C-201", "C-202", "C-203"]

    # 草稿只安排装法，不改变实物位置：仍无袋、盒仍 unpacked
    detail = client.get(f"/api/takeaway/orders/{order['id']}",
                        headers=h(tokens["packer_a"])).json()
    assert detail["bags"] == []
    assert all(b["status"] == "unpacked" for b in detail["boxes"])


def test_commit_creates_empty_bags_without_moving_boxes(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = commit(client, tokens["packer_a"], order["id"], "by_person")
    assert detail["status"] == "packing" and detail["strategy"] == "by_person"
    assert len(detail["bags"]) == 3 and all(b["status"] == "open" for b in detail["bags"])
    # 建袋是耗材出库，但盒还没扫码，实物未移动
    assert detail["material_usage"]["bag_total"] == 3
    assert all(b["current_bag_id"] is None and b["status"] == "unpacked"
               for b in detail["boxes"])
    # 已提交不能再改草稿
    r = client.post(f"/api/takeaway/orders/{order['id']}/plans",
                    headers=h(tokens["packer_a"]))
    assert r.status_code == 409


# ---------------- 扫码 / 隔温 / 容量 / 错装 ----------------

def test_mixed_temp_bag_requires_divider_before_seal(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = commit(client, tokens["packer_a"], order["id"], "by_person")
    seq_map = plan_seq_map(detail, "by_person")
    bag = detail["bags"][0]
    for code in seq_map[bag["plan_seq"]]:
        client.post(f"/api/takeaway/bags/{bag['id']}/scan", json={"box_code": code},
                    headers=h(tokens["packer_a"]))
    # 冷热同袋却无隔温组件：拒绝封签
    r = client.post(f"/api/takeaway/bags/{bag['id']}/seal", headers=h(tokens["packer_a"]))
    assert r.status_code == 409 and "隔温组件" in r.json()["detail"]
    # 加装合格组件后可封
    r = client.post(f"/api/takeaway/bags/{bag['id']}/divider", json={"note": ""},
                    headers=h(tokens["packer_a"]))
    assert r.status_code == 200 and r.json()["divider_attached"] is True
    r = client.post(f"/api/takeaway/bags/{bag['id']}/seal", headers=h(tokens["packer_a"]))
    assert r.status_code == 200 and r.json()["status"] == "active"


def test_capacity_splits_group_and_blocks_fourth_box(client, tokens):
    # 单一食客 4 个热盒：按冷热装时 HOT 组超 3 盒必须切袋
    payload = [{
        "name": "大胃", "pickup_mode": "shared", "authorized_pickup": PICKUP_PERSON,
        "boxes": [
            {"box_code": f"HH-{i}", "temp_attr": "hot", "dish_name": f"热菜{i}"}
            for i in range(1, 5)
        ],
    }]
    order = create_order(client, tokens["packer_a"], payload)
    plans = gen_plans(client, tokens["packer_a"], order["id"])
    hot_bags = [b for b in plans["by_temp"]["bags"] if "HOT" in b["label"]]
    assert plans["by_temp"]["bag_count"] == 2
    assert sorted(len(b["box_codes"]) for b in hot_bags) == [1, 3]

    detail = commit(client, tokens["packer_a"], order["id"], "by_temp")
    full_bag = next(b for b in detail["bags"] if b["plan_seq"] == 1)
    seq_map = plan_seq_map(detail, "by_temp")
    for code in seq_map[1]:  # 装满 3 盒
        client.post(f"/api/takeaway/bags/{full_bag['id']}/scan", json={"box_code": code},
                    headers=h(tokens["packer_a"]))
    # 强制把第 4 盒（本属第 2 袋）塞进已满的第 1 袋：容量拦截
    extra = seq_map[2][0]
    r = client.post(f"/api/takeaway/bags/{full_bag['id']}/scan",
                    json={"box_code": extra, "force": True}, headers=h(tokens["packer_a"]))
    assert r.status_code == 409 and "上限" in r.json()["detail"]


def test_mispack_blocked_then_force_registers_todo(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = commit(client, tokens["packer_a"], order["id"], "by_temp")
    hot_bag = next(b for b in detail["bags"] if b["label"] == "HOT")
    # C-201 是冷盒，按计划应进 COLD 袋，扫进 HOT 袋即错装
    r = client.post(f"/api/takeaway/bags/{hot_bag['id']}/scan",
                    json={"box_code": "C-201"}, headers=h(tokens["packer_a"]))
    assert r.status_code == 409 and "错装" in r.json()["detail"]
    # 经理强制错装：成功但留 mispack 待办
    r = client.post(f"/api/takeaway/bags/{hot_bag['id']}/scan",
                    json={"box_code": "C-201", "force": True}, headers=h(tokens["manager"]))
    assert r.status_code == 200
    detail = client.get(f"/api/takeaway/orders/{order['id']}",
                        headers=h(tokens["manager"])).json()
    assert "mispack" in open_todo_kinds(detail)


def test_unknown_box_scan_registers_duplicate_todo(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = commit(client, tokens["packer_a"], order["id"], "by_temp")
    bag = detail["bags"][0]
    r = client.post(f"/api/takeaway/bags/{bag['id']}/scan",
                    json={"box_code": "GHOST-999"}, headers=h(tokens["packer_a"]))
    assert r.status_code == 404
    detail = client.get(f"/api/takeaway/orders/{order['id']}",
                        headers=h(tokens["packer_a"])).json()
    assert "duplicate_box" in open_todo_kinds(detail)


# ---------------- 封签复核 / 开封重封 / 唯一位置 ----------------

def test_full_packing_unique_position_and_one_active_seal_per_bag(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = pack_and_seal(client, tokens["packer_a"], order, "by_person")
    assert len(detail["bags"]) == 3
    for bag in detail["bags"]:
        assert bag["status"] == "sealed" and bag["active_seal"] is not None
        assert len([s for s in bag["seal_history"] if s["status"] == "active"]) == 1
    # 每盒唯一位置：6 盒各在一个袋，无重复
    located = [b for b in detail["boxes"] if b["current_bag_id"] is not None]
    assert len(located) == 6 and len({b["id"] for b in located}) == 6
    occupancy = {}
    for b in detail["boxes"]:
        occupancy.setdefault(b["current_bag_id"], []).append(b["box_code"])
    assert all(len(v) <= 3 for v in occupancy.values())
    assert detail["material_usage"]["active_seal_total"] == 3


def test_sealed_box_cannot_enter_second_bag_until_reopened(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = commit(client, tokens["packer_a"], order["id"], "by_person")
    seq_map = plan_seq_map(detail, "by_person")
    p1, p2 = detail["bags"][0], detail["bags"][1]
    # 两个袋都扫码装盒；只封 P1，P2 保持打开
    for bag in (p1, p2):
        for code in seq_map[bag["plan_seq"]]:
            client.post(f"/api/takeaway/bags/{bag['id']}/scan", json={"box_code": code},
                        headers=h(tokens["packer_a"]))
        client.post(f"/api/takeaway/bags/{bag['id']}/divider", json={"note": ""},
                    headers=h(tokens["packer_a"]))
    client.post(f"/api/takeaway/bags/{p1['id']}/seal", headers=h(tokens["packer_a"]))
    box_code = seq_map[p1["plan_seq"]][0]
    # P1 的盒已在有效封袋：打开的 P2 也不能接收它
    r = client.post(f"/api/takeaway/bags/{p2['id']}/scan",
                    json={"box_code": box_code, "force": True}, headers=h(tokens["packer_a"]))
    assert r.status_code == 409 and "有效封袋" in r.json()["detail"]
    # 开封 P1 后盒回到可调整态；跨计划袋移动属错装，需经理强制，移动后 P1 不再含该盒
    client.post(f"/api/takeaway/bags/{p1['id']}/reopen", json={"note": "调整"},
                headers=h(tokens["packer_a"]))
    r = client.post(f"/api/takeaway/bags/{p2['id']}/scan",
                    json={"box_code": box_code, "force": True}, headers=h(tokens["manager"]))
    assert r.status_code == 200
    detail = client.get(f"/api/takeaway/orders/{order['id']}",
                        headers=h(tokens["packer_a"])).json()
    box = next(b for b in detail["boxes"] if b["box_code"] == box_code)
    assert box["current_bag_id"] == p2["id"]
    p1_now = next(b for b in detail["bags"] if b["id"] == p1["id"])
    assert box_code not in [x["box_code"] for x in p1_now["boxes"]]
    assert "mispack" in open_todo_kinds(detail)


def test_reopen_voids_seal_and_reseal_issues_new_code(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = pack_and_seal(client, tokens["packer_a"], order, "by_person")
    bag = detail["bags"][0]
    old_code = bag["active_seal"]["seal_code"]

    r = client.post(f"/api/takeaway/bags/{bag['id']}/reopen", json={"note": "漏装补盒"},
                    headers=h(tokens["packer_a"]))
    assert r.status_code == 200 and r.json()["status"] == "opened"
    detail = client.get(f"/api/takeaway/orders/{order['id']}",
                        headers=h(tokens["packer_a"])).json()
    bag = next(b for b in detail["bags"] if b["id"] == bag["id"])
    assert bag["active_seal"] is None
    old_seal = next(s for s in bag["seal_history"] if s["seal_code"] == old_code)
    assert old_seal["status"] == "voided" and old_seal["void_reason"] == "reopen"
    assert "reopen" in open_todo_kinds(detail)

    # 重封发新签号，旧签号不复活，仍只有一个有效封签
    r = client.post(f"/api/takeaway/bags/{bag['id']}/seal", headers=h(tokens["packer_a"]))
    new_code = r.json()["seal_code"]
    assert new_code != old_code and r.json()["kind"] == "reseal"
    detail = client.get(f"/api/takeaway/orders/{order['id']}",
                        headers=h(tokens["packer_a"])).json()
    bag = next(b for b in detail["bags"] if b["id"] == bag["id"])
    actives = [s for s in bag["seal_history"] if s["status"] == "active"]
    assert len(actives) == 1 and actives[0]["seal_code"] == new_code


def test_stale_seal_reappearance_points_to_current_seal(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = pack_and_seal(client, tokens["packer_a"], order, "by_person")
    bag = detail["bags"][0]
    old_code = bag["active_seal"]["seal_code"]
    client.post(f"/api/takeaway/bags/{bag['id']}/reopen", json={"note": "x"},
                headers=h(tokens["packer_a"]))
    new_code = client.post(f"/api/takeaway/bags/{bag['id']}/seal",
                           headers=h(tokens["packer_a"])).json()["seal_code"]
    # 旧封签重现：判无效并指回原袋当前有效封签，不另造新签
    r = client.post(f"/api/takeaway/orders/{order['id']}/verify-seal",
                    json={"seal_code": old_code}, headers=h(tokens["packer_a"]))
    body = r.json()
    assert body["valid"] is False and body["reason"] == "voided"
    assert body["current_seal"] == new_code
    detail = client.get(f"/api/takeaway/orders/{order['id']}",
                        headers=h(tokens["packer_a"])).json()
    assert "stale_seal" in open_todo_kinds(detail)


def test_unknown_seal_lookup_does_not_create_seal(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    before = order["material_usage"]["seal_total"]
    r = client.post(f"/api/takeaway/orders/{order['id']}/verify-seal",
                    json={"seal_code": "SEAL-FAKE-000"}, headers=h(tokens["packer_a"]))
    assert r.json()["valid"] is False and r.json()["reason"] == "unknown"
    detail = client.get(f"/api/takeaway/orders/{order['id']}",
                        headers=h(tokens["packer_a"])).json()
    # 没有另造可能同时有效的封签
    assert detail["material_usage"]["seal_total"] == before
    assert "seal_unknown" in open_todo_kinds(detail)


def test_idempotent_seal_repost_creates_one_seal(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = commit(client, tokens["packer_a"], order["id"], "by_temp")
    bag = next(b for b in detail["bags"] if b["label"] == "HOT")
    seq_map = plan_seq_map(detail, "by_temp")
    for code in seq_map[bag["plan_seq"]]:
        client.post(f"/api/takeaway/bags/{bag['id']}/scan", json={"box_code": code},
                    headers=h(tokens["packer_a"]))
    r1 = client.post(f"/api/takeaway/bags/{bag['id']}/seal", headers=h(tokens["packer_a"], "dup"))
    r2 = client.post(f"/api/takeaway/bags/{bag['id']}/seal", headers=h(tokens["packer_a"], "dup"))
    assert r1.json()["seal_code"] == r2.json()["seal_code"]
    detail = client.get(f"/api/takeaway/orders/{order['id']}",
                        headers=h(tokens["packer_a"])).json()
    bag = next(b for b in detail["bags"] if b["id"] == bag["id"])
    assert len(bag["seal_history"]) == 1


# ---------------- 领取：核验、逐人交齐、不可回台 ----------------

def test_by_temp_collect_hot_only_all_cold_owed_then_complete(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = pack_and_seal(client, tokens["packer_a"], order, "by_temp")
    hot_bag = next(b for b in detail["bags"] if b["label"] == "HOT")
    cold_bag = next(b for b in detail["bags"] if b["label"] == "COLD")

    # 只交热袋：三人的冷盒都还欠着
    r = collect(client, tokens["packer_a"], order["id"], [hot_bag["id"]], PICKUP_PERSON)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["order"]["status"] == "partial"
    for row in body["record"]["result"]:
        assert row["complete"] is False
        assert row["owed_boxes"] == [f"C-20{row['diner_no']}"]
        assert row["delivered_boxes"] == [f"H-10{row['diner_no']}"]
        assert row["depends_on_bags"] == ["COLD", "HOT"]  # 每人订单跨两袋
    assert "partial_pickup" in open_todo_kinds(body["order"])

    # 已交出的袋不能靠取消远程回台，也不能重复领
    r2 = collect(client, tokens["packer_a"], order["id"], [hot_bag["id"]], PICKUP_PERSON)
    assert r2.status_code == 409 and "已交出" in r2.json()["detail"]

    # 再交冷袋：逐人全部交齐
    r3 = collect(client, tokens["packer_a"], order["id"], [cold_bag["id"]], PICKUP_PERSON)
    assert r3.status_code == 200
    assert all(row["complete"] for row in r3.json()["record"]["result"])
    assert r3.json()["order"]["status"] == "collected"


def test_collect_requires_sealed_bag_and_authorized_claimer(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = commit(client, tokens["packer_a"], order["id"], "by_temp")
    bag = detail["bags"][0]
    # 未封签不能交出
    r = collect(client, tokens["packer_a"], order["id"], [bag["id"]], PICKUP_PERSON)
    assert r.status_code == 409 and "非有效封袋" in r.json()["detail"]
    # 封好后，陌生人不在授权范围
    seq_map = plan_seq_map(detail, "by_temp")
    for code in seq_map[bag["plan_seq"]]:
        client.post(f"/api/takeaway/bags/{bag['id']}/scan", json={"box_code": code},
                    headers=h(tokens["packer_a"]))
    client.post(f"/api/takeaway/bags/{bag['id']}/seal", headers=h(tokens["packer_a"]))
    r = collect(client, tokens["packer_a"], order["id"], [bag["id"]], "无名氏")
    assert r.status_code == 403 and "授权范围" in r.json()["detail"]


def test_attribution_correct_beyond_six_count(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = pack_and_seal(client, tokens["packer_a"], order, "by_person")
    ids = [b["id"] for b in detail["bags"]]
    r = collect(client, tokens["packer_a"], order["id"], ids, PICKUP_PERSON)
    assert r.status_code == 200
    result = {row["diner_no"]: row for row in r.json()["record"]["result"]}
    # 不仅总数 6 对上，每人拿到的恰好是自己的两个盒码
    expect = {1: ["C-201", "H-101"], 2: ["C-202", "H-102"], 3: ["C-203", "H-103"]}
    for no, codes in expect.items():
        assert sorted(result[no]["delivered_boxes"]) == sorted(codes)
        assert result[no]["owed_boxes"] == [] and result[no]["complete"] is True


def test_concurrent_collect_same_bag_only_one_wins(client, tokens):
    from fastapi.testclient import TestClient
    from app.main import app

    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = pack_and_seal(client, tokens["packer_a"], order, "by_temp")
    bag = next(b for b in detail["bags"] if b["label"] == "HOT")
    token = tokens["packer_a"]

    def grab(_):
        with TestClient(app) as c:
            r = c.post(f"/api/takeaway/orders/{order['id']}/collect",
                       json={"bag_ids": [bag["id"]], "claimer": PICKUP_PERSON},
                       headers={"Authorization": f"Bearer {token}"})
            return r.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(grab, [0, 1]))
    assert sorted(codes) == [200, 409]  # 同一袋只能被一笔领取交出


# ---------------- 授权模式变更 ----------------

def test_switch_to_self_pickup_shared_claimer_blocked_own_bag_ok(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = pack_and_seal(client, tokens["packer_a"], order, "by_person")
    # 临时改各领各的：共同授权作废、留待办
    r = client.post(f"/api/takeaway/orders/{order['id']}/pickup-mode",
                    json={"mode": "self", "note": "临时改为各自领取"},
                    headers=h(tokens["manager"]))
    assert r.status_code == 200
    assert "pickup_mode_changed" in open_todo_kinds(r.json())
    assert all(g["active"] is False for g in r.json()["grants"] if g["scope"] == "shared")

    p1 = next(b for b in detail["bags"] if b["label"] == "P1")
    # 原共同领取人现在被拒
    r = collect(client, tokens["packer_a"], order["id"], [p1["id"]], PICKUP_PERSON)
    assert r.status_code == 403
    # 食客本人领自己那袋（按人装，袋内全是本人盒）
    r = collect(client, tokens["packer_a"], order["id"], [p1["id"]], "顾岚")
    assert r.status_code == 200
    row = next(x for x in r.json()["record"]["result"] if x["name"] == "顾岚")
    assert row["complete"] is True


def test_self_mode_cross_diner_bag_rejected(client, tokens):
    # 按冷热装的袋跨食客；改各领各的后，整袋交一人必被拒
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = pack_and_seal(client, tokens["packer_a"], order, "by_temp")
    client.post(f"/api/takeaway/orders/{order['id']}/pickup-mode",
                json={"mode": "self"}, headers=h(tokens["manager"]))
    hot_bag = next(b for b in detail["bags"] if b["label"] == "HOT")
    r = collect(client, tokens["packer_a"], order["id"], [hot_bag["id"]], "顾岚")
    assert r.status_code == 403 and "他人盒" in r.json()["detail"]


def test_pickup_mode_roundtrip_restores_shared_grant(client, tokens):
    # 共同 → 各领各 → 恢复共同：原共同领取人重新可领，历史授权留痕不复活
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = pack_and_seal(client, tokens["packer_a"], order, "by_person")
    p1 = next(b for b in detail["bags"] if b["label"] == "P1")
    client.post(f"/api/takeaway/orders/{order['id']}/pickup-mode",
                json={"mode": "self"}, headers=h(tokens["manager"]))
    # 各领各下原共同领取人被拒
    assert collect(client, tokens["packer_a"], order["id"], [p1["id"]],
                   PICKUP_PERSON).status_code == 403
    # 恢复共同领取
    r = client.post(f"/api/takeaway/orders/{order['id']}/pickup-mode",
                    json={"mode": "shared"}, headers=h(tokens["manager"]))
    assert r.status_code == 200
    # 重建了一条新的有效共同授权；历史那条仍是作废留痕
    shared = [g for g in r.json()["grants"] if g["scope"] == "shared"]
    assert any(g["active"] and g["grant_name"] == PICKUP_PERSON for g in shared)
    assert any(not g["active"] for g in shared)
    # 原共同领取人又可领取
    r = collect(client, tokens["packer_a"], order["id"], [p1["id"]], PICKUP_PERSON)
    assert r.status_code == 200


# ---------------- 破袋 / 丢失 / 争议 / 结单 ----------------

def test_broken_bag_replace_and_reseal_keeps_box_attribution(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = pack_and_seal(client, tokens["packer_a"], order, "by_person")
    broken = detail["bags"][0]
    box_codes = sorted(b["box_code"] for b in broken["boxes"])
    old_seal = broken["active_seal"]["seal_code"]

    r = client.post(f"/api/takeaway/bags/{broken['id']}/broken", json={"note": "袋底开裂"},
                    headers=h(tokens["packer_a"]))
    assert r.status_code == 200 and r.json()["kind"] == "bag_broken"
    r = client.post(f"/api/takeaway/bags/{broken['id']}/replace",
                    headers=h(tokens["packer_a"]))
    assert r.status_code == 200
    new_bag = r.json()
    # 新袋袋号递增、计划序号不变，盒归属不丢
    assert new_bag["bag_no"] != broken["bag_no"]
    assert new_bag["plan_seq"] == broken["plan_seq"]
    assert sorted(b["box_code"] for b in new_bag["boxes"]) == box_codes

    # 重新隔温 + 封签（新签号），破袋与旧签保留审计
    client.post(f"/api/takeaway/bags/{new_bag['id']}/divider", json={"note": ""},
                headers=h(tokens["packer_a"]))
    seal = client.post(f"/api/takeaway/bags/{new_bag['id']}/seal",
                       headers=h(tokens["packer_a"])).json()
    assert seal["seal_code"] != old_seal
    detail = client.get(f"/api/takeaway/orders/{order['id']}",
                        headers=h(tokens["packer_a"])).json()
    old = next(b for b in detail["bags"] if b["id"] == broken["id"])
    assert old["status"] == "broken"
    assert all(s["status"] == "voided" for s in old["seal_history"])


def test_missing_cold_bag_leaves_cold_boxes_owed(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = pack_and_seal(client, tokens["packer_a"], order, "by_temp")
    cold_bag = next(b for b in detail["bags"] if b["label"] == "COLD")
    hot_bag = next(b for b in detail["bags"] if b["label"] == "HOT")

    r = client.post(f"/api/takeaway/bags/{cold_bag['id']}/missing",
                    json={"note": "冷袋遗失"}, headers=h(tokens["manager"]))
    assert r.status_code == 200 and r.json()["kind"] == "missing_bag"
    # 丢失的袋不能再交出
    r = collect(client, tokens["packer_a"], order["id"], [cold_bag["id"]], PICKUP_PERSON)
    assert r.status_code == 409
    # 只交热袋：三人冷盒全欠
    r = collect(client, tokens["packer_a"], order["id"], [hot_bag["id"]], PICKUP_PERSON)
    assert r.status_code == 200
    assert all(row["owed_boxes"] == [f"C-20{row['diner_no']}"]
               for row in r.json()["record"]["result"])


def test_dispute_todo_and_close_guard(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = pack_and_seal(client, tokens["packer_a"], order, "by_person")
    bag = detail["bags"][0]
    r = client.post(f"/api/takeaway/orders/{order['id']}/dispute",
                    json={"bag_id": bag["id"], "claimer_a": "甲", "claimer_b": "乙"},
                    headers=h(tokens["packer_a"]))
    assert r.status_code == 200 and r.json()["kind"] == "bag_dispute"
    # 有未决待办不能结单
    r = client.post(f"/api/takeaway/orders/{order['id']}/close", headers=h(tokens["manager"]))
    assert r.status_code == 409 and "待办" in r.json()["detail"]
    # 裁决后仍有未交盒也不能结单
    todo = client.get(f"/api/takeaway/orders/{order['id']}",
                      headers=h(tokens["manager"])).json()["todos"][0]
    client.post(f"/api/takeaway/todos/{todo['id']}/resolve", json={"note": "判归甲"},
                headers=h(tokens["manager"]))
    r = client.post(f"/api/takeaway/orders/{order['id']}/close", headers=h(tokens["manager"]))
    assert r.status_code == 409 and "未交齐" in r.json()["detail"]


def test_close_after_full_delivery_and_todos_resolved(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = pack_and_seal(client, tokens["packer_a"], order, "by_person")
    collect(client, tokens["packer_a"], order["id"],
            [b["id"] for b in detail["bags"]], PICKUP_PERSON)
    # 部分领取会产生待办（一次性全交则无 partial）；本单全交无欠盒，直接可结单
    r = client.post(f"/api/takeaway/orders/{order['id']}/close", headers=h(tokens["manager"]))
    assert r.status_code == 200 and r.json()["status"] == "closed"


# ---------------- 权限 ----------------

def test_runner_cannot_access_takeaway(client, tokens):
    r = client.get("/api/takeaway/orders", headers=h(tokens["runner_a"]))
    assert r.status_code == 403
    r = client.post("/api/takeaway/orders",
                    json={"title": "x", "diners": three_diner_payload()[:1]},
                    headers=h(tokens["runner_a"]))
    assert r.status_code == 403


def test_only_manager_can_report_missing(client, tokens):
    order = demo_order(client, tokens["packer_a"])
    gen_plans(client, tokens["packer_a"], order["id"])
    detail = pack_and_seal(client, tokens["packer_a"], order, "by_temp")
    cold = next(b for b in detail["bags"] if b["label"] == "COLD")
    r = client.post(f"/api/takeaway/bags/{cold['id']}/missing", json={"note": ""},
                    headers=h(tokens["packer_a"]))
    assert r.status_code == 403
