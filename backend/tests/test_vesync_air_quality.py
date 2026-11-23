"""PM2.5 / chất lượng không khí trong trạng thái máy lọc VeSync (không gọi cloud thật)."""
import asyncio
from types import SimpleNamespace as NS

from app.services.vesync_connector import VeSyncConnector


def _purifier(**state):
    base = dict(device_status="on", mode="manual", fan_level=3)
    base.update(state)

    async def update():
        return None

    return NS(state=NS(**base), update=update, cid="pur", device_name="Máy lọc")


def _read(purifier):
    conn = VeSyncConnector("x@test", "pw")

    async def get(_device_id):
        return purifier

    conn._get_purifier = get
    return asyncio.run(conn.get_device_state("pur"))


def test_tra_pm25_muc_khong_khi_va_loc():
    s = _read(_purifier(pm25=47, air_quality_level=2, filter_life=88))
    assert s == {"device_id": "pur", "status": "ON", "mode": "manual", "speed": 3,
                 "pm25": 47, "air_quality": 2, "filter_life": 88}


def test_may_khong_co_cam_bien_thi_khong_them_key():
    s = _read(_purifier())  # state không có pm25/air_quality_level/filter_life
    assert "pm25" not in s and "air_quality" not in s and "filter_life" not in s
    assert s["status"] == "ON" and s["mode"] == "manual"


def test_gia_tri_la_hoac_ngoai_khoang_bi_bo():
    s = _read(_purifier(pm25=None, air_quality_level=-1, filter_life="88"))
    assert "pm25" not in s and "air_quality" not in s and "filter_life" not in s
    s = _read(_purifier(pm25=True, air_quality_level=5, filter_life=101))
    assert "pm25" not in s and "air_quality" not in s and "filter_life" not in s


def test_pm25_bang_0_van_tra_ve():
    s = _read(_purifier(pm25=0, air_quality_level=1))
    assert s["pm25"] == 0 and s["air_quality"] == 1


def test_mot_truong_loi_khong_lam_mat_truong_khac():
    class State:
        device_status = "off"
        mode = "auto"
        fan_level = 1
        pm25 = 12

        @property
        def air_quality_level(self):
            raise RuntimeError("enum hỏng")

    async def update():
        return None

    s = _read(NS(state=State(), update=update))
    assert s["pm25"] == 12 and "air_quality" not in s and s["status"] == "OFF"


def test_loi_cloud_van_la_offline():
    async def update():
        raise RuntimeError("mất mạng")

    s = _read(NS(state=NS(pm25=10), update=update))
    assert s == {"device_id": "pur", "status": "offline"}
