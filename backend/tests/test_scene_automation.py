"""
Kịch bản TỰ ĐỘNG + nhánh NGƯỢC LẠI + điều kiện PM2.5.
(services/scene_automation.py, scene_condition_engine.py, /api/scenes)
Mọi lệnh/đọc trạng thái là bản giả — không chạm thiết bị thật.
"""
import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace as D
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from conftest import _req, async_factory_for
from app.core.database import init_db
from app.models.command_log import CommandLogModel
from app.models.device import DeviceModel
from app.models.scene import SceneModel
from app.services import scene_automation as auto
from app.services import scene_condition_engine as eng
from app.services import scheduler
from app.services.scheduler import ScheduleEngine

VN = ZoneInfo("Asia/Ho_Chi_Minh")
AIR = D(id="air", name="Máy lọc", brand="vesync", category="purifier")
PUMP = D(id="pump", name="Máy bơm", brand="tuya", category="switch")
DOOR = D(id="door", name="Cửa cuốn", brand="tuya", category="curtain")
FEEDER = D(id="feed", name="Máy cho ăn", brand="rojeco", category="feeder")
DEVICES = {d.id: d for d in (AIR, PUMP, DOOR)}


def _air(value, comparison="above", device_id="air"):
    return {"type": "air_quality", "device_id": device_id, "comparison": comparison, "value": value}


def _time(start, end):
    return {"type": "time_range", "start": start, "end": end, "timezone": "Asia/Ho_Chi_Minh"}


def _evaluate(conditions, states, now=None):
    reads = []

    async def read_state(device):
        reads.append(device.id)
        value = states.get(device.id, {"status": "OFF"})
        if isinstance(value, Exception):
            raise value
        return value

    r = asyncio.run(eng.evaluate_conditions(
        conditions, visible_devices=DEVICES, known_ids=set(DEVICES), read_state=read_state,
        now=now or datetime(2026, 11, 6, 23, 0, tzinfo=VN)))
    return r, reads


# =========================================================
# Điều kiện PM2.5
# =========================================================
@pytest.mark.parametrize("pm25,comparison,expected", [
    (47, "above", "passed"), (31, "above", "passed"), (30, "above", "failed"), (12, "above", "failed"),
    (12, "below", "passed"), (30, "below", "failed"), (29, "below", "passed"),
])
def test_pm25_tren_duoi_nguong(pm25, comparison, expected):
    r, _ = _evaluate({"operator": "AND", "items": [_air(30, comparison)]},
                     {"air": {"status": "ON", "pm25": pm25}})
    assert r["result"] == expected


@pytest.mark.parametrize("state", [
    {"status": "offline"}, {"status": "ON"}, {"status": "ON", "pm25": None}, {"status": "ON", "pm25": "47"},
    RuntimeError("cloud lỗi"),
])
def test_pm25_khong_doc_duoc_la_unknown_khong_bao_gio_dat(state):
    r, _ = _evaluate({"operator": "AND", "items": [_air(30)]}, {"air": state})
    assert r["result"] == eng.UNKNOWN


def test_may_tat_van_doc_pm25():
    # Máy tắt vẫn có cảm biến — "OFF" không phải offline.
    r, _ = _evaluate({"operator": "AND", "items": [_air(30)]}, {"air": {"status": "OFF", "pm25": 50}})
    assert r["result"] == eng.PASSED


def test_cung_thiet_bi_hai_dieu_kien_chi_doc_mot_lan():
    r, reads = _evaluate({"operator": "AND", "items": [_air(30), {"type": "device_state", "device_id": "air",
                                                                  "expected_state": "on"}]},
                         {"air": {"status": "ON", "pm25": 40}})
    assert r["result"] == eng.PASSED and reads == ["air"]


