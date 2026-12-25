import asyncio
import os
import re
import time
from tuya_connector import TuyaOpenAPI
from .base_connector import DeviceConnector
from typing import Dict, Any, Optional, Tuple

# =========================================================
# Tên DP (data point) ứng viên cho cửa cuốn/rèm — tùy model Tuya khác nhau.
# Xem log "[Tuya Door] Status raw" để bổ sung tên nếu thiết bị của bạn dùng tên khác.
# Ưu tiên VỊ TRÍ/TÌNH TRẠNG THẬT do motor báo về; 'control' chỉ là LỆNH CUỐI
# echo trên cloud (có thể cũ/kẹt) nên chỉ dùng làm fallback cuối.
# =========================================================
# Vị trí thật 0-100. percent_state = vị trí HIỆN TẠI (ưu tiên hơn percent_control = target).
_POSITION_DPS = ("percent_state", "position", "curtain_position", "percent_control")
# Một số model báo thẳng tình trạng (opening/closing/open/closed/stop...).
_WORK_STATE_DPS = ("work_state", "doorcontrol_state", "situation_set", "door_state")
# Map giá trị work_state thô -> door_state chuẩn của app.
_WORK_STATE_MAP = {
    "open": "open", "opened": "open", "fully_open": "open",
    "close": "closed", "closed": "closed", "fully_close": "closed",
    "opening": "opening", "closing": "closing",
    "stop": "stopped", "pause": "stopped", "stopped": "stopped",
}

# Thời gian cửa chạy hết hành trình (log thật: mở ~24s, đóng ~16s). Lệnh
# open/close cuối đã cũ hơn mốc này -> báo "Đã mở"/"Đã đóng" thay vì kẹt mãi ở
# "Đang mở..."/"Đang đóng...".
_DOOR_TRAVEL_SECONDS = 30

# tuya-connector-python gọi requests KHÔNG có timeout: 1 call treo là treo luôn
# scheduler (các hành động chạy nối tiếp). Cắt ở mốc này.
_CALL_TIMEOUT_SECONDS = 15

# Category Tuya của công tắc/ổ cắm bật-tắt đơn (vd. máy bơm tăng áp dùng 'tdq').
# Thiết bị thuộc các loại này điều khiển bằng DP 'switch_1' thay vì 'control'.
_SWITCH_CATEGORIES = ("kg", "tdq", "cz", "pc", "dlq")

# Kiểm tra lại sau lệnh ĐÓNG tự động (lịch/kịch bản/giọng nói).
_VERIFY_CLOSE_DELAY_SECONDS = 600
_VERIFY_CLOSE_ATTEMPTS = 3
# Lệch đồng hồ cho phép giữa Render và Tuya khi so thời điểm DP với lúc gửi.
_CLOCK_SKEW_SECONDS = 5
# Về đầu mút: chạy thêm chút cho chắc cửa đã chạm hết hành trình.
_HOMING_EXTRA_SECONDS = 2


def _tuya_error(response) -> str:
    """'Tuya <code>: <msg>' từ response lỗi — để app hiện ĐÚNG nguyên nhân
    (gói IoT Core hết hạn, hết quota, sai id...) thay vì 'lỗi kết nối' chung chung."""
    if not isinstance(response, dict):
        return f"Tuya: phản hồi lạ {response!r}"
    return f"Tuya {response.get('code', '?')}: {response.get('msg', 'không rõ')}"


def plan_door_moves(current: Optional[int], target: int, open_s: float, close_s: float,
                    direction: str = "open"):
    """
    Chuỗi bước [(lệnh, giây chờ sau lệnh)] đưa cửa từ `current` (% MỞ; None =
    không biết) tới `target` (1-99). Không biết vị trí -> về đầu mút NGƯỢC chiều
    preset trước: preset MỞ đóng hết rồi mở lên (không bao giờ mở quá mức),
    preset ĐÓNG ("đóng chừa") mở hết rồi đóng xuống. Bước cuối luôn là 'stop'.
    # ponytail: tuyến tính theo thời gian; trục cuốn không đều thì chỉnh % preset
    """
    moves = []
    if current is None:
        if direction == "close":
            moves.append(("open", open_s + _HOMING_EXTRA_SECONDS))
            current = 100
        else:
            moves.append(("close", close_s + _HOMING_EXTRA_SECONDS))
            current = 0
    if target > current:
        moves.append(("open", (target - current) / 100 * open_s))
    elif target < current:
        moves.append(("close", (current - target) / 100 * close_s))
    else:
        return moves  # đã đúng chỗ (hoặc vừa về đầu mút trùng target — không xảy ra với 1-99)
    moves.append(("stop", 0))
    return moves


