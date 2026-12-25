# backend/app/services/scene_automation.py
"""
Kịch bản TỰ ĐỘNG: bộ máy nền kiểm ĐIỀU KIỆN của kịch bản có `auto_enabled` mỗi
`auto_interval_min` phút và chạy nhánh tương ứng — KHÔNG cần ai bấm.

    NẾU <điều kiện>  THÌ <actions>  NGƯỢC LẠI <else_actions (tùy chọn)>

Chạy theo SƯỜN (edge-triggered) — chỉ gửi lệnh khi kết quả ĐỔI so với lần đã
xử lý trước (`scenes.auto_state`):
    passed  & trước đó != passed -> chạy `actions`
    failed  & trước đó != failed -> chạy `else_actions` (không có thì chỉ ghi nhận)
    unknown (offline, lỗi đọc, cửa đang chạy...) -> KHÔNG làm gì, giữ auto_state
Kết quả không đổi ⇒ không gửi lại ⇒ người trong nhà chỉnh tay thì được tôn trọng
(vd PM2.5 vẫn > 30 mà ai đó hạ máy lọc xuống mức 1: giữ nguyên tới khi PM2.5
xuống ≤ 30 rồi vượt lại). Cửa: đóng xong -> "cửa đang mở" thành failed; có người
mở lại -> passed lần nữa -> đóng lại ở lần kiểm kế tiếp.

Chống chạy trùng giữa nhiều tiến trình (Render + worker tại nhà): CLAIM bằng
compare-and-set trên `auto_next_check_ms` + nội dung kịch bản lúc đọc — chỉ một
tiến trình đẩy được mốc kiểm kế tiếp, tiến trình đó mới đánh giá/gửi lệnh. Sửa
kịch bản giữa chừng (API reset mốc + đổi nội dung) ⇒ kết quả cũ không ghi đè.

An toàn: hệ thống tự chạy KHÔNG BAO GIỜ mở cửa cuốn hay cho mèo ăn (`auto_unsafe_reason`
— kiểm cả lúc lưu ở main.py lẫn ngay trước khi gửi ở đây). Thiết bị lấy từ DB
(hãng từ DB), hành động qua `normalize_action`, gửi + ghi lịch sử + phát /ws qua
đúng đường của bộ hẹn giờ (`scheduler._fire`, nguồn `scene`). Lệnh lỗi KHÔNG
được ghi thành công: auto_state = retry_* ⇒ lần kiểm sau thử lại nhánh đó.

Quyền: hệ thống hành động như CHÍNH NÓ (giống bộ hẹn giờ —
`household.scheduler_target_device`): mọi thiết bị còn trong DB. Ai được BẬT tự
động (owner/adult) do main.py quyết định qua `require_scene_write`.

Module này không biết HTTP; cách đọc trạng thái được tiêm vào (`read_state`):
trong API là `main._read_state_fresh` (cập nhật cache + phát /ws), trong worker
là đọc thẳng connector.
"""
import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Awaitable, Callable, Optional

from sqlalchemy import or_, select, update

from app.models.device import DeviceModel, device_kind
from app.models.scene import SceneModel
from . import scene_condition_engine as scene_conditions
from .connector_manager import device_manager
from .device_actions import normalize_action
from .scheduler import TZ, _fire, _is_connection_error

logger = logging.getLogger("SmartHome.SceneAutomation")

# Chu kỳ kiểm được phép (phút). 2 phút là sàn: mỗi lần kiểm có thể đọc cloud
# Tuya/VeSync; ngoài khung giờ thì không đọc thiết bị nào (điều kiện giờ quyết trước).
AUTO_INTERVALS = (2, 5, 10, 15, 30, 60)
DEFAULT_INTERVAL = 10

STATE_PASSED, STATE_FAILED = "passed", "failed"
STATE_RETRY_THEN, STATE_RETRY_ELSE = "retry_then", "retry_else"

_DETAIL_MAX = 300


