"""外带分袋/封签/领取在线端到端冒烟。目标地址取环境变量 BASE（默认 127.0.0.1:8001）。"""
import os
import sys
import httpx

BASE = os.getenv("BASE", "http://127.0.0.1:8001")
c = httpx.Client(base_url=BASE, timeout=10)
PICKUP = "骆霞"


def check(name, cond, detail=""):
    print(("  ✅" if cond else "  ❌"), name, detail)
    if not cond:
        check.failed += 1
check.failed = 0


def login(u):
    r = c.post("/api/auth/login", json={"username": u, "password": "123456"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def j(r):
    return r.json()


pk = login("packer_a")
mgr = login("manager")
runner = login("runner_a")

print("== 1. 种子演示单存在；脚本另建三食客六盒单走完整流程（可重复运行） ==")
seeded = c.get("/api/takeaway/orders", headers=pk).json()
demo = next((o for o in seeded if o["code"] == "TK-DEMO"), None)
check("种子含题给演示单 TK-DEMO", demo is not None and len(demo["boxes"]) == 6)

diners = [
    {"name": "顾岚", "pickup_mode": "shared", "authorized_pickup": PICKUP,
     "boxes": [
         {"box_code": "E-H101", "temp_attr": "hot", "dish_code": "XH01", "dish_name": "星焰小炒皇"},
         {"box_code": "E-C201", "temp_attr": "cold", "dish_code": "BG05", "dish_name": "冰霜鲜果杯"},
     ]},
    {"name": "岑远", "pickup_mode": "shared", "authorized_pickup": PICKUP,
     "boxes": [
         {"box_code": "E-H102", "temp_attr": "hot", "dish_code": "TL03", "dish_name": "铁板黑椒牛柳"},
         {"box_code": "E-C202", "temp_attr": "cold", "dish_code": "DH06", "dish_name": "招牌手作豆花"},
     ]},
    {"name": "温棠", "pickup_mode": "shared", "authorized_pickup": PICKUP,
     "boxes": [
         {"box_code": "E-H103", "temp_attr": "hot", "dish_code": "SH04", "dish_name": "山泉老火汤"},
         {"box_code": "E-C203", "temp_attr": "cold", "dish_code": "BG05", "dish_name": "冰霜鲜果杯"},
     ]},
]
order = c.post("/api/takeaway/orders",
               json={"title": "E2E 三食客外带单", "diners": diners}, headers=pk).json()
oid = order["id"]
check("自建单六盒总数", len(order["boxes"]) == 6)
check("自建单三食客", len(order["diners"]) == 3)
for d in order["diners"]:
    own = [b for b in order["boxes"] if b["diner_no"] == d["diner_no"]]
    check(f"食客{d['diner_no']}各一热一冷",
          sorted(b["temp_attr"] for b in own) == ["cold", "hot"])

print("== 2. 生成两种装法并对照耗材 ==")
plans = c.post(f"/api/takeaway/orders/{oid}/plans", headers=pk).json()
check("按人 3 袋 3 隔温组件",
      plans["by_person"]["bag_count"] == 3 and plans["by_person"]["divider_count"] == 3)
check("按冷热 2 袋 0 隔温组件",
      plans["by_temp"]["bag_count"] == 2 and plans["by_temp"]["divider_count"] == 0)
# 草稿不动实物
order = c.get(f"/api/takeaway/orders/{oid}", headers=pk).json()
check("草稿不改实物位置", order["bags"] == [] and all(b["status"] == "unpacked" for b in order["boxes"]))

print("== 3. 按冷热提交建 2 空袋，逐盒扫码（纯热/纯冷无需隔温）后封签 ==")
c.post(f"/api/takeaway/orders/{oid}/commit", json={"strategy": "by_temp"}, headers=pk)
order = c.get(f"/api/takeaway/orders/{oid}", headers=pk).json()
plan = next(p for p in order["plans"] if p["strategy"] == "by_temp")
seq_map = {b["plan_seq"]: b["box_codes"] for b in plan["bags"]}
seal_codes = {}
for bag in order["bags"]:
    for code in seq_map[bag["plan_seq"]]:
        r = c.post(f"/api/takeaway/bags/{bag['id']}/scan",
                   json={"box_code": code}, headers=pk)
        assert r.status_code == 200, r.text
    r = c.post(f"/api/takeaway/bags/{bag['id']}/seal", headers=pk)
    check(f"袋 {bag['label']} 封签成功", r.status_code == 200, r.text)
    seal_codes[bag["label"]] = r.json()["seal_code"]
order = c.get(f"/api/takeaway/orders/{oid}", headers=pk).json()
check("真实耗材 2 袋 0 组件 2 有效封签",
      order["material_usage"]["bag_total"] == 2
      and order["material_usage"]["divider_total"] == 0
      and order["material_usage"]["active_seal_total"] == 2)

print("== 4. 盒唯一位置：每盒仅在一个袋，合计 6 盒 ==")
located = [b for b in order["boxes"] if b["current_bag_id"]]
check("六盒各有唯一位置", len(located) == 6 and len({b["id"] for b in located}) == 6)

print("== 5. 封签核验：有效通过；伪造号查原袋不另造封签；旧签重现指回当前签 ==")
hot = next(b for b in order["bags"] if b["label"] == "HOT")
r = c.post(f"/api/takeaway/orders/{oid}/verify-seal",
           json={"seal_code": seal_codes["HOT"]}, headers=pk)
check("有效封签核验通过", r.json()["valid"] is True)
before = order["material_usage"]["seal_total"]
r = c.post(f"/api/takeaway/orders/{oid}/verify-seal",
           json={"seal_code": "SEAL-FAKE-999"}, headers=pk)
check("伪造封签判未知且不造新签",
      r.json()["valid"] is False and r.json()["reason"] == "unknown")
order = c.get(f"/api/takeaway/orders/{oid}", headers=pk).json()
check("封签总数未增加", order["material_usage"]["seal_total"] == before)

print("== 6. 只交热袋：三人冷盒都欠着，登记部分领取待办，且热袋不可重复领/取消回台 ==")
cold = next(b for b in order["bags"] if b["label"] == "COLD")
r = c.post(f"/api/takeaway/orders/{oid}/collect",
           json={"bag_ids": [hot["id"]], "claimer": PICKUP}, headers=pk)
check("热袋领取成功", r.status_code == 200, r.text)
body = r.json()
check("订单进入部分领取", body["order"]["status"] == "partial")
# 每位食客的冷盒码按订单实际数据推导，不硬编码
cold_by_diner = {}
for b in order["boxes"]:
    if b["temp_attr"] == "cold":
        cold_by_diner[b["diner_no"]] = b["box_code"]
check("三人冷盒全欠",
      all(row["owed_boxes"] == [cold_by_diner[row["diner_no"]]]
          for row in body["record"]["result"]))
r2 = c.post(f"/api/takeaway/orders/{oid}/collect",
            json={"bag_ids": [hot["id"]], "claimer": PICKUP}, headers=pk)
check("已交袋不能重复领/远程回台", r2.status_code == 409)
# 陌生人无授权
r3 = c.post(f"/api/takeaway/orders/{oid}/collect",
            json={"bag_ids": [cold["id"]], "claimer": "无名氏"}, headers=pk)
check("陌生人被授权拦截", r3.status_code == 403)

print("== 7. 再交冷袋：逐人全部交齐 ==")
r = c.post(f"/api/takeaway/orders/{oid}/collect",
           json={"bag_ids": [cold["id"]], "claimer": PICKUP}, headers=pk)
check("冷袋领取成功", r.status_code == 200)
check("三人全部交齐", all(x["complete"] for x in r.json()["record"]["result"]))
check("订单全部交齐", r.json()["order"]["status"] == "collected")

print("== 8. 破袋换袋 + 旧封签重现：用新建的第二张单验证废签/重封 ==")
# 新建一张按人装的单，制造破袋
diners = [{
    "name": "甲", "pickup_mode": "shared", "authorized_pickup": PICKUP,
    "boxes": [
        {"box_code": "K-H1", "temp_attr": "hot", "dish_name": "热菜"},
        {"box_code": "K-C1", "temp_attr": "cold", "dish_name": "冷菜"},
    ],
}]
o2 = c.post("/api/takeaway/orders", json={"title": "破袋验证单", "diners": diners},
            headers=pk).json()
c.post(f"/api/takeaway/orders/{o2['id']}/plans", headers=pk)
c.post(f"/api/takeaway/orders/{o2['id']}/commit", json={"strategy": "by_person"}, headers=pk)
o2 = c.get(f"/api/takeaway/orders/{o2['id']}", headers=pk).json()
bag = o2["bags"][0]
for code in ["K-H1", "K-C1"]:
    c.post(f"/api/takeaway/bags/{bag['id']}/scan", json={"box_code": code}, headers=pk)
c.post(f"/api/takeaway/bags/{bag['id']}/divider", json={"note": ""}, headers=pk)
old_seal = c.post(f"/api/takeaway/bags/{bag['id']}/seal", headers=pk).json()["seal_code"]
c.post(f"/api/takeaway/bags/{bag['id']}/broken", json={"note": "袋底裂"}, headers=pk)
new_bag = c.post(f"/api/takeaway/bags/{bag['id']}/replace", headers=pk).json()
check("换袋后计划序号不变、盒不丢",
      new_bag["plan_seq"] == bag["plan_seq"]
      and sorted(b["box_code"] for b in new_bag["boxes"]) == ["K-C1", "K-H1"])
c.post(f"/api/takeaway/bags/{new_bag['id']}/divider", json={"note": ""}, headers=pk)
new_seal = c.post(f"/api/takeaway/bags/{new_bag['id']}/seal", headers=pk).json()["seal_code"]
check("重封出新签号且旧签不复用", new_seal != old_seal)
r = c.post(f"/api/takeaway/orders/{o2['id']}/verify-seal",
           json={"seal_code": old_seal}, headers=pk)
check("旧封签重现判作废并指回当前签",
      r.json()["valid"] is False and r.json()["current_seal"] == new_seal)

print("== 9. 权限：传菜员不能进外带接口 ==")
check("runner 被拒", c.get("/api/takeaway/orders", headers=runner).status_code == 403)

print()
print("RESULT:", "ALL PASS" if check.failed == 0 else f"{check.failed} FAILED")
sys.exit(1 if check.failed else 0)