async def _load_door_config(device_id: str) -> Optional[dict]:
    """door_config của cửa từ DB (None = chưa hiệu chỉnh). Import lười tránh vòng import."""
    import json
    from sqlalchemy import select
    from app.core.database import AsyncSessionLocal
    from app.models.device import DeviceModel

    try:
        async with AsyncSessionLocal() as db:
            raw = await db.scalar(select(DeviceModel.door_config).where(DeviceModel.id == device_id))
        return json.loads(raw) if raw else None
    except Exception as e:
        print(f"[Tuya Door] Lỗi đọc door_config {device_id}: {e}")
        return None

async def fetch_tuya_logs(call, openapi, device_id: str, log_type: int, start_ms: int, end_ms: int,
                          size: int = 100, ensure=None) -> Optional[list]:
    """GET /v1.0/devices/{id}/logs — dùng chung cho TuyaConnector và RojecoConnector."""
    try:
        if ensure is not None:
            await ensure()
        res = await call(openapi.get, f'/v1.0/devices/{device_id}/logs', {
            "type": str(log_type), "start_time": start_ms, "end_time": end_ms, "size": size,
        })
        if not isinstance(res, dict) or not res.get("success"):
            print(f"[Tuya] Không đọc được nhật ký {device_id}: {res}")
            return None
        return (res.get("result") or {}).get("logs") or []
    except Exception as e:
        print(f"[Tuya] Lỗi đọc nhật ký {device_id}: {e}")
        return None