def test_chuan_hoa_pm25():
    lookup = {**DEVICES, "feed": FEEDER}
    norm = eng.normalize_conditions({"items": [_air("30", "ABOVE")]}, lambda i: lookup[i])
    assert norm["items"] == [_air(30)]
    for bad, msg in ((_air(30, device_id="pump"), "PM2.5"), (_air(30, "equal"), "above"),
                     (_air(0), "1–999"), (_air(1000), "1–999"), (_air(30.5), "nguyên"), (_air(None), "nguyên"),
                     (_air(True), "nguyên")):
        with pytest.raises(ValueError, match=msg):
            eng.normalize_conditions({"items": [bad]}, lambda i: lookup[i])


def test_has_device_condition():
    assert eng.has_device_condition({"items": [_air(30)]})
    assert not eng.has_device_condition({"items": [_time("22:00", "06:00")]})
    assert not eng.has_device_condition(None)


# =========================================================
# Luật sườn + an toàn (thuần)
# =========================================================
@pytest.mark.parametrize("result,prev,branch", [
    ("passed", None, "then"), ("passed", "failed", "then"), ("passed", "passed", None),
    ("passed", "retry_then", "then"), ("passed", "retry_else", "then"),
    ("failed", None, "else"), ("failed", "passed", "else"), ("failed", "failed", None),
    ("failed", "retry_else", "else"),
    ("unknown", None, None), ("unknown", "passed", None), ("unknown", "failed", None),
])
def test_decide_branch(result, prev, branch):
    assert auto.decide_branch(result, prev) == branch


def test_he_thong_khong_tu_mo_cua_hay_cho_an():
    assert auto.auto_unsafe_reason(DOOR, "mode", "open")
    assert auto.auto_unsafe_reason(DOOR, "mode", "close") is None
    assert auto.auto_unsafe_reason(DOOR, "mode", "stop") is None
    assert auto.auto_unsafe_reason(DOOR, "mode", "50")  # mở theo % cũng là mở cửa
    assert auto.auto_unsafe_reason(FEEDER, "mode", "1")
    assert auto.auto_unsafe_reason(AIR, "mode", "3") is None


# =========================================================
# Engine tự động (DB SQLite tạm, gửi lệnh giả)
# =========================================================
@pytest.fixture
def env(tmp_path, monkeypatch):
    path = tmp_path / "auto.db"
    engine = create_engine(f"sqlite:///{path}")
    init_db(engine)
    Session = sessionmaker(bind=engine)
    ASession = async_factory_for(path)
    with Session() as s:
        s.add_all([
            DeviceModel(id="air", name="Máy lọc", brand="vesync", category="purifier"),
            DeviceModel(id="door", name="Cửa cuốn", brand="tuya", category="curtain"),
            DeviceModel(id="pump", name="Máy bơm", brand="tuya", category="switch"),
            DeviceModel(id="feed", name="Máy cho ăn", brand="rojeco", category="feeder"),
        ])
        s.commit()

    sent, states, reads = [], {}, []
    result = {"ok": True}

    async def fake_exec(brand, device_id, action_type, action_value, invalidate_cache=None):
        sent.append((brand, device_id, action_type, action_value))
        return result["ok"]

    monkeypatch.setattr(scheduler, "execute_schedule_action", fake_exec)

    async def read_state(device):
        reads.append(device.id)
        value = states.get(device.id, {"status": "OFF"})
        if isinstance(value, Exception):
            raise value
        return value

    def add(conditions, actions, else_actions=None, interval=10, **kw):
        with Session() as s:
            row = SceneModel(name=kw.pop("name", "Tự động"), actions=json.dumps(actions),
                             else_actions=json.dumps(else_actions) if else_actions else None,
                             conditions=json.dumps(conditions) if conditions else None,
                             auto_enabled=True, auto_interval_min=interval, **kw)
            s.add(row)
            s.commit()
            return row.id

    def row(sid):
        with Session() as s:
            return s.get(SceneModel, sid)

    def tick(now, automation=None):
        a = automation or auto.SceneAutomation(ASession, read_state=read_state)
        return asyncio.run(a.tick(now))

    yield D(add=add, row=row, tick=tick, sent=sent, states=states, reads=reads, result=result,
            Session=Session, ASession=ASession, read_state=read_state)
    engine.dispose()