def auto_unsafe_reason(device, action_type: Optional[str], action_value: Optional[str]) -> Optional[str]:
    """
    Hành động mà hệ thống KHÔNG được tự chạy (không có người bấm/xác nhận):
      - MỞ cửa cuốn: rủi ro an ninh (nhận nhầm điều kiện = mở cửa cho người lạ);
      - máy cho ăn: chạy lặp theo điều kiện = cho ăn nhiều lần.
    Trả lý do (tiếng Việt) hoặc None nếu được phép.
    """
    kind = device_kind(device)
    name = getattr(device, "name", None) or "Thiết bị"
    # Chạy theo % ("1".."99" mở tới, "c1".."c99" đóng chừa) cũng là MỞ cửa:
    # không biết vị trí thì về mốc bằng cách mở (preset đóng mở HẾT trước).
    value = str(action_value or "").lower()
    if kind == "curtain" and action_type == "mode" and (value == "open" or value.removeprefix("c").isdigit()):
        return f"{name}: kịch bản tự động không được MỞ cửa (chỉ đóng hoặc dừng)."
    if kind == "feeder":
        return f"{name}: kịch bản tự động không được cho ăn (tránh cho ăn lặp nhiều lần)."
    return None


def decide_branch(result: str, prev_state: Optional[str]) -> Optional[str]:
    """
    -> "then" | "else" | None. Chạy theo SƯỜN: chỉ khi kết quả khác lần đã xử lý.
    `retry_then`/`retry_else` (lần trước gửi lỗi) khác passed/failed nên tự thử lại.
    """
    if result == scene_conditions.PASSED and prev_state != STATE_PASSED:
        return "then"
    if result == scene_conditions.FAILED and prev_state != STATE_FAILED:
        return "else"
    return None


def _to_ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _eq(column, value):
    """So sánh compare-and-set, NULL-an toàn (NULL = NULL phải đúng)."""
    return column.is_(None) if value is None else column == value


def _plain_device(device) -> SimpleNamespace:
    """Giá trị thuần (dùng sau commit/rollback, ngoài session)."""
    return SimpleNamespace(id=device.id, name=device.name, brand=device.brand,
                           category=device.category, zone_id=device.zone_id,
                           is_active=device.is_active)


@dataclass(frozen=True)
class _Snap:
    """Ảnh chụp 1 kịch bản tự động lúc đọc — để quyết định VÀ để compare-and-set."""
    id: int
    name: str
    actions: Optional[str]
    else_actions: Optional[str]
    conditions: Optional[str]
    interval_min: Optional[int]
    next_check_ms: Optional[int]
    state: Optional[str]

    @classmethod
    def of(cls, s: SceneModel) -> "_Snap":
        return cls(s.id, s.name or "", s.actions, s.else_actions, s.conditions,
                   s.auto_interval_min, s.auto_next_check_ms, s.auto_state)

    @property
    def interval_ms(self) -> int:
        minutes = self.interval_min if self.interval_min in AUTO_INTERVALS else DEFAULT_INTERVAL
        return minutes * 60_000


async def _read_connector(device) -> Any:
    """Đọc trạng thái thẳng từ connector (worker — không có cache/ws của main.py)."""
    return await device_manager.get_connector(device.brand).get_device_state(device.id)