class TuyaConnector(DeviceConnector):
    def __init__(self):
        self.is_connected = False
        
        # Credential đọc từ biến môi trường (backend/.env local, hoặc Render dashboard).
        self.ACCESS_ID = os.getenv("TUYA_ACCESS_ID", "")
        self.ACCESS_KEY = os.getenv("TUYA_ACCESS_KEY", "")

        # Data Center Singapore
        self.API_ENDPOINT = os.getenv("TUYA_API_ENDPOINT", "https://openapi-sg.iotbing.com/")
        
        self.openapi = TuyaOpenAPI(self.API_ENDPOINT, self.ACCESS_ID, self.ACCESS_KEY)

        # device_id -> category Tuya. Loại thiết bị không đổi nên tra 1 lần là đủ.
        self._categories: Dict[str, str] = {}
        # Lỗi Tuya gần nhất — endpoint điều khiển trả kèm cho app hiển thị.
        self.last_error: Optional[str] = None
        # Cửa: task chạy-tới-% đang chạy (lệnh cửa mới hủy nó) và vị trí ước
        # lượng (% mở, epoch giây lúc gửi stop) do chính backend đặt.
        self._motions: Dict[str, asyncio.Task] = {}
        self._positions: Dict[str, Tuple[int, float]] = {}
        self._background: set = set()

    async def _call(self, fn, *args):
        """Client đồng bộ (requests) -> chạy trong thread (không block event loop), có timeout."""
        return await asyncio.wait_for(asyncio.to_thread(fn, *args), _CALL_TIMEOUT_SECONDS)

    async def _ensure_connected(self) -> None:
        if not self.is_connected:
            result = await self._call(self.openapi.connect)
            self.is_connected = bool(result.get("success")) if isinstance(result, dict) else True

    async def fetch_event_logs(self, device_id: str, log_type: int, start_ms: int, end_ms: int,
                               size: int = 100) -> Optional[list]:
        """Nhật ký Tuya Cloud (CHỈ ĐỌC): type 5 = lệnh gửi tới, 7 = thiết bị báo. Lỗi -> None."""
        return await fetch_tuya_logs(
            self._call, self.openapi, device_id, log_type, start_ms, end_ms, size,
            ensure=self._ensure_connected,
        )

    async def _is_switch(self, device_id: str) -> Optional[bool]:
        """
        Công tắc (switch_1) hay cửa cuốn (control)? Tra category 1 lần rồi cache.
        None = KHÔNG BIẾT (Tuya lỗi/timeout): người gọi phải từ chối gửi lệnh —
        đoán "là cửa" từng khiến máy bơm nhận lệnh control:open.
        """
        if device_id not in self._categories:
            try:
                await self._ensure_connected()
                info = await self._call(self.openapi.get, f'/v1.0/devices/{device_id}')
            except Exception as e:
                print(f"[Tuya] Lỗi tra loại thiết bị {device_id}: {e}")
                self.last_error = f"Tuya: lỗi kết nối ({e or type(e).__name__})"
                return None
            if not isinstance(info, dict) or not info.get('success'):
                self.last_error = _tuya_error(info)
                print(f"[Tuya] ❌ Tra loại {device_id} thất bại: {self.last_error}")
                return None  # không cache: lần sau thử lại
            self._categories[device_id] = str((info.get('result') or {}).get('category', ''))
        return self._categories[device_id] in _SWITCH_CATEGORIES

    async def _switch_state(self, device_id: str) -> Dict[str, Any]:
        """Công tắc: 1 lần gọi /v1.0/devices/{id} trả cả online lẫn DP switch_1."""
        info = await self._call(self.openapi.get, f'/v1.0/devices/{device_id}')
        result = info.get('result') or {}
        if not info.get('success'):
            self.last_error = _tuya_error(info)
            return {"device_id": device_id, "status": "offline", "error": self.last_error}
        if not result.get('online'):
            return {"device_id": device_id, "status": "offline"}
        dps = {item.get('code'): item.get('value') for item in result.get('status', [])}
        if 'switch_1' not in dps:
            print(f"[Tuya Switch] ⚠️ Không thấy DP switch_1, dps={dps}")
            return {"device_id": device_id, "status": "offline"}
        return {"device_id": device_id, "status": "ON" if dps['switch_1'] else "OFF"}

    async def _send_switch(self, device_id: str, on: bool) -> bool:
        commands = {'commands': [{'code': 'switch_1', 'value': on}]}
        endpoint = f'/v1.0/iot-03/devices/{device_id}/commands'
        response = await self._call(self.openapi.post, endpoint, commands)
        print(f"[Tuya Switch] Gửi switch_1={on}: {response}")
        if not response.get('success'):
            self.last_error = _tuya_error(response)
            return False
        return True

    async def connect(self) -> bool:
        try:
            # Client đồng bộ (requests) -> chạy trong thread, không block event loop.
            result = await self._call(self.openapi.connect)
            print("[Tuya Token Response]", result)
            # Chỉ đánh dấu connected khi Tuya thật sự cấp token thành công.
            self.is_connected = bool(result.get("success")) if isinstance(result, dict) else True
            if self.is_connected:
                print("[Tuya] ✅ Đã kết nối Tuya Cloud!")
            else:
                print(f"[Tuya] ❌ Tuya từ chối cấp token: {result}")
            return self.is_connected
        except Exception as e:
            print(f"[Tuya] ❌ Lỗi kết nối Tuya Cloud: {e}")
            return False

    async def _door_shadow(self, device_id: str):
        """
        (dps, control, control_ms) từ shadow/properties — có THỜI ĐIỂM mỗi DP, cần
        để biết lệnh 'control' cuối đã cũ chưa. None = Tuya lỗi.
        """
        response = await self._call(
            self.openapi.get, f'/v2.0/cloud/thing/{device_id}/shadow/properties'
        )
        print(f"[Tuya Door] Status raw: {response}")
        if not isinstance(response, dict) or not response.get('success'):
            self.last_error = _tuya_error(response)
            return None
        props = (response.get('result') or {}).get('properties', [])
        dps = {item.get('code'): item.get('value') for item in props}
        control_ms = next((p.get('time') for p in props if p.get('code') == 'control'), None)
        return dps, str(dps.get('control', '')).lower(), control_ms

    def _estimated_position(self, device_id: str, control: str, control_ms) -> Optional[int]:
        """% do CHÍNH backend vừa đặt, nếu từ đó tới giờ chưa ai gửi lệnh khác."""
        est = self._positions.get(device_id)
        if est is None or control != "stop" or control_ms is None:
            return None
        percent, stopped_at = est
        if control_ms / 1000 > stopped_at + _CLOCK_SKEW_SECONDS:
            return None  # có lệnh stop mới hơn từ nơi khác -> vị trí không còn biết
        return percent

    async def get_device_state(self, device_id: str) -> Dict[str, Any]:
        """
        Trạng thái thật: công tắc -> ON/OFF; cửa -> door_state + position.
        Lưu ý: tên DP tùy thiết bị. In log để xác nhận nếu map chưa đúng.
        """
        try:
            await self._ensure_connected()

            is_switch = await self._is_switch(device_id)
            if is_switch is None:
                return {"device_id": device_id, "status": "offline", "error": self.last_error}
            if is_switch:
                return await self._switch_state(device_id)

            shadow = await self._door_shadow(device_id)
            if shadow is None:
                return {"device_id": device_id, "status": "offline", "error": self.last_error}
            dps, control, control_ms = shadow

            # Lệnh cuối đã qua đủ thời gian chạy hết hành trình -> coi như cửa đã tới nơi.
            settled = control_ms is not None and time.time() - control_ms / 1000 >= _DOOR_TRAVEL_SECONDS

            # 1) VỊ TRÍ THẬT do motor báo về (đáng tin nhất) — thử lần lượt các tên DP.
            position = None
            for code in _POSITION_DPS:
                if dps.get(code) is not None:
                    try:
                        position = int(dps[code])
                        break
                    except (TypeError, ValueError):
                        continue
            # 1b) Không có cảm biến: vị trí ước lượng sau lệnh chạy-tới-% của backend.
            if position is None:
                position = self._estimated_position(device_id, control, control_ms)

            # 2) DP tình trạng thật (nếu model báo trực tiếp).
            work_state = ""
            for code in _WORK_STATE_DPS:
                if dps.get(code) is not None:
                    work_state = str(dps[code]).lower()
                    break

            # Suy ra door_state: ưu tiên vị trí thật -> tình trạng thật -> lệnh cuối.
            door_state = None
            if position is not None:
                if position >= 100:
                    door_state = "open"
                elif position <= 0:
                    door_state = "closed"
                else:
                    door_state = "partial"
            elif work_state:
                door_state = _WORK_STATE_MAP.get(work_state)

            # 3) Fallback CUỐI: 'control' = lệnh cuối (từ app, app Tuya hoặc nút trên
            # công tắc tường). Model 'Curtain switch' hiện tại CHỈ có DP này. Bấm
            # remote RF điều khiển thẳng motor thì cloud không hề biết.
            if door_state is None:
                if control == "open":
                    door_state = "open" if settled else "opening"
                elif control == "close":
                    door_state = "closed" if settled else "closing"
                elif control == "stop":
                    door_state = "stopped"
                else:
                    door_state = "unknown"
                    print(f"[Tuya Door] ⚠️ Không nhận ra DP trạng thái/vị trí, dps={dps}")

            return {
                "device_id": device_id,
                "status": "ON" if door_state in ("open", "opening", "partial", "stopped") else "OFF",
                "door_state": door_state,
                "position": position,
            }
        except Exception as e:
            print(f"[Tuya Door] Lỗi đọc trạng thái: {e}")
            return {"device_id": device_id, "status": "offline", "door_state": "unknown"}

    async def turn_on(self, device_id: str) -> bool:
        is_switch = await self._is_switch(device_id)
        if is_switch is None:
            return False  # không biết loại -> không đoán, không gửi gì
        return await self.set_mode(device_id, "on" if is_switch else "open")

    async def turn_off(self, device_id: str) -> bool:
        is_switch = await self._is_switch(device_id)
        if is_switch is None:
            return False
        return await self.set_mode(device_id, "off" if is_switch else "close")

    async def _send_control(self, device_id: str, value: str) -> bool:
        """Gửi 1 lệnh 'control' tới Tuya Cloud."""
        commands = {'commands': [{'code': 'control', 'value': value}]}
        endpoint = f'/v1.0/iot-03/devices/{device_id}/commands'
        response = await self._call(self.openapi.post, endpoint, commands)
        print(f"[Tuya Door] Gửi lệnh {value}: {response}")
        if not isinstance(response, dict) or not response.get('success'):
            self.last_error = _tuya_error(response)
            return False
        return True

    async def _drive(self, device_id: str, value: str) -> bool:
        """
        open/close/stop cho cửa. AN TOÀN INTERLOCK: motor đang chạy 1 chiều sẽ
        KHÔNG nhận lệnh chiều ngược lại cho tới khi chạm đầu mút -> chèn 'stop'
        trước open/close để lệnh có hiệu lực ngay.
        """
        if value in ("open", "close"):
            await self._send_control(device_id, "stop")
            await asyncio.sleep(0.4)
        return await self._send_control(device_id, value)

    def _cancel_motion(self, device_id: str) -> None:
        task = self._motions.pop(device_id, None)
        if task and not task.done():
            task.cancel()  # không thì 'stop' trễ của nó sẽ chặn lệnh mới

    async def _known_position(self, device_id: str, travel_s: float = 0) -> Optional[int]:
        """Vị trí đáng tin để đi thẳng: đầu mút (lệnh cuối đã chạy xong) hoặc % backend đặt.
        `travel_s` = hành trình đã hiệu chỉnh — cửa chậm hơn 30s chưa được coi là đã tới."""
        shadow = await self._door_shadow(device_id)
        if shadow is None:
            return None
        _, control, control_ms = shadow
        travel = max(_DOOR_TRAVEL_SECONDS, travel_s)
        settled = control_ms is not None and time.time() - control_ms / 1000 >= travel
        if control == "open" and settled:
            return 100
        if control == "close" and settled:
            return 0
        return self._estimated_position(device_id, control, control_ms)

    async def _go_to_percent(self, device_id: str, target: int, direction: str = "open") -> bool:
        cfg = await _load_door_config(device_id)
        if not cfg or not cfg.get("open_s") or not cfg.get("close_s"):
            self.last_error = "Cửa chưa hiệu chỉnh thời gian mở/đóng"
            return False
        open_s, close_s = float(cfg["open_s"]), float(cfg["close_s"])
        current = await self._known_position(device_id, max(open_s, close_s))
        moves = plan_door_moves(current, target, open_s, close_s, direction)
        print(f"[Tuya Door] Tới {target}% ({direction}, đang {current}): {moves}")
        if not moves:
            return True
        # Lệnh đầu gửi ngay để trả đúng/sai cho người bấm; phần còn lại chạy nền
        # (endpoint không giữ HTTP 30-50s).
        first, wait = moves[0]
        if not await self._drive(device_id, first):
            return False
        self._positions.pop(device_id, None)
        self._motions[device_id] = asyncio.create_task(
            self._run_moves(device_id, wait, moves[1:], target)
        )
        return True

    async def _run_moves(self, device_id: str, wait: float, rest, target: int) -> None:
        try:
            for cmd, next_wait in rest:
                await asyncio.sleep(wait)
                if not await self._drive(device_id, cmd):
                    print(f"[Tuya Door] ❌ Chạy tới {target}% hỏng ở bước {cmd}: {self.last_error}")
                    return
                wait = next_wait
            self._positions[device_id] = (target, time.time())
        except asyncio.CancelledError:
            print(f"[Tuya Door] Hủy chạy tới {target}% (có lệnh cửa mới)")
            raise
        except Exception as e:
            print(f"[Tuya Door] Lỗi chạy tới {target}%: {e}")
        finally:
            if self._motions.get(device_id) is asyncio.current_task():
                self._motions.pop(device_id, None)

    async def set_mode(self, device_id: str, mode: str) -> bool:
        try:
            await self._ensure_connected()

            mode = str(mode).lower()
            is_switch = await self._is_switch(device_id)
            if is_switch is None:
                print(f"[Tuya] Không xác định được loại {device_id} -> KHÔNG gửi lệnh {mode}")
                return False

            # Công tắc: chỉ có on/off. KHÔNG bao giờ gửi 'control' (lệnh cửa) tới nó.
            if is_switch:
                if mode not in ("on", "off"):
                    print(f"[Tuya Switch] Bỏ qua mode không hợp lệ cho công tắc: {mode}")
                    return False
                return await self._send_switch(device_id, mode == "on")

            # Cửa: open | close | stop | "1".."99" (MỞ tới %) | "c1".."c99" (ĐÓNG chừa %);
            # chạy theo % cần đã hiệu chỉnh.
            m = re.fullmatch(r"(c?)([1-9]\d?)", mode)
            if mode not in ("open", "close", "stop") and m is None:
                print(f"[Tuya Door] Bỏ qua mode không hợp lệ cho cửa: {mode}")
                return False

            self._cancel_motion(device_id)
            if m is not None:
                return await self._go_to_percent(device_id, int(m.group(2)),
                                                 "close" if m.group(1) else "open")
            self._positions.pop(device_id, None)
            return await self._drive(device_id, mode)
        except Exception as e:
            print(f"[Tuya Door] Lỗi: {e}")
            self.last_error = f"Tuya: lỗi kết nối ({e or type(e).__name__})"
            return False

    async def close_and_verify(self, device_id: str) -> bool:
        """
        Đóng cửa cho đường TỰ ĐỘNG (lịch, kịch bản, giọng nói) + kiểm tra lại sau
        10 phút. Công tắc/không rõ loại -> chỉ là set_mode thường.
        # ponytail: task trong bộ nhớ — Render restart giữa chừng thì mất lần kiểm tra; cần bền thì lưu DB
        """
        sent_at = time.time()
        ok = await self.set_mode(device_id, "close")
        if await self._is_switch(device_id) is False:
            # Giữ tham chiếu: task không ai giữ có thể bị GC giữa chừng.
            task = asyncio.create_task(self._verify_closed(device_id, sent_at))
            self._background.add(task)
            task.add_done_callback(self._background.discard)
        return ok

    async def _verify_closed(self, device_id: str, sent_at: float,
                             delay: float = _VERIFY_CLOSE_DELAY_SECONDS,
                             attempts: int = _VERIFY_CLOSE_ATTEMPTS) -> None:
        """
        KHÔNG đóng đè lên người: cloud có lệnh mới hơn lệnh đóng của mình (ai đó
        cố ý mở/dừng) -> tôn trọng. Chỉ gửi lại khi lệnh đóng CHƯA tới (DP cũ hơn
        lúc gửi, thiết bị offline, Tuya lỗi). Thiết bị không có cảm biến: remote RF
        và vật cản cloud không thấy được.
        """
        try:
            for attempt in range(attempts + 1):
                await asyncio.sleep(delay)
                shadow = None
                try:
                    shadow = await self._door_shadow(device_id)
                except Exception as e:
                    print(f"[Tuya Door] Kiểm tra đóng: lỗi đọc {e}")
                if shadow is not None:
                    _, control, control_ms = shadow
                    if control_ms is not None and control_ms / 1000 >= sent_at - _CLOCK_SKEW_SECONDS:
                        if control == "close":
                            print(f"[Tuya Door] ✅ Kiểm tra đóng {device_id}: đã nhận lệnh đóng")
                        else:
                            print(f"[Tuya Door] Kiểm tra đóng {device_id}: có người '{control}' sau đó -> không đóng đè")
                        return
                if attempt == attempts:
                    print(f"[Tuya Door] ❌ Kiểm tra đóng {device_id}: gửi lại {attempts} lần vẫn chưa tới — bỏ cuộc")
                    return
                print(f"[Tuya Door] ⚠️ Kiểm tra đóng {device_id}: lệnh chưa tới -> gửi lại ({attempt + 1}/{attempts})")
                sent_at = time.time()
                await self.set_mode(device_id, "close")
        except Exception as e:
            print(f"[Tuya Door] Lỗi kiểm tra đóng {device_id}: {e}")