def at(hh, mm, day=6):
    return datetime(2026, 11, day, hh, mm, tzinfo=VN)


MODE3 = [{"device_id": "air", "action_type": "mode", "action_value": "3"}]
MODE2 = [{"device_id": "air", "action_type": "mode", "action_value": "2"}]
CLOSE = [{"device_id": "door", "action_type": "mode", "action_value": "close"}]
PM_ABOVE_30 = {"operator": "AND", "items": [_air(30)]}
NIGHT_DOOR_OPEN = {"operator": "AND", "items": [_time("22:00", "06:00"),
                                                {"type": "device_state", "device_id": "door",
                                                 "expected_state": "open"}]}


def test_pm25_vuot_30_len_cao_xuong_thi_ve_trung_binh_chi_khi_doi(env):
    sid = env.add(PM_ABOVE_30, MODE3, MODE2, interval=5)
    env.states["air"] = {"status": "ON", "pm25": 47}
    env.tick(at(10, 0))
    assert env.sent == [("vesync", "air", "mode", "3")]
    assert env.row(sid).auto_state == "passed"

    # 5 phút sau vẫn > 30, người trong nhà đã hạ tay xuống mức 1: KHÔNG ép lại.
    env.tick(at(10, 5))
    assert len(env.sent) == 1

    # Xuống ≤ 30 -> về Trung bình đúng 1 lần.
    env.states["air"] = {"status": "ON", "pm25": 30}
    env.tick(at(10, 10))
    env.tick(at(10, 15))
    assert env.sent[1:] == [("vesync", "air", "mode", "2")]
    assert env.row(sid).auto_state == "failed"

    # Vượt lại -> Cao lần nữa.
    env.states["air"] = {"status": "ON", "pm25": 60}
    env.tick(at(10, 20))
    assert env.sent[2:] == [("vesync", "air", "mode", "3")]
    r = env.row(sid)
    assert r.auto_last_run_ms == int(at(10, 20).timestamp() * 1000)
    assert "Chế độ 3" in r.auto_last_detail


def test_chua_den_chu_ky_thi_khong_kiem(env):
    env.add(PM_ABOVE_30, MODE3, interval=10)
    env.states["air"] = {"status": "ON", "pm25": 10}
    env.tick(at(10, 0))
    env.tick(at(10, 5))   # chưa đủ 10 phút
    assert env.reads == ["air"]
    env.tick(at(10, 10))
    assert env.reads == ["air", "air"]


def test_cua_dem_dong_lai_khi_co_nguoi_mo_ra(env):
    sid = env.add(NIGHT_DOOR_OPEN, CLOSE)
    env.states["door"] = {"status": "ON", "door_state": "open"}
    env.tick(at(21, 50))           # ngoài khung giờ: không đọc cửa, không gửi
    assert env.reads == [] and env.sent == []
    env.tick(at(22, 0))
    assert env.sent == [("tuya", "door", "mode", "close")]

    env.states["door"] = {"status": "ON", "door_state": "closed"}
    env.tick(at(22, 10))           # đã đóng -> failed, nhánh NGƯỢC LẠI trống
    assert len(env.sent) == 1 and env.row(sid).auto_state == "failed"

    env.states["door"] = {"status": "ON", "door_state": "open"}   # có người mở ra ngoài
    env.tick(at(23, 10))
    assert env.sent[1:] == [("tuya", "door", "mode", "close")]


def test_cua_dang_chay_hoac_offline_khong_lam_gi(env):
    sid = env.add(NIGHT_DOOR_OPEN, CLOSE)
    env.states["door"] = {"status": "ON", "door_state": "closing"}
    env.tick(at(22, 0))
    env.states["door"] = {"status": "offline"}
    env.tick(at(22, 10))
    assert env.sent == [] and env.row(sid).auto_state is None
    assert "Chưa xác định" in env.row(sid).auto_last_detail


