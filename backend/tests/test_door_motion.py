"""Cửa cuốn theo %, kiểm tra lại sau lệnh đóng tự động, lỗi Tuya hiện ra app.

KHÔNG gọi Tuya thật: thay các hàm mạng của connector bằng bản ghi giả.
"""
import asyncio
import time

import pytest

from app.models.device import DeviceModel
from app.services import tuya_connector as tc
from app.services.device_actions import normalize_action
from app.services.tuya_connector import TuyaConnector, plan_door_moves
from tests.conftest import _req

DEV = "door-1"
CFG = {"open_s": 20, "close_s": 10, "presets": []}


# ---------------------------------------------------------------- plan_door_moves
def test_tu_dong_het_mo_nua():
    assert plan_door_moves(0, 50, 20, 10) == [("open", 10), ("stop", 0)]


def test_tu_mo_het_dong_gan_het():
    assert plan_door_moves(100, 10, 20, 10) == [("close", 9), ("stop", 0)]


def test_preset_mo_khong_biet_vi_tri_thi_dong_het_roi_mo_len():
    assert plan_door_moves(None, 30, 20, 10) == [("close", 12), ("open", 6), ("stop", 0)]
    # "Mở 80" không bao giờ mở hết trước (trước đây target >= 50 thì mở hết rồi đóng xuống)
    assert plan_door_moves(None, 80, 20, 10) == [("close", 12), ("open", 16), ("stop", 0)]


def test_preset_dong_khong_biet_vi_tri_thi_mo_het_roi_dong_xuong():
    assert plan_door_moves(None, 20, 20, 10, "close") == [("open", 22), ("close", 8), ("stop", 0)]


def test_biet_vi_tri_thi_di_thang_ca_hai_chieu():
    assert plan_door_moves(100, 20, 20, 10, "close") == [("close", 8), ("stop", 0)]
    assert plan_door_moves(0, 20, 20, 10, "close") == [("open", 4), ("stop", 0)]


def test_dung_cho_roi_thi_khong_lam_gi():
    assert plan_door_moves(40, 40, 20, 10) == []


# ---------------------------------------------------------------- connector giả mạng
@pytest.fixture
def door(monkeypatch):
    """Connector cửa: mọi lệnh 'control' bị ghi lại, sleep tức thì, DP control giả."""
    c = TuyaConnector()
    c.is_connected = True
    sent = []
    shadow = {"control": "close", "ms": (time.time() - 600) * 1000}  # đóng từ 10 phút trước

    async def _is_switch(_):
        return False

    async def _send_control(_, value):
        sent.append(value)
        shadow["control"], shadow["ms"] = value, time.time() * 1000
        return True

    async def _door_shadow(_):
        return {"control": shadow["control"]}, shadow["control"], shadow["ms"]

    real_sleep = asyncio.sleep

    async def _no_sleep(_):
        await real_sleep(0)

    monkeypatch.setattr(c, "_is_switch", _is_switch)
    monkeypatch.setattr(c, "_send_control", _send_control)
    monkeypatch.setattr(c, "_door_shadow", _door_shadow)
    monkeypatch.setattr(tc.asyncio, "sleep", _no_sleep)
    async def _cfg(_):
        return CFG

    monkeypatch.setattr(tc, "_load_door_config", _cfg)
    return c, sent, shadow


def _run(coro_fn):
    async def go():
        result = await coro_fn()
        for _ in range(50):  # cho task nền chạy hết
            await asyncio.sleep(0)
        return result
    return asyncio.run(go())


def test_chay_toi_phan_tram_tu_cua_dong(door):
    c, sent, _ = door
    assert _run(lambda: c.set_mode(DEV, "50")) is True
    # stop interlock trước mỗi open/close, rồi stop ở đích
    assert sent == ["stop", "open", "stop"]
    assert c._positions[DEV][0] == 50


def test_dong_chua_tu_cua_mo_het(door):
    c, sent, shadow = door
    shadow["control"] = "open"  # mở hết từ 10 phút trước -> biết đang 100%
    assert _run(lambda: c.set_mode(DEV, "c20")) is True
    assert sent == ["stop", "close", "stop"]
    assert c._positions[DEV][0] == 20


def test_dong_chua_khong_biet_vi_tri_thi_mo_het_truoc(door):
    c, sent, shadow = door
    shadow["control"] = "stop"  # dừng giữa chừng, không phải backend đặt
    assert _run(lambda: c.set_mode(DEV, "c20")) is True
    assert sent == ["stop", "open", "stop", "close", "stop"]


def test_cua_cham_hon_30s_chua_coi_la_toi_dau_mut(door, monkeypatch):
    c, sent, shadow = door
    slow = {"open_s": 90, "close_s": 90, "presets": []}

    async def _cfg(_):
        return slow

    monkeypatch.setattr(tc, "_load_door_config", _cfg)
    shadow["control"], shadow["ms"] = "close", (time.time() - 40) * 1000  # mới 40s/90s
    _run(lambda: c.set_mode(DEV, "50"))
    assert sent[:2] == ["stop", "close"]  # về mốc đóng trước, không coi là đang 0%


def test_mode_phan_tram_sai_bi_tu_choi(door):
    c, sent, _ = door
    for bad in ("c0", "c100", "0", "100", "cc5", "c"):
        assert _run(lambda: c.set_mode(DEV, bad)) is False
    assert sent == []


def test_vi_tri_uoc_luong_hien_ra_trang_thai(door):
    c, _, _ = door
    _run(lambda: c.set_mode(DEV, "50"))
    state = _run(lambda: c.get_device_state(DEV))
    assert state["door_state"] == "partial" and state["position"] == 50