class SceneAutomation:
    """
    1 tick = đọc kịch bản tự động đến hạn → claim từng cái → đánh giá điều kiện →
    (nếu kết quả đổi) chạy nhánh → ghi kết quả. Không giữ trạng thái quan trọng
    trong RAM: chống trùng + sườn nằm trong DB.
    """

    def __init__(self, session_factory, *,
                 read_state: Optional[Callable[[Any], Awaitable[Any]]] = None,
                 invalidate_cache: Optional[Callable] = None):
        self.session_factory = session_factory
        self.read_state = read_state or _read_connector
        self.invalidate_cache = invalidate_cache

    async def tick(self, now: Optional[datetime] = None) -> dict:
        stats = {"checked": 0, "ran": 0, "failed_sends": 0}
        now = now or datetime.now().astimezone()
        now_ms = _to_ms(now)
        S = SceneModel
        async with self.session_factory() as db:
            snaps = [_Snap.of(s) for s in (await db.execute(
                select(S).where(S.auto_enabled == True,  # noqa: E712
                                or_(S.auto_next_check_ms.is_(None), S.auto_next_check_ms <= now_ms))
                .order_by(S.id)
                .execution_options(populate_existing=True)
            )).scalars().all()]
            await db.commit()
        for snap in snaps:
            try:
                await self._process(snap, now, now_ms, stats)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if _is_connection_error(e):
                    raise  # mất DB: dừng cả lượt, lượt sau thử lại
                logger.error(f"🤖 Kịch bản tự động #{snap.id} lỗi xử lý: {e}")
        return stats

    # ------------------------------------------------------------------
    async def _claim(self, snap: _Snap, now_ms: int) -> Optional[int]:
        """Đẩy mốc kiểm kế tiếp — CAS. Trả mốc mới nếu giành được, None nếu không."""
        S = SceneModel
        next_ms = now_ms + snap.interval_ms
        async with self.session_factory() as db:
            res = await db.execute(
                update(S).where(
                    S.id == snap.id, S.auto_enabled == True,  # noqa: E712
                    _eq(S.auto_next_check_ms, snap.next_check_ms),
                    _eq(S.auto_state, snap.state),
                    _eq(S.conditions, snap.conditions),
                    _eq(S.actions, snap.actions),
                    _eq(S.else_actions, snap.else_actions),
                    _eq(S.auto_interval_min, snap.interval_min),
                ).values(auto_next_check_ms=next_ms)
                .execution_options(synchronize_session=False)
            )
            await db.commit()
        return next_ms if res.rowcount == 1 else None

    async def _devices(self) -> dict:
        async with self.session_factory() as db:
            rows = (await db.execute(select(DeviceModel))).scalars().all()
            devices = {d.id: _plain_device(d) for d in rows}
            await db.commit()
        return devices

    async def _process(self, snap: _Snap, now: datetime, now_ms: int, stats: dict) -> None:
        claimed = await self._claim(snap, now_ms)
        if claimed is None:
            return  # tiến trình khác vừa kiểm / kịch bản vừa bị sửa
        stats["checked"] += 1

        conditions, broken = scene_conditions.load_stored(snap.conditions)
        if broken:
            check = scene_conditions.broken_result()
        elif not conditions:
            # API không cho bật tự động khi không có điều kiện; dữ liệu cũ/sửa tay
            # thì không chạy mù — không có điều kiện = không có gì để "đổi".
            check = {"result": scene_conditions.UNKNOWN, "reason": "Kịch bản tự động chưa có điều kiện",
                     "items": []}
        else:
            devices = await self._devices()
            # Từ đây chỉ chờ cloud — không giữ kết nối DB nào.
            check = await scene_conditions.evaluate_conditions(
                conditions, visible_devices=devices, known_ids=set(devices),
                read_state=self.read_state, now=now,
            )
        result = check["result"]
        branch = decide_branch(result, snap.state)
        stamp = now.astimezone(TZ).strftime("%H:%M")

        if branch is None:
            if result == scene_conditions.UNKNOWN:
                await self._finish(snap.id, claimed, state=snap.state,
                                   detail=f"{stamp} Chưa xác định: {check['reason']}")
            else:
                # Kết quả như lần trước — không gửi gì (tôn trọng chỉnh tay).
                await self._finish(snap.id, claimed, state=snap.state, detail=None)
            return

        raw = snap.actions if branch == "then" else snap.else_actions
        try:
            actions = json.loads(raw or "[]")
        except (TypeError, ValueError):
            actions = None
        if not isinstance(actions, list):
            await self._finish(snap.id, claimed, state=snap.state,
                               detail=f"{stamp} Hành động đã lưu bị hỏng — hãy sửa lại kịch bản")
            return
        label = "THÌ" if branch == "then" else "NGƯỢC LẠI"
        if not actions:
            # Nhánh trống (thường là NGƯỢC LẠI): chỉ ghi nhận để lần "đổi" sau còn chạy.
            new_state = STATE_PASSED if branch == "then" else STATE_FAILED
            await self._finish(snap.id, claimed, state=new_state, detail=f"{stamp} {check['reason']}")
            return

        devices = await self._devices()
        logger.info(f"🤖 Kịch bản tự động #{snap.id} “{snap.name}”: {check['reason']} → chạy {label}")
        ok_all, parts = True, []
        for a in actions:  # TUẦN TỰ như kịch bản bấm tay
            ok, text = await self._run_action(snap, devices, a if isinstance(a, dict) else {})
            ok_all = ok_all and ok
            parts.append(text)
        stats["ran"] += 1
        if not ok_all:
            stats["failed_sends"] += 1
        if ok_all:
            new_state = STATE_PASSED if branch == "then" else STATE_FAILED
        else:
            new_state = STATE_RETRY_THEN if branch == "then" else STATE_RETRY_ELSE
        detail = f"{stamp} {check['reason']} → {label}: {', '.join(parts)}"
        await self._finish(snap.id, claimed, state=new_state, detail=detail, ran_ms=now_ms)

    async def _run_action(self, snap: _Snap, devices: dict, a: dict) -> tuple:
        """Gửi 1 hành động -> (ok, nhãn ngắn). Không bao giờ ném."""
        device = devices.get(a.get("device_id"))
        if device is None:
            return False, f"{a.get('device_id') or '?'}: thiết bị không còn tồn tại"
        try:
            action_type, action_value = normalize_action(device, a.get("action_type"), a.get("action_value"))
        except ValueError as e:
            return False, f"{device.name}: {e}"
        unsafe = auto_unsafe_reason(device, action_type, action_value)
        if unsafe:
            logger.warning(f"🤖 Kịch bản tự động #{snap.id} bị chặn: {unsafe}")
            return False, unsafe
        target = SimpleNamespace(id=snap.id, brand=device.brand, device_id=device.id)
        try:
            async with self.session_factory() as db:
                ok, error = await _fire(db, target, action_type, action_value,
                                        f"Tự động: “{snap.name}”", self.invalidate_cache,
                                        brand=device.brand, source="scene")
        except Exception as e:  # mở session lỗi — _fire tự nuốt lỗi gửi/ghi, đây là lỗi DB
            logger.error(f"🤖 Kịch bản tự động #{snap.id} lỗi gửi {device.name}: {e}")
            return False, f"{device.name}: lỗi"
        word = _action_word(action_type, action_value)
        return ok, f"{device.name} {word}{'' if ok else ' (lỗi' + (': ' + error if error else '') + ')'}"

    async def _finish(self, scene_id: int, claimed_ms: int, *, state: Optional[str],
                      detail: Optional[str], ran_ms: Optional[int] = None) -> None:
        """Ghi kết quả — chỉ khi kịch bản vẫn là cái đã claim (không bị sửa giữa chừng)."""
        S = SceneModel
        values: dict = {"auto_state": state}
        if detail is not None:
            values["auto_last_detail"] = detail[:_DETAIL_MAX]
        if ran_ms is not None:
            values["auto_last_run_ms"] = ran_ms
        async with self.session_factory() as db:
            res = await db.execute(
                update(S).where(S.id == scene_id, S.auto_next_check_ms == claimed_ms)
                .values(**values).execution_options(synchronize_session=False)
            )
            await db.commit()
        if res.rowcount != 1:
            logger.info(f"🤖 Kịch bản #{scene_id} đã bị sửa trong lúc chạy — bỏ kết quả lần này.")


def _action_word(action_type: str, action_value: Optional[str]) -> str:
    if action_type == "on":
        return "Bật"
    if action_type == "off":
        return "Tắt"
    return {"open": "Mở", "close": "Đóng", "stop": "Dừng", "auto": "Tự động",
            "sleep": "Ngủ"}.get(str(action_value), f"Chế độ {action_value}")