def test_lenh_loi_thi_thu_lai_ky_sau_khong_bao_thanh_cong(env):
    sid = env.add(PM_ABOVE_30, MODE3, interval=5)
    env.states["air"] = {"status": "ON", "pm25": 47}
    env.result["ok"] = False
    env.tick(at(10, 0))
    assert env.row(sid).auto_state == "retry_then"
    assert "lỗi" in env.row(sid).auto_last_detail
    env.result["ok"] = True
    env.tick(at(10, 5))
    assert len(env.sent) == 2 and env.row(sid).auto_state == "passed"
    with env.Session() as s:
        logs = s.query(CommandLogModel).order_by(CommandLogModel.id).all()
        assert [(l.source, l.success) for l in logs] == [("scene", False), ("scene", True)]
        assert "Tự động" in logs[0].detail


def test_khong_bao_gio_tu_mo_cua_du_du_lieu_bi_sua_tay(env):
    sid = env.add(PM_ABOVE_30, [{"device_id": "door", "action_type": "mode", "action_value": "open"},
                                {"device_id": "feed", "action_type": "mode", "action_value": "1"}])
    env.states["air"] = {"status": "ON", "pm25": 47}
    env.tick(at(10, 0))
    assert env.sent == [] and env.row(sid).auto_state == "retry_then"


def test_tat_tu_dong_hoac_chi_co_gio_thi_khong_chay(env):
    sid = env.add(PM_ABOVE_30, MODE3)
    with env.Session() as s:
        s.get(SceneModel, sid).auto_enabled = False
        s.commit()
    env.add({"operator": "AND", "items": []}, MODE3, name="Không điều kiện")
    env.states["air"] = {"status": "ON", "pm25": 47}
    env.tick(at(10, 0))
    assert env.sent == []


def test_hai_tien_trinh_cung_luc_chi_mot_cai_chay(env):
    env.add(PM_ABOVE_30, MODE3)
    env.states["air"] = {"status": "ON", "pm25": 47}

    async def both():
        a1 = auto.SceneAutomation(env.ASession, read_state=env.read_state)
        a2 = auto.SceneAutomation(env.ASession, read_state=env.read_state)
        return await asyncio.gather(a1.tick(at(10, 0)), a2.tick(at(10, 0)))

    stats = asyncio.run(both())
    assert sum(s["checked"] for s in stats) == 1
    assert env.sent == [("vesync", "air", "mode", "3")]


def test_sua_kich_ban_giua_chung_thi_bo_ket_qua_cu(env):
    sid = env.add(PM_ABOVE_30, MODE3)
    env.states["air"] = {"status": "ON", "pm25": 47}
    edited = {}

    async def read_and_edit(device):
        if not edited:  # trong lúc đang đọc cloud, chủ nhà lưu lại kịch bản
            edited["x"] = True
            with env.Session() as s:
                r = s.get(SceneModel, sid)
                r.auto_next_check_ms, r.auto_state = None, None
                s.commit()
        return await env.read_state(device)

    env.tick(at(10, 0), auto.SceneAutomation(env.ASession, read_state=read_and_edit))
    assert env.row(sid).auto_state is None  # không ghi đè trạng thái mới của bản sửa


def test_schedule_engine_chay_tu_dong_trong_task_rieng_va_dung_khi_dung_cho(env):
    env.add(PM_ABOVE_30, MODE3)
    env.states["air"] = {"status": "ON", "pm25": 47}

    async def go(standby):
        a = auto.SceneAutomation(env.ASession, read_state=env.read_state)
        eng_ = ScheduleEngine(env.ASession, worker_id="w", role="api", automation=a)
        if standby:
            async def alive(db, now):
                return True
            eng_.standby_when_worker_alive = True
            eng_._worker_alive = alive
        await eng_.tick(at(10, 0))
        await eng_.wait_automation()

    asyncio.run(go(standby=True))
    assert env.sent == []
    asyncio.run(go(standby=False))
    assert env.sent == [("vesync", "air", "mode", "3")]