def test_chua_hieu_chinh_thi_tu_choi(door, monkeypatch):
    c, sent, _ = door
    async def _none(_):
        return None

    monkeypatch.setattr(tc, "_load_door_config", _none)
    assert _run(lambda: c.set_mode(DEV, "50")) is False
    assert "hiệu chỉnh" in c.last_error and sent == []


def test_lenh_moi_huy_lenh_dang_chay(door, monkeypatch):
    c, sent, _ = door

    async def go():
        await c.set_mode(DEV, "50")          # task nền đang chờ để gửi stop
        await c.set_mode(DEV, "close")       # lệnh mới phải hủy nó
        for _ in range(50):
            await asyncio.sleep(0)

    asyncio.run(go())
    assert sent == ["stop", "open", "stop", "close"]  # không có 'stop' trễ sau 'close'
    assert DEV not in c._positions


# ---------------------------------------------------------------- kiểm tra đóng
def test_kiem_tra_dong_da_nhan_thi_thoi(door):
    c, sent, _ = door
    sent_at = time.time() - 1
    _run(lambda: c._send_control(DEV, "close"))
    sent.clear()
    _run(lambda: c._verify_closed(DEV, sent_at, delay=0))
    assert sent == []


def test_co_nguoi_mo_sau_do_thi_khong_dong_de(door):
    c, sent, shadow = door
    sent_at = time.time() - 5
    shadow["control"], shadow["ms"] = "open", time.time() * 1000
    _run(lambda: c._verify_closed(DEV, sent_at, delay=0))
    assert sent == []


def test_lenh_chua_toi_thi_gui_lai(door):
    c, sent, _ = door
    # DP 'close' cũ từ 10 phút trước, lệnh vừa gửi không tới cloud
    _run(lambda: c._verify_closed(DEV, time.time(), delay=0))
    assert sent == ["stop", "close"]  # gửi lại 1 lần, lần kiểm sau thấy đã tới


def test_gui_lai_toi_da_3_lan(door, monkeypatch):
    c, sent, _ = door

    async def _lost(_, value):  # cloud không bao giờ nhận
        sent.append(value)
        return False

    monkeypatch.setattr(c, "_send_control", _lost)
    _run(lambda: c._verify_closed(DEV, time.time(), delay=0, attempts=3))
    assert sent.count("close") == 3


# ---------------------------------------------------------------- luật hành động + API
def test_normalize_cho_cua_nhan_phan_tram():
    d = DeviceModel(id="d", name="Cửa cuốn", brand="tuya", category="curtain")
    assert normalize_action(d, "set_mode", "50") == ("mode", "50")
    assert normalize_action(d, "set_mode", "C20") == ("mode", "c20")
    for bad in ("150", "c100", "c0"):
        with pytest.raises(ValueError):
            normalize_action(d, "set_mode", bad)


def test_dong_chua_la_mo_cua_voi_tu_dong_va_co_nhan_lich_su():
    from app.services.command_log import action_label
    from app.services.scene_automation import auto_unsafe_reason
    d = DeviceModel(id="d", name="Cửa cuốn", brand="tuya", category="curtain")
    assert auto_unsafe_reason(d, "mode", "c20")  # về mốc có thể MỞ HẾT
    assert action_label(d, "mode", "c20") == "Đóng chừa 20%"
    assert action_label(d, "mode", "50") == "Mở tới 50%"


def test_patch_door_config(api):
    owner = lambda: api.as_user("owner1", is_admin=True)
    body = {"door_config": {"open_s": 24, "close_s": 16, "presets": [{"name": "Mở nửa", "percent": 50}]}}
    r = _req(owner(), "PATCH", "/api/devices/door-a", json=body)
    assert r.status_code == 200
    assert r.json()["data"]["door_config"]["presets"][0]["percent"] == 50

    assert "dir" not in r.json()["data"]["door_config"]["presets"][0]  # không gửi = mở (client mặc định)

    close = {"door_config": {"open_s": 24, "close_s": 16,
                             "presets": [{"name": "Đóng chừa", "percent": 20, "dir": "close"}]}}
    r = _req(owner(), "PATCH", "/api/devices/door-a", json=close)
    assert r.json()["data"]["door_config"]["presets"][0]["dir"] == "close"

    bad = {"door_config": {"open_s": 24, "close_s": 16, "presets": [{"name": "x", "percent": 100}]}}
    assert _req(owner(), "PATCH", "/api/devices/door-a", json=bad).status_code == 422
    bad_dir = {"door_config": {"open_s": 24, "close_s": 16, "presets": [{"name": "x", "percent": 20, "dir": "up"}]}}
    assert _req(owner(), "PATCH", "/api/devices/door-a", json=bad_dir).status_code == 422
    assert _req(api.as_user("kid1"), "PATCH", "/api/devices/door-a", json=body).status_code == 403


def test_loi_tuya_hien_ra_app(api, monkeypatch):
    import app.main as main

    class _Broken:
        last_error = None

        async def set_mode(self, device_id, mode):
            self.last_error = "Tuya 28841004: subscription expired"
            return False

    monkeypatch.setattr(main.device_manager, "get_connector", lambda brand: _Broken())
    r = _req(api.as_user("owner1", is_admin=True), "GET", "/api/test-control/tuya/door-a/mode?mode=open")
    assert r.json() == {"status": "error", "message": "Tuya 28841004: subscription expired"}