def test_loi_tu_dong_khong_lam_hong_tick_hen_gio(env):
    class Broken:
        async def tick(self, now):
            raise RuntimeError("hỏng")

    async def go():
        eng_ = ScheduleEngine(env.ASession, worker_id="w", role="api", automation=Broken())
        stats = await eng_.tick(at(10, 0))
        await eng_.wait_automation()
        return stats

    assert asyncio.run(go())["standby"] is False


# =========================================================
# Qua HTTP: lưu kịch bản tự động / nhánh NGƯỢC LẠI
# =========================================================
OWNER = dict(user_id="owner1", is_admin=True)


def _vn_window(a, b):
    now = datetime.now(VN)
    fmt = lambda m: (now + timedelta(minutes=m)).strftime("%H:%M")
    return _time(fmt(a), fmt(b))


INSIDE = lambda: _vn_window(-90, 90)
OUTSIDE = lambda: _vn_window(120, 240)
LAMP_B_OFF = {"type": "device_state", "device_id": "lamp-b", "expected_state": "off"}
LAMP_A_OFF = [{"device_id": "lamp-a", "action_type": "off"}]
LAMP_A_ON = [{"device_id": "lamp-a", "action_type": "on"}]


def _create(api, **body):
    body.setdefault("name", "Tự động")
    body.setdefault("actions", LAMP_A_OFF)
    return _req(api.as_user(**OWNER), "POST", "/api/scenes", json=body)


def _patch(api, sid, **body):
    return _req(api.as_user(**OWNER), "PATCH", f"/api/scenes/{sid}", json=body)


def test_tao_kich_ban_tu_dong_tra_ve_truong_moi(api):
    r = _create(api, conditions={"items": [LAMP_B_OFF]}, else_actions=LAMP_A_ON, auto_enabled=True)
    assert r.status_code == 200
    d = r.json()["data"]
    assert d["auto_enabled"] is True and d["auto_interval_min"] == 10
    assert d["else_actions"] == [{"device_id": "lamp-a", "action_type": "on", "action_value": None}]
    assert d["auto_state"] is None and d["auto_last_run_ms"] is None


def test_kich_ban_cu_van_tra_truong_mac_dinh(api):
    api.db.add(SceneModel(name="Cũ", actions='[{"device_id": "lamp-a", "action_type": "off", "action_value": null}]'))
    api.db.commit()
    d = _req(api.as_user(**OWNER), "GET", "/api/scenes").json()["data"][0]
    assert d["auto_enabled"] is False and d["else_actions"] == [] and d["auto_interval_min"] is None


@pytest.mark.parametrize("body,msg", [
    (dict(conditions={"items": [INSIDE()]}, auto_enabled=True), "Hẹn giờ"),
    (dict(auto_enabled=True), "Hẹn giờ"),
    (dict(conditions={"items": [LAMP_B_OFF]}, auto_enabled=True,
          actions=[{"device_id": "door-a", "action_type": "mode", "action_value": "open"}]), "MỞ cửa"),
    (dict(conditions={"items": [LAMP_B_OFF]}, auto_enabled=True,
          else_actions=[{"device_id": "door-a", "action_type": "mode", "action_value": "open"}]), "MỞ cửa"),
    (dict(conditions={"items": [LAMP_B_OFF]}, auto_enabled=True, auto_interval_min=7), "Chu kỳ"),
    (dict(else_actions=LAMP_A_ON), "Ngược lại"),
    (dict(conditions={"items": [LAMP_B_OFF]},
          else_actions=[{"device_id": "door-a", "action_type": "on"}]), "Ngược lại: Cửa cuốn"),
])
def test_luat_luu_kich_ban_tu_dong(api, body, msg):
    r = _create(api, **body)
    assert r.status_code == 400 and msg in r.json()["detail"]


def test_app_cu_xoa_dieu_kien_thi_tat_tu_dong_khong_chan(api):
    sid = _create(api, conditions={"items": [LAMP_B_OFF]}, auto_enabled=True).json()["data"]["id"]
    # App cũ không biết auto_* — gửi như trước.
    r = _patch(api, sid, name="Đổi", conditions=None, actions=LAMP_A_OFF)
    assert r.status_code == 200 and r.json()["data"]["auto_enabled"] is False


def test_app_cu_patch_khong_gui_truong_moi_thi_giu_nguyen(api):
    sid = _create(api, conditions={"items": [LAMP_B_OFF]}, else_actions=LAMP_A_ON,
                  auto_enabled=True, auto_interval_min=5).json()["data"]["id"]
    d = _patch(api, sid, name="Tên mới").json()["data"]
    assert d["auto_enabled"] is True and d["auto_interval_min"] == 5 and len(d["else_actions"]) == 1


def test_sua_noi_dung_reset_trang_thai_chay_doi_ten_thi_khong(api):
    sid = _create(api, conditions={"items": [LAMP_B_OFF]}, auto_enabled=True).json()["data"]["id"]
    api.db.expire_all()
    row = api.db.get(SceneModel, sid)
    row.auto_state, row.auto_next_check_ms = "passed", 123
    api.db.commit()
    _patch(api, sid, name="Đổi tên", auto_enabled=True, auto_interval_min=10)
    api.db.expire_all()
    assert api.db.get(SceneModel, sid).auto_state == "passed"
    _patch(api, sid, auto_interval_min=5)
    api.db.expire_all()
    row = api.db.get(SceneModel, sid)
    assert row.auto_state is None and row.auto_next_check_ms is None


def test_chay_tay_khong_dat_thi_chay_nhanh_nguoc_lai(api):
    sid = _create(api, conditions={"items": [OUTSIDE()]}, else_actions=LAMP_A_ON).json()["data"]["id"]
    body = _req(api.as_user(**OWNER), "POST", f"/api/scenes/{sid}/run").json()
    assert body["status"] == "success" and body["data"]["branch"] == "else"
    assert api.sent == [("tuya", "lamp-a", "on", None)]


def test_chay_tay_dat_thi_nhanh_thi(api):
    sid = _create(api, conditions={"items": [INSIDE()]}, else_actions=LAMP_A_ON).json()["data"]["id"]
    body = _req(api.as_user(**OWNER), "POST", f"/api/scenes/{sid}/run").json()
    assert body["data"]["branch"] == "then" and api.sent == [("tuya", "lamp-a", "off", None)]


def test_chay_tay_unknown_khong_chay_nhanh_nao(api, monkeypatch):
    import app.main as main

    class Offline:
        async def get_device_state(self, device_id):
            return {"device_id": device_id, "status": "offline"}

    monkeypatch.setattr(main.device_manager, "get_connector", lambda brand: Offline())
    sid = _create(api, conditions={"items": [LAMP_B_OFF]}, else_actions=LAMP_A_ON).json()["data"]["id"]
    body = _req(api.as_user(**OWNER), "POST", f"/api/scenes/{sid}/run").json()
    assert body["status"] == "skipped" and api.sent == []


def test_giong_noi_tu_choi_kich_ban_mo_cua_o_nhanh_nguoc_lai(api):
    _create(api, name="Về nhà", conditions={"items": [OUTSIDE()]},
            else_actions=[{"device_id": "door-a", "action_type": "mode", "action_value": "open"}])
    res = _req(api.as_user(**OWNER), "POST", "/api/ai/parse", json={"text": "về nhà"}).json()
    assert api.sent == [] and "màn hình chính" in res["execution_results"][0]["action"]


def test_kid_khong_bat_duoc_tu_dong(api):
    r = _req(api.as_user(user_id="kid1"), "POST", "/api/scenes",
             json={"name": "x", "actions": LAMP_A_OFF, "conditions": {"items": [LAMP_B_OFF]}, "auto_enabled": True})
    assert r.status_code == 403
