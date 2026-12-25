# backend/app/main.py

import sys
import os
import asyncio
import json
import logging
from datetime import datetime
from contextlib import asynccontextmanager

from dotenv import load_dotenv

# Nạp biến môi trường từ backend/.env TRƯỚC khi import các connector
# (credential Tuya/VeSync/Rojeco đọc từ os.getenv lúc khởi tạo).
load_dotenv()

from types import SimpleNamespace

from pydantic import BaseModel, Field
from fastapi import Body, FastAPI, WebSocket, WebSocketDisconnect, Depends, HTTPException, status
from fastapi.responses import Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import InterfaceError, OperationalError, TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi.responses import JSONResponse

# Import các Connector và Manager
from app.services.local_parser import match_scene, parse_command_locally
from app.services.connector_manager import device_manager, register_default_connectors

# Import AI Parser (Đã đổi thành AI dùng cho OpenRouter)
from app.services.ai_parser import parse_command_with_ai

# Vòng lặp Hẹn giờ chạy nền
from app.services.scheduler import scheduler_loop, scheduler_mode, execute_schedule_action, TZ
from app.services import command_log, device_history, realtime
from app.models.command_log import CommandLogModel
from app.services.vn_time_parser import resolve_target_days
from app.services.device_actions import normalize_action
from app.services import scene_condition_engine as scene_conditions
from app.services import scene_automation
from typing import Any, Literal

# Tạm thời comment Automation Engine để tránh lỗi chưa hoàn thiện
# from app.services.automation_engine import automation_engine, AutomationRule

# Import Database
from app.core.auth import app_token_secret, auth_status, get_current_user, issue_app_token
from app.core.database import AsyncSessionLocal, get_db, init_db_async, IS_SQLITE
from app.core.household import (
    DEVICE_ORDER_MAX_ID_LEN,
    DEVICE_ORDER_MAX_ITEMS,
    accessible_zones,
    device_order_of,
    device_query,
    get_current_member,
    get_member,
    member_to_dict,
    provision_member,
    realtime_audience,
    require_can_schedule,
    require_device_access,
    require_owner,
    require_scene_write,
    require_schedule_write,
    sanitize_device_order,
    schedule_query,
    visible_device_ids,
    visible_devices,
    zone_ids_of,
)
from app.models.member import ROLES, STATUSES, MemberModel
from app.models.zone import MemberZoneAccessModel, ZoneModel
from app.models.device import DEVICE_CATEGORIES, DeviceModel, device_kind
from app.models.schedule import ScheduleModel  # đăng ký bảng schedules với Base
from app.models.scene import SceneModel
from app.models.floor_plan import FLOOR_PLAN_ID, FloorPlanModel
from app.services import floor_plan

import time
from fastapi import Request

# =========================================================
# CẤU HÌNH HỆ THỐNG GHI LOG CHUYÊN NGHIỆP
# =========================================================
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger("SmartHome.Main")

# =========================================================
# FIX UTF-8 tiếng Việt trên Windows terminal
# =========================================================
os.environ["PYTHONIOENCODING"] = "utf-8"
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

# =========================================================
# Tạo Database
# =========================================================
# ⚠️ KHÔNG khởi tạo DB ở tầng import: exception ở đây làm uvicorn chết với
# "Error loading ASGI app" — không route nào chạy, kể cả /health, nên không thể
# phân biệt "lỗi DB" với "app chết". Việc này được gọi trong lifespan (bọc
# try/except) để app còn boot ở chế độ degraded và /health nói rõ nguyên nhân.
db_ready = False


# init_db() nằm ở app/core/database.py: create_all -> thêm cột thiếu -> bật RLS
# (Postgres) -> seed thiết bị nếu rỗng -> verify_schema (raise nếu lệch).

# =========================================================
# Lifespan: khởi động connector + vòng lặp Hẹn giờ (Scheduler)
# =========================================================
@asynccontextmanager
async def lifespan(app: FastAPI):
    global db_ready
    logger.info("Đang khởi tạo Database (%s)...", "SQLite" if IS_SQLITE else "Postgres")
    try:
        await init_db_async()
        db_ready = True
        logger.info("✅ Database sẵn sàng.")
        if IS_SQLITE:
            # Trên Render ổ đĩa là ephemeral: container dựng lại mỗi lần deploy
            # nên file SQLite bị ghi đè -> lịch hẹn của người dùng mất sạch.
            logger.warning(
                "⚠️ Đang dùng SQLite. Nếu đây là Render, lịch hẹn sẽ MẤT mỗi lần "
                "deploy — đặt DATABASE_URL trỏ tới Postgres (xem docs/SUPABASE_SETUP.md)."
            )
    except Exception as e:
        # Boot degraded: /health vẫn trả lời để UptimeRobot không flatline và
        # để log nói rõ đây là lỗi DB, không phải app chết.
        logger.error(f"❌ Khởi tạo DB thất bại — app chạy ở chế độ degraded: {e}")

    # Xác thực: nói to lúc boot. Chạy mở mà không ai biết là kịch bản tệ nhất.
    auth_on, why = auth_status()
    if auth_on:
        logger.info("🔒 Xác thực BẬT (%s).", why)
        if not app_token_secret():
            logger.error(
                "❌ Xác thực BẬT nhưng THIẾU APP_TOKEN_SECRET — Home Widget và shortcut "
                "sẽ hỏng âm thầm (không cấp được app-token). Đặt APP_TOKEN_SECRET trên Render."
            )
    else:
        logger.warning(
            "🔓 Xác thực TẮT (%s) — mọi request được coi là chủ nhà. "
            "Đúng cho giai đoạn chưa gắn đăng nhập; đặt SUPABASE_URL để bật.",
            why,
        )

    logger.info("Bắt đầu khởi động các connector...")
    # Dùng chung với worker hẹn giờ tại nhà (backend/worker/) — 1 bản connector.
    # Lỗi 1 hãng không làm sập cả app.
    await register_default_connectors(device_manager)

    # --- Vòng lặp Hẹn giờ (server luôn thức nhờ UptimeRobot ping /health) ---
    # DB chết thì KHÔNG chạy scheduler: tick 30s sẽ log stack trace vĩnh viễn.
    # SCHEDULER_ENABLED: 1 (mặc định) | 0 (worker tại nhà lo hết) | auto (đứng
    # chờ khi worker còn nhịp tim). Chạy song song với worker KHÔNG bắn trùng —
    # mỗi lần đến hạn được giành bằng claim nguyên tử trong DB.
    sched_mode = scheduler_mode()
    scheduler_task = (
        # read_state: kịch bản TỰ ĐỘNG (chạy cùng vòng lặp) đọc trạng thái qua
        # _read_state_fresh ⇒ mỗi lần kiểm cũng cập nhật cache + phát /ws.
        asyncio.create_task(scheduler_loop(invalidate_cache=_cache_invalidate, mode=sched_mode,
                                           read_state=lambda d: _read_state_fresh(d)))
        if db_ready and sched_mode != "off" else None
    )
    if sched_mode == "off":
        logger.warning("⏰ Scheduler trong API TẮT (SCHEDULER_ENABLED=0) — lịch chỉ chạy khi "
                       "worker tại nhà (python -m worker) đang chạy.")
    elif scheduler_task is None:
        logger.warning("⏰ Scheduler KHÔNG khởi động vì DB chưa sẵn sàng.")

    # /ws: heartbeat + watcher. Không có DB thì /ws từ chối mọi kết nối (không
    # kiểm được quyền) nên cũng không cần chạy.
    if db_ready:
        realtime.manager.start()

    yield

    await realtime.manager.stop()
    # Shutdown: dừng scheduler sạch sẽ
    if scheduler_task is not None:
        scheduler_task.cancel()
        try:
            await scheduler_task
        except asyncio.CancelledError:
            pass
    logger.info("Đã dừng scheduler & shutdown app.")

app = FastAPI(title="Smart Home System API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# =========================================================
# DB tạm không dùng được -> 503 (thay vì 500 trần)
# =========================================================
_DB_UNAVAILABLE = "Máy chủ tạm thời không kết nối được cơ sở dữ liệu — thử lại sau ít giây."


async def _db_unavailable(request: Request, exc: Exception):
    """
    Mất kết nối Postgres (mạng/Supabase bảo trì), hết kết nối trong pool sau
    pool_timeout, hay connect/command timeout của asyncpg: lỗi TẠM THỜI của hạ
    tầng, không phải bug. Session của request đã được get_db đóng (rollback,
    trả/hủy kết nối) trước khi tới đây; pool_pre_ping lo nối lại ở request sau.
    App coi mọi mã khác 200/401/403 là lỗi chung nên 503 tương thích app cũ.
    """
    logger.warning(f"DB không dùng được ({request.url.path}): {type(exc).__name__}: "
                   f"{str(exc).splitlines()[0][:200] if str(exc) else ''}")
    return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        content={"status": "error", "message": _DB_UNAVAILABLE})


for _exc in (OperationalError, InterfaceError, PoolTimeoutError, TimeoutError, ConnectionError):
    app.add_exception_handler(_exc, _db_unavailable)


# =========================================================
# Tiện ích DB (AsyncSession)
# =========================================================
async def _get(db: AsyncSession, model, *where):
    """Hàng đầu tiên khớp điều kiện, hoặc None (thay cho query(...).filter(...).first())."""
    return (await db.execute(select(model).where(*where).limit(1))).scalars().first()


async def _count(db: AsyncSession, model, *where) -> int:
    return (await db.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


async def _release(db: AsyncSession) -> None:
    """
    Kết thúc transaction đọc TRƯỚC khi chờ cloud (Tuya/VeSync — có khi vài giây):
    trả kết nối về pool thay vì giữ "idle in transaction" suốt lúc chờ. Object đã
    nạp vẫn dùng được (expire_on_commit=False). Lần dùng `db` kế tiếp tự mở
    transaction mới.
    """
    await db.commit()


# =========================================================
# API - Get Devices
# =========================================================
class DoorPreset(BaseModel):
    name: str = Field(min_length=1, max_length=30)
    percent: int = Field(ge=1, le=99)  # % MỞ cuối; 0/100 đã là nút Đóng/Mở
    # Chiều chạy: open = "mở tới X%" (mode "X"), close = "đóng chừa X%" (mode "cX").
    # Không gửi = open (dữ liệu/app cũ giữ nguyên nghĩa).
    dir: Literal["open", "close"] = "open"


class DoorConfig(BaseModel):
    """Cửa cuốn theo %: thời gian chạy hết hành trình (giây) + mức mở tùy chọn."""
    open_s: float = Field(ge=3, le=120)
    close_s: float = Field(ge=3, le=120)
    presets: list[DoorPreset] = Field(default_factory=list, max_length=8)


class DeviceUpdate(BaseModel):
    """PATCH /api/devices/{id} — chỉ field nào gửi mới được sửa (exclude_unset)."""
    name: str | None = None
    zone_id: int | None = None   # null tường minh = đưa về "hộp thư đến"
    category: str | None = None
    door_config: DoorConfig | None = None  # null tường minh = bỏ hiệu chỉnh


class ZoneCreate(BaseModel):
    name: str
    sort_order: int = 0
    is_shared: bool = False


class ZoneUpdate(BaseModel):
    name: str | None = None
    sort_order: int | None = None
    is_shared: bool | None = None


def _zone_to_dict(z: ZoneModel) -> dict:
    return {"id": z.id, "name": z.name, "sort_order": z.sort_order, "is_shared": bool(z.is_shared)}


class MeUpdate(BaseModel):
    """PATCH /api/me — chỉ thông tin hiển thị của CHÍNH MÌNH, không có vai/trạng thái."""
    display_name: str | None = None
    avatar_color: str | None = None  # "#RRGGBB"; null tường minh = về màu tự động
    # Thứ tự thiết bị trên Dashboard (list id). null tường minh = về thứ tự mặc định.
    sort_order: list[str] | None = None


class MemberUpdate(BaseModel):
    """PATCH /api/members/{user_id} — zone_ids thay CẢ BỘ, không phải add/remove."""
    role: str | None = None
    status: str | None = None
    display_name: str | None = None
    zone_ids: list[int] | None = None


def _device_to_dict(d: DeviceModel, zone: ZoneModel | None = None) -> dict:
    return {
        "id": d.id,
        "name": d.name,
        "brand": d.brand,
        "is_active": d.is_active,
        "zone_id": d.zone_id,
        "zone_name": zone.name if zone else None,
        "zone_shared": bool(zone.is_shared) if zone else False,
        "category": d.category,
        "door_config": json.loads(d.door_config) if d.door_config else None,
    }


@app.get("/api/devices")
async def get_all_devices(
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    # device_query đã lọc theo khu được cấp — kid/guest không thấy khu khác,
    # và thiết bị chưa phân khu (zone_id NULL) tự rơi ra ngoài INNER JOIN.
    rows = (await db.execute(
        device_query(member)
        .outerjoin(ZoneModel, ZoneModel.id == DeviceModel.zone_id)
        .add_columns(ZoneModel)
        .order_by(ZoneModel.sort_order, DeviceModel.name)
    )).all()
    return {"status": "success", "data": [_device_to_dict(d, z) for d, z in rows]}

# =========================================================
# API - Add & Delete Device (chỉ chủ nhà)
# =========================================================
@app.post("/api/devices")
async def add_device(
    id: str,
    name: str,
    brand: str,
    zone_id: int | None = None,
    category: str | None = None,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(require_owner),
):
    # Thiết bị mới thiếu category sẽ bị suy loại theo tên/hãng — một công tắc
    # Tuya tên lạ thành "cửa cuốn". Cho đặt ngay lúc thêm.
    if category is not None and category not in DEVICE_CATEGORIES:
        return {"status": "error", "message": f"Loại không hợp lệ. Hợp lệ: {list(DEVICE_CATEGORIES)}"}
    try:
        # Idempotent: thêm lại id đã có = "đã có trong nhà", không phải lỗi.
        # Client retry (mạng chập chờn) không nên báo đỏ.
        existing = await _get(db, DeviceModel, DeviceModel.id == id)
        if existing:
            return {"status": "success", "message": f"Thiết bị đã có trong nhà: {existing.name}"}

        if zone_id is not None and not await _get(db, ZoneModel, ZoneModel.id == zone_id):
            return {"status": "error", "message": "Khu vực không tồn tại."}

        db.add(DeviceModel(id=id, name=name, brand=brand, is_active=True, zone_id=zone_id,
                           category=category))
        await db.commit()
        logger.info(f"Đã thêm thiết bị mới: {name} ({brand})")
        return {"status": "success", "message": f"Đã thêm: {name}"}
    except Exception as e:
        await db.rollback()
        logger.error(f"Lỗi thêm thiết bị: {e}")
        return {"status": "error", "message": f"Lỗi: {str(e)}"}


@app.patch("/api/devices/{device_id}")
async def update_device(
    device_id: str,
    body: DeviceUpdate,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(require_owner),
):
    """Đổi tên / gán khu vực / đặt loại. Đây là cách thiết bị được gán phòng."""
    device = await _get(db, DeviceModel, DeviceModel.id == device_id)
    if device is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Không tìm thấy thiết bị.")

    fields = body.model_dump(exclude_unset=True)
    if "zone_id" in fields and fields["zone_id"] is not None:
        if not await _get(db, ZoneModel, ZoneModel.id == fields["zone_id"]):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Khu vực không tồn tại.")
    # null tường minh = bỏ loại, client quay về suy từ tên.
    if fields.get("category") is not None and fields["category"] not in DEVICE_CATEGORIES:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"Loại không hợp lệ. Hợp lệ: {list(DEVICE_CATEGORIES)}"
        )

    if "door_config" in fields:
        fields["door_config"] = json.dumps(fields["door_config"], ensure_ascii=False) \
            if fields["door_config"] is not None else None
    for key, value in fields.items():
        setattr(device, key, value)
    await db.commit()
    await db.refresh(device)

    zone = None
    if device.zone_id is not None:
        zone = await _get(db, ZoneModel, ZoneModel.id == device.zone_id)
    return {"status": "success", "data": _device_to_dict(device, zone)}


@app.delete("/api/devices/{device_id}")
async def delete_device(
    device_id: str,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(require_owner),
):
    # Dùng Depends(get_db) để session luôn được đóng (kể cả khi lỗi) — tránh leak.
    try:
        device = await _get(db, DeviceModel, DeviceModel.id == device_id)
        if not device:
            return {"status": "error", "message": "Không tìm thấy thiết bị để xóa."}

        # Xóa luôn lịch của thiết bị. Không làm thì lịch mồ côi vẫn được
        # scheduler bắn vào một thiết bị không còn tồn tại, mỗi ngày, mãi mãi.
        orphans = await _count(db, ScheduleModel, ScheduleModel.device_id == device_id)
        if orphans:
            await db.execute(delete(ScheduleModel).where(ScheduleModel.device_id == device_id))

        await db.delete(device)
        await db.commit()
        logger.info(f"Đã xóa thiết bị {device_id} (kèm {orphans} lịch hẹn)")
        return {
            "status": "success",
            "message": f"Đã xóa thiết bị {device_id}"
            + (f" và {orphans} lịch hẹn của nó" if orphans else ""),
        }
    except Exception as e:
        await db.rollback()
        logger.error(f"Lỗi xóa thiết bị: {e}")
        return {"status": "error", "message": str(e)}

# =========================================================
# CACHE TRẠNG THÁI NGẮN HẠN
# Poll định kỳ từ nhiều card có thể gọi status liên tục -> cache ~3s để
# giảm số lần gọi cloud (Tuya/VeSync), tăng tốc phản hồi. Bị xóa ngay sau
# mỗi lệnh điều khiển để lần đọc kế tiếp lấy trạng thái mới.
# =========================================================
_STATUS_CACHE_TTL = 3.0  # giây
_status_cache: dict = {}  # {(brand, device_id): (monotonic_ts, data, read_at_ms)}

def _cache_entry(brand: str, device_id: str, max_age: float = _STATUS_CACHE_TTL):
    """(monotonic_ts, data, read_at_ms) nếu bản cache trẻ hơn `max_age` giây."""
    entry = _status_cache.get((brand, device_id))
    if entry and (time.monotonic() - entry[0]) < max_age:
        return entry
    return None

def _cache_get(brand: str, device_id: str):
    entry = _cache_entry(brand, device_id)
    return entry[1] if entry else None

def _cache_set(brand: str, device_id: str, data, read_at_ms: int | None = None):
    _status_cache[(brand, device_id)] = (time.monotonic(), data, read_at_ms or realtime.now_ms())

def _cache_invalidate(brand: str, device_id: str):
    _status_cache.pop((brand, device_id), None)

# Session cho việc chạy NGOÀI session của request: /ws, đọc nền, và mọi lần ghi
# DB xảy ra SAU khi chờ cloud (lịch sử lệnh, thay đổi ngoài app). Session ngắn,
# riêng cho từng việc: AsyncSession KHÔNG được dùng đồng thời từ nhiều task
# (trợ lý giọng nói gửi nhiều lệnh song song; điều kiện kịch bản đọc song song).
# Test thay bằng DB tạm.
_realtime_session = AsyncSessionLocal

async def _with_session(fn):
    """`await fn(db)` trên một AsyncSession mới; luôn đóng (rollback phần dở)."""
    async with _realtime_session() as db:
        return await fn(db)

async def _observe_external(device, state: dict) -> None:
    """Ghi thay đổi ngoài app (chỉ máy lọc VeSync — Tuya có nhật ký riêng).
    Lỗi ghi lịch sử không được làm hỏng kết quả đọc."""
    if getattr(device, "brand", None) != "vesync":
        return
    try:
        await _with_session(lambda s: device_history.observe_state(s, device, state))
    except Exception as e:
        logger.warning(f"observe_state lỗi {device.id}: {e}")

async def _read_and_publish(device) -> tuple[Any, int]:
    """
    MỌI lần đọc trạng thái THẬT (không phải cache) đi qua đây: connector → cache
    → ghi nhận đổi ngoài app → phát /ws nếu trạng thái đổi. Nhờ vậy một máy
    đang poll dự phòng, vòng xác nhận sau lệnh, điều kiện kịch bản hay watcher
    đều giúp mọi máy khác cập nhật. Trả (state, read_at_ms = lúc BẮT ĐẦU đọc).
    Lỗi connector ném ra ngoài như trước.
    """
    read_at = realtime.now_ms()
    connector = device_manager.get_connector(device.brand)
    state = await connector.get_device_state(device.id)
    _cache_set(device.brand, device.id, state, read_at)
    if isinstance(state, dict):
        await _observe_external(device, state)
    realtime.manager.notify_state(device.id, device.brand, state, read_at)
    return state, read_at

async def _read_state_fresh(device: DeviceModel) -> dict:
    """
    Đọc trạng thái THẬT, bỏ qua cache — cho điều kiện kịch bản: cache 3s có thể
    là trạng thái từ trước một lệnh vừa gửi, quyết định chạy/bỏ qua dựa vào nó
    là sai. Lỗi connector ném ra ngoài (engine coi là unknown).
    """
    state, _ = await _read_and_publish(device)
    return state

async def _record_command(device, *, action_type: str | None, action_value: str | None,
                          source: str, success: bool, member: MemberModel | None = None,
                          detail: str | None = None, device_id: str | None = None) -> None:
    """
    Sau khi connector trả kết quả: ghi lịch sử TRƯỚC, rồi phát /ws. Cả hai không
    bao giờ ném — lỗi ghi/phát không được làm hỏng lệnh đã chạy. Lệnh lỗi KHÔNG
    phát sự kiện (notify_command tự bỏ khi success khác True).
    Ghi trên session RIÊNG (xem `_realtime_session`).
    """
    try:
        await _with_session(lambda s: command_log.record(
            s, device=device, device_id=device_id, action_type=action_type,
            action_value=action_value, source=source, success=success,
            member=member, detail=detail))
    except Exception as e:  # mở session lỗi (DB rớt/pool cạn) — lệnh đã chạy rồi
        logger.warning(f"Không ghi được lịch sử lệnh {device_id or getattr(device, 'id', '?')}: {e}")
    realtime.manager.notify_command(device, action_type=action_type, action_value=action_value,
                                    source=source, success=success, member=member)

async def _log_control(device: DeviceModel, action_type: str, action_value: str | None,
                       via: str, member: MemberModel, ok: bool, error: str | None = None) -> None:
    """Ghi lịch sử cho endpoint control. `via` do app tự khai — chỉ nhận giá trị
    trong CLIENT_SOURCES, lạ thì coi là "app" (client không giả được nguồn khác)."""
    source = via if via in command_log.CLIENT_SOURCES else "app"
    await _record_command(device, action_type=action_type, action_value=action_value,
                          source=source, success=ok, member=member, detail=error)

# =========================================================
# API - Test Control Device (Action & Mode)
# =========================================================
@app.get("/api/test-control/{brand}/{device_id}")
async def test_control(
    brand: str,
    device_id: str,
    action: str = "on",
    via: str = "app",
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    # Hãng lấy từ DB, không tin URL: sai hãng = gửi id tới nhầm connector + lệch key cache.
    device = await require_device_access(db, member, device_id)
    brand = device.brand
    # Trước đây mọi giá trị khác "on" (gõ sai, "open", "toggle"...) đều thành
    # turn_off — với cửa cuốn là ĐÓNG CỬA.
    if action not in ("on", "off"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "action phải là on hoặc off")
    await _release(db)  # không giữ kết nối DB trong lúc chờ cloud
    try:
        connector = device_manager.get_connector(brand)
        if hasattr(connector, "last_error"):
            connector.last_error = None  # không trả nhầm lỗi của lệnh trước
        if action == "on":
            ok = await connector.turn_on(device_id)
        else:
            ok = await connector.turn_off(device_id)
        _cache_invalidate(brand, device_id)
        await _log_control(device, action, None, via, member, ok)
        if not ok:
            reason = getattr(connector, "last_error", None)
            logger.warning(f"Lệnh {action} cho {device_id} qua {brand} không thành công: {reason}")
            return {"status": "error", "message": reason or f"Thiết bị không nhận lệnh {action}"}
        logger.info(f"Đã thực hiện lệnh {action} cho thiết bị {device_id} qua {brand}")
        return {"status": "success", "message": f"Đã {action} thiết bị {device_id} ({brand})"}
    except Exception as e:
        logger.error(f"Lỗi điều khiển {brand}: {e}")
        await _log_control(device, action, None, via, member, False, str(e))
        return {"status": "error", "message": str(e)}

@app.get("/api/test-control/{brand}/{device_id}/mode")
async def test_control_mode(
    brand: str,
    device_id: str,
    mode: str,
    via: str = "app",
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    # Hãng lấy từ DB, không tin URL: sai hãng = gửi id tới nhầm connector + lệch key cache.
    device = await require_device_access(db, member, device_id)
    brand = device.brand
    await _release(db)  # không giữ kết nối DB trong lúc chờ cloud
    try:
        connector = device_manager.get_connector(brand)
        if hasattr(connector, 'set_mode'):
            if hasattr(connector, "last_error"):
                connector.last_error = None  # không trả nhầm lỗi của lệnh trước
            ok = await connector.set_mode(device_id, mode)
            _cache_invalidate(brand, device_id)
            await _log_control(device, "mode", mode, via, member, ok)
            if not ok:
                reason = getattr(connector, "last_error", None)
                logger.warning(f"Đổi chế độ {mode} cho {device_id} qua {brand} không thành công: {reason}")
                return {"status": "error", "message": reason or f"Thiết bị không nhận chế độ {mode}"}
            logger.info(f"Đã chuyển chế độ {mode} cho thiết bị {device_id} qua {brand}")
            return {"status": "success", "message": f"Đã chuyển sang chế độ {mode}"}
        else:
            return {"status": "error", "message": "Thiết bị không hỗ trợ đổi chế độ"}
    except Exception as e:
        logger.error(f"Lỗi đổi chế độ {brand}: {e}")
        await _log_control(device, "mode", mode, via, member, False, str(e))
        return {"status": "error", "message": str(e)}

# =========================================================
# API - Lấy trạng thái THẬT của thiết bị (query từ phần cứng)
# =========================================================
@app.get("/api/devices/{brand}/{device_id}/status")
async def get_device_status(
    brand: str,
    device_id: str,
    fresh: bool = False,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    # Hãng lấy từ DB, không tin URL: sai hãng = gửi id tới nhầm connector + lệch key cache.
    device = await require_device_access(db, member, device_id)
    brand = device.brand
    await _release(db)  # không giữ kết nối DB trong lúc chờ cloud
    try:
        # fresh=1: bỏ qua cache (client gọi ngay sau lệnh điều khiển để lấy
        # trạng thái mới nhất). Poll định kỳ vẫn dùng cache bình thường.
        # read_at_ms (giờ máy chủ, lúc bắt đầu đọc): app so với sự kiện /ws để
        # không để kết quả CŨ về muộn ghi đè trạng thái mới hơn. Trường thêm —
        # app cũ bỏ qua.
        if not fresh:
            entry = _cache_entry(brand, device_id)
            if entry is not None:
                return {"status": "success", "data": entry[1], "cached": True, "read_at_ms": entry[2]}
        state, read_at = await _read_and_publish(device)
        return {"status": "success", "data": state, "read_at_ms": read_at}
    except Exception as e:
        logger.error(f"Lỗi lấy trạng thái {brand}/{device_id}: {e}")
        return {"status": "error", "message": str(e)}

# =========================================================
# API - Nhận Lệnh Giọng Nói (AI OpenRouter)
# =========================================================
def _action_label_vn(action_type: str, action_value: str | None) -> str:
    """Nhãn tiếng Việt cho 1 hành động — dùng chung cho thi hành ngay lẫn hẹn giờ."""
    if action_type in ("on", "turn_on"):
        return "Bật"
    if action_type in ("off", "turn_off"):
        return "Tắt"
    if action_value == "open":
        return "Mở"
    if action_value == "close":
        return "Đóng"
    if action_value == "stop":
        return "Dừng"
    return f"Chế độ {action_value}"

async def _execute_device_action(device: DeviceModel | None, verb: str | None, mode: str | None,
                                 requested_id: str | None = None, *,
                                 member: MemberModel | None = None, source: str = "voice",
                                 detail: str | None = None) -> dict:
    """
    Thi hành 1 hành động "không qua UI" (trợ lý AI, kịch bản) trên `device`.
    `device` PHẢI lấy từ danh sách đã lọc theo quyền (device_query) — None nghĩa
    là thiết bị không tồn tại hoặc ngoài khu của người gọi. Hãng lấy từ hàng DB,
    không bao giờ từ dữ liệu AI trả về. Trả bubble {"device_name","action","success"}.
    Không nhận session của request: chạy song song được (trợ lý giọng nói).
    """
    if device is None:
        return {"device_name": requested_id or "?", "action": "Không có quyền hoặc không tìm thấy thiết bị",
                "success": False}
    try:
        action_type, action_value = normalize_action(device, verb, mode)
    except ValueError as e:
        return {"device_name": device.name, "action": str(e), "success": False}

    success = False
    try:
        success = await execute_schedule_action(
            device.brand, device.id, action_type, action_value, invalidate_cache=_cache_invalidate,
        )
    except Exception as e:
        logger.error(f"[Action Error] {device.brand}/{device.id}: {e}")
    await _record_command(device, action_type=action_type, action_value=action_value,
                          source=source, success=success, member=member, detail=detail)
    return {"device_name": device.name, "action": _action_label_vn(action_type, action_value),
            "success": success}

async def _create_schedule_from_intent(action: dict, devices_by_id: dict,
                                       member: MemberModel) -> dict:
    """
    Tạo lịch hẹn từ intent 'schedule' của local parser / AI.
    Trả về bubble chat {"device_name","action","success"} — KHÔNG chạm connector.
    Cùng luật quyền với POST /api/schedules: guest không tạo lịch, và chỉ thiết
    bị trong khu được cấp.
    """
    dev_id = action.get("id")
    device_obj = devices_by_id.get(dev_id)
    dev_name = device_obj.name if device_obj else (dev_id or "?")
    try:
        require_can_schedule(member)
    except HTTPException as e:
        return {"device_name": dev_name, "action": f"Lỗi hẹn giờ: {e.detail}", "success": False}
    if device_obj is None:
        return {"device_name": dev_name, "action": "Lỗi hẹn giờ: không có quyền hoặc không tìm thấy thiết bị",
                "success": False}
    try:
        action_type, action_value = normalize_action(device_obj, action.get("action"), action.get("mode"))
        end_time = action.get("end_time")
        end_action_type = end_action_value = None
        if end_time:
            try:
                end_action_type, end_action_value = normalize_action(
                    device_obj, action.get("end_action"), action.get("end_mode"))
            except ValueError:
                end_time = None  # khoảng không có hành động kết thúc hợp lệ -> lịch đơn

        days, one_shot, rolled = resolve_target_days(
            action.get("time", ""), int(action.get("day_offset", 0) or 0),
            bool(action.get("recurring_daily", False)), datetime.now(TZ),
        )
        # Session RIÊNG: lỗi ghi -> rollback chỉ ở session này. Rollback trên session
        # của request sẽ expire các thiết bị mà lệnh chạy sau trong cùng câu còn dùng.
        fields = dict(
            name="Tạo bởi trợ lý", brand=device_obj.brand, device_id=device_obj.id,
            action_type=action_type, action_value=action_value,
            time=action.get("time", ""), days=days,
            end_time=end_time, end_action_type=end_action_type,
            end_action_value=end_action_value, one_shot=one_shot,
            created_by=member.user_id,
        )
        sch = await _with_session(lambda s: _create_schedule_row(s, **fields))
        prefix = "ngày mai " if (rolled or int(action.get("day_offset", 0) or 0) > 0) else ""
        label = _action_label_vn(action_type, action_value)
        if sch.end_time:
            end_label = _action_label_vn(end_action_type, end_action_value)
            action_ui = f"Đã hẹn {prefix}{sch.time}→{sch.end_time} • {label}, kết thúc: {end_label}"
        else:
            action_ui = f"Đã hẹn {prefix}{sch.time} • {label}"
        if not days and not one_shot:
            action_ui += " (mỗi ngày)"
        return {"device_name": dev_name, "action": action_ui, "success": True}
    except ValueError as e:
        return {"device_name": dev_name, "action": f"Lỗi hẹn giờ: {e}", "success": False}
    except Exception as e:
        logger.error(f"[AI Schedule Error] {e}")
        return {"device_name": dev_name, "action": "Lỗi hẹn giờ: không tạo được lịch", "success": False}

class VoiceCommand(BaseModel):
    text: str

@app.post("/api/ai/parse")
async def parse_voice_command(
    command: VoiceCommand,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    # Depends(get_db): session tự đóng kể cả khi query lỗi — tránh leak.
    # device_query: scoping theo khu là TỰ ĐỘNG — parser chỉ nhìn thấy thiết bị
    # member được phép dùng, nên "bật đèn" của kid không chạm được khu khác.
    # Thứ tự cố định: parser chọn "thiết bị đầu tiên của loại X" phải tất định.
    devices = await visible_devices(db, member, DeviceModel.id)

    text_lower = command.text.lower()
    logger.info(f"Nhận lệnh giọng nói: '{command.text}'")
    actions = []

    # ---------------------------------------------------------
    # KỊCH BẢN: "ra khỏi nhà", "chạy kịch bản đi ngủ"... — xét TRƯỚC tường lửa
    # từ khóa thiết bị (tên kịch bản thường không chứa tên thiết bị nào).
    # ---------------------------------------------------------
    scene = match_scene(text_lower, list((await db.execute(select(SceneModel))).scalars().all()))
    if scene is not None:
        devices_by_id = {d.id: d for d in devices}
        opens_door = any(
            # Chạy theo % ("1".."99" / "c1".."c99") cũng là mở cửa.
            (a.get("action_value") == "open" or str(a.get("action_value") or "").removeprefix("c").isdigit())
            and a.get("device_id") in devices_by_id
            and device_kind(devices_by_id[a["device_id"]]) == "curtain"
            # Cả hai nhánh: nhánh NGƯỢC LẠI cũng có thể là "mở cửa".
            for a in _load_actions(scene.actions) + _load_actions(scene.else_actions)
        )
        # Nhận dạng giọng nói nghe nhầm là có: kịch bản MỞ CỬA chỉ chạy từ màn
        # hình (có hộp xác nhận), không chạy bằng giọng nói.
        if opens_door:
            return {"status": "success", "ai_understood": [], "execution_results": [{
                "device_name": scene.name, "success": False,
                "action": "Kịch bản này mở cửa — hãy chạy trên màn hình chính để xác nhận",
            }]}
        data = await _run_scene(db, member, scene)
        if not data["executed"]:
            return {"status": "success", "ai_understood": [{"intent": "scene", "id": scene.id}],
                    "execution_results": [{
                        "device_name": scene.name, "success": False,
                        "action": f"{_scene_skip_message(data)} {data['conditions']['reason']}",
                    }]}
        results = data["results"] + ([{
            "device_name": scene.name, "success": False,
            "action": f"Bỏ qua {data['skipped']} thiết bị ngoài khu của bạn",
        }] if data["skipped"] else [])
        return {"status": "success", "ai_understood": [{"intent": "scene", "id": scene.id}],
                "execution_results": results}
    
    # ---------------------------------------------------------
    # BỨC TƯỜNG LỬA: KIỂM TRA TỪ KHÓA THIẾT BỊ
    # ---------------------------------------------------------
    # Danh sách các từ khóa liên quan đến thiết bị trong nhà
    device_keywords = ["quạt", "lọc", "không khí", "mèo", "ăn", "hạt", "cửa", "cuốn", "đèn", "tất cả",
                       "bơm", "tăng áp", "hết", "toàn bộ",
                       "hẹn", "lịch"]  # từ khóa hẹn giờ: cho câu tạo lịch đi qua tường lửa
    
    # Nếu câu nói KHÔNG chứa bất kỳ từ khóa nào ở trên -> Chặn luôn
    if not any(kw in text_lower for kw in device_keywords):
        logger.info("❌ Câu lệnh không chứa thiết bị. Bỏ qua AI.")
        return {"status": "success", "ai_understood": [], "execution_results": []}
    
    # KIỂM TRA CÂU PHỨC
    complex_keywords = [" và ", " rồi ", " với ", " nhưng "]
    is_complex_sentence = any(kw in text_lower for kw in complex_keywords)

    if not is_complex_sentence:
        actions = parse_command_locally(text_lower, devices)

    if actions:
        logger.info(f"⚡ Local Parser đã hiểu lệnh: {actions}")
    else:
        logger.info("🤖 Chuyển cho AI phân tích câu nói...")
        await _release(db)  # gọi AI mất vài giây — không giữ kết nối DB
        actions = await parse_command_with_ai(command.text, devices)

    # 3. Thực thi lệnh
    # Chỉ thiết bị trong `devices` (đã lọc theo khu) mới được chạm. id do AI trả
    # về KHÔNG được tin: kid có thể ép câu sang nhánh AI rồi đọc id khu khác.
    devices_by_id = {d.id: d for d in devices}

    # AI có thể trả object/null thay vì list -> bỏ qua thay vì 500.
    actions = [a for a in actions if isinstance(a, dict)] if isinstance(actions, list) else []
    results: list = [None] * len(actions)

    # Ý ĐỊNH HẸN GIỜ: tạo lịch trong DB, TUYỆT ĐỐI không gọi connector. Chạy
    # TUẦN TỰ, mỗi lịch một session ngắn riêng.
    device_jobs = []
    for i, action in enumerate(actions):
        if action.get("intent") == "schedule":
            results[i] = await _create_schedule_from_intent(action, devices_by_id, member)
        else:
            device_jobs.append((i, action))
    await _release(db)

    # Bắn TẤT CẢ các lệnh IoT cùng một lúc (Tốc độ x2, x3)
    # Nếu câu nói có 3 thiết bị, nó sẽ chạy song song cả 3 (mỗi lệnh ghi lịch
    # sử bằng session riêng).
    outcomes = await asyncio.gather(*(
        _execute_device_action(
            devices_by_id.get(action.get("id")), action.get("action"), action.get("mode"),
            requested_id=action.get("id"),
            member=member, source="voice", detail=f"“{command.text}”",
        )
        for _, action in device_jobs
    ))
    for (i, _), outcome in zip(device_jobs, outcomes):
        results[i] = outcome

    return {"status": "success", "ai_understood": actions, "execution_results": results}

# =========================================================
# API - Hẹn giờ (Schedules CRUD)
# =========================================================
import re as _re

class ScheduleCreate(BaseModel):
    name: str = ""
    brand: str
    device_id: str
    action_type: str                 # on | off | mode
    action_value: str | None = None  # bắt buộc khi action_type == mode
    time: str                        # "HH:MM" giờ Asia/Ho_Chi_Minh
    days: str = ""                   # CSV 0-6 (0=Thứ2); rỗng = mỗi ngày
    enabled: bool = True
    end_time: str | None = None          # lịch KHOẢNG: giờ kết thúc; end < time = qua đêm
    end_action_type: str | None = None   # bắt buộc khi có end_time
    end_action_value: str | None = None
    one_shot: bool = False               # chạy 1 lần rồi tự tắt

class ScheduleUpdate(BaseModel):
    name: str | None = None
    brand: str | None = None
    device_id: str | None = None
    action_type: str | None = None
    action_value: str | None = None
    time: str | None = None
    days: str | None = None
    enabled: bool | None = None
    end_time: str | None = None          # gửi null tường minh để xóa khoảng
    end_action_type: str | None = None
    end_action_value: str | None = None
    one_shot: bool | None = None

_TIME_FMT_RE = r"([01]?\d|2[0-3]):[0-5]\d"

def _hhmm_to_minutes(t: str) -> int:
    hh, mm = t.split(":")
    return int(hh) * 60 + int(mm)

def _validate_schedule_fields(action_type: str | None, action_value: str | None,
                              time_str: str | None, days: str | None,
                              end_time: str | None = None,
                              end_action_type: str | None = None,
                              end_action_value: str | None = None) -> str | None:
    """Trả về thông báo lỗi (tiếng Việt) hoặc None nếu hợp lệ."""
    if action_type is not None:
        if action_type not in ("on", "off", "mode"):
            return "action_type phải là on | off | mode"
        if action_type == "mode" and not action_value:
            return "action_value bắt buộc khi action_type = mode"
    if time_str is not None and not _re.fullmatch(_TIME_FMT_RE, time_str):
        return "time phải có dạng HH:MM (00:00–23:59)"
    if days:
        parts = [p.strip() for p in days.split(",") if p.strip()]
        if any(not p.isdigit() or int(p) > 6 for p in parts):
            return "days phải là CSV các số 0-6 (0=Thứ2 … 6=CN)"
    # --- Lịch KHOẢNG: bộ end validate cùng luật với start ---
    if end_time is not None:
        if not end_action_type:
            return "Lịch khoảng cần đủ giờ kết thúc và hành động kết thúc"
        if end_action_type not in ("on", "off", "mode"):
            return "end_action_type phải là on | off | mode"
        if end_action_type == "mode" and not end_action_value:
            return "end_action_value bắt buộc khi end_action_type = mode"
        if not _re.fullmatch(_TIME_FMT_RE, end_time):
            return "end_time phải có dạng HH:MM (00:00–23:59)"
        # end < start hợp lệ (khoảng QUA ĐÊM, end thuộc hôm sau); chỉ chặn trùng giờ.
        if time_str and _hhmm_to_minutes(end_time) == _hhmm_to_minutes(time_str):
            return "Giờ kết thúc phải khác giờ bắt đầu"
    elif end_action_type is not None:
        return "Lịch khoảng cần đủ giờ kết thúc và hành động kết thúc"
    return None

async def _create_schedule_row(db: AsyncSession, *, name: str, brand: str, device_id: str,
                         action_type: str, action_value: str | None, time: str,
                         days: str = "", enabled: bool = True,
                         end_time: str | None = None, end_action_type: str | None = None,
                         end_action_value: str | None = None,
                         one_shot: bool = False,
                         created_by: str | None = None) -> ScheduleModel:
    """Validate + tạo 1 lịch. Dùng chung cho POST /api/schedules và trợ lý AI.
    Lỗi validate -> raise ValueError(thông báo tiếng Việt)."""
    err = _validate_schedule_fields(action_type, action_value, time, days,
                                    end_time, end_action_type, end_action_value)
    if err:
        raise ValueError(err)
    sch = ScheduleModel(
        name=name, brand=brand, device_id=device_id,
        action_type=action_type, action_value=action_value,
        time=time, days=days, enabled=enabled,
        end_time=end_time, end_action_type=end_action_type,
        end_action_value=end_action_value, one_shot=one_shot,
        created_by=created_by,
    )
    db.add(sch)
    await db.commit()
    await db.refresh(sch)
    logger.info(f"⏰ Đã tạo lịch #{sch.id}: {sch.brand}/{sch.device_id} {sch.action_type} lúc {sch.time}"
                + (f" → {sch.end_action_type} lúc {sch.end_time}" if sch.end_time else ""))
    return sch

def _schedule_to_dict(s: ScheduleModel) -> dict:
    return {
        "id": s.id, "name": s.name, "brand": s.brand, "device_id": s.device_id,
        "action_type": s.action_type, "action_value": s.action_value,
        "time": s.time, "days": s.days or "", "enabled": bool(s.enabled),
        "last_fired_date": s.last_fired_date,
        "end_time": s.end_time, "end_action_type": s.end_action_type,
        "end_action_value": s.end_action_value,
        "last_end_fired_date": s.last_end_fired_date,
        "one_shot": bool(s.one_shot),
        "created_by": s.created_by,
    }

@app.get("/api/schedules")
async def list_schedules(
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    # Lọc theo THIẾT BỊ, không theo người tạo: lịch là của cả nhà, ai thấy
    # thiết bị thì thấy lịch của nó.
    schedules = (await db.execute(schedule_query(member).order_by(ScheduleModel.time))).scalars().all()
    return {"status": "success", "data": [_schedule_to_dict(s) for s in schedules]}

@app.post("/api/schedules")
async def create_schedule(
    body: ScheduleCreate,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    require_can_schedule(member)
    await require_device_access(db, member, body.device_id)
    try:
        sch = await _create_schedule_row(
            db, name=body.name, brand=body.brand, device_id=body.device_id,
            action_type=body.action_type, action_value=body.action_value,
            time=body.time, days=body.days, enabled=body.enabled,
            end_time=body.end_time, end_action_type=body.end_action_type,
            end_action_value=body.end_action_value, one_shot=body.one_shot,
            created_by=member.user_id,
        )
        return {"status": "success", "data": _schedule_to_dict(sch)}
    except ValueError as e:
        return {"status": "error", "message": str(e)}
    except Exception as e:
        await db.rollback()
        logger.error(f"Lỗi tạo lịch: {e}")
        return {"status": "error", "message": str(e)}

@app.patch("/api/schedules/{schedule_id}")
async def update_schedule(
    schedule_id: int,
    body: ScheduleUpdate,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    sch = await require_schedule_write(db, member, schedule_id)
    fields = body.model_dump(exclude_unset=True)
    # Chuyển lịch sang thiết bị khác: phải có quyền với thiết bị MỚI (không thì
    # kid trỏ lịch của mình sang khu khác), và hãng lấy từ DB chứ không từ body.
    if fields.get("device_id") and fields["device_id"] != sch.device_id:
        fields["brand"] = (await require_device_access(db, member, fields["device_id"])).brand
    else:
        fields.pop("device_id", None)
        fields.pop("brand", None)
    # App gửi lại đủ form khi sửa (kể cả đổi tên) -> chỉ coi là "đổi giờ" khi
    # giá trị THỰC SỰ khác; nếu không, đổi tên ngay sau khi lịch vừa chạy sẽ
    # xóa last_fired_date và lịch chạy LẦN NỮA trong cửa sổ 120s.
    time_changed = "time" in fields and fields["time"] != sch.time
    end_changed = "end_time" in fields and fields["end_time"] != sch.end_time
    re_enabled = fields.get("enabled") is True and not sch.enabled
    # Validate trên giá trị ĐÃ MERGE (giá trị mới nếu có, không thì giá trị hiện tại)
    # để so chéo start/end chính xác với PATCH từng phần.
    merged = {k: fields.get(k, getattr(sch, k))
              for k in ("action_type", "action_value", "time", "days",
                        "end_time", "end_action_type", "end_action_value")}
    err = _validate_schedule_fields(
        merged["action_type"], merged["action_value"], merged["time"], merged["days"],
        merged["end_time"], merged["end_action_type"], merged["end_action_value"],
    )
    if err:
        return {"status": "error", "message": err}
    try:
        for key, value in fields.items():
            setattr(sch, key, value)
        # Đổi giờ/bật lại lịch -> cho phép kích hoạt lại trong hôm nay nếu tới giờ mới.
        if time_changed or re_enabled:
            sch.last_fired_date = None
        if end_changed or re_enabled:
            sch.last_end_fired_date = None
        # Xóa khoảng (end_time: null tường minh) -> dọn sạch cả bộ end cho nhất quán.
        if "end_time" in fields and fields["end_time"] is None:
            sch.end_action_type = None
            sch.end_action_value = None
            sch.last_end_fired_date = None
        await db.commit()
        await db.refresh(sch)
        return {"status": "success", "data": _schedule_to_dict(sch)}
    except Exception as e:
        await db.rollback()
        logger.error(f"Lỗi sửa lịch #{schedule_id}: {e}")
        return {"status": "error", "message": str(e)}

@app.delete("/api/schedules/{schedule_id}")
async def delete_schedule(
    schedule_id: int,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    sch = await require_schedule_write(db, member, schedule_id)
    try:
        await db.delete(sch)
        await db.commit()
        logger.info(f"⏰ Đã xóa lịch #{schedule_id}")
        return {"status": "success", "message": f"Đã xóa lịch #{schedule_id}"}
    except Exception as e:
        await db.rollback()
        logger.error(f"Lỗi xóa lịch #{schedule_id}: {e}")
        return {"status": "error", "message": str(e)}

@app.post("/api/schedules/{schedule_id}/run")
async def run_schedule_now(
    schedule_id: int,
    part: str = "start",
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    """Chạy NGAY hành động của lịch (để test), không ảnh hưởng last_fired_date.
    part=end: chạy hành động KẾT THÚC của lịch khoảng."""
    # Chạy tay = điều khiển thiết bị, nên chỉ cần quyền dùng thiết bị đó,
    # không cần quyền sửa lịch (kid bấm chạy thử lịch bố mẹ đặt là hợp lý).
    sch = (await db.execute(
        schedule_query(member).where(ScheduleModel.id == schedule_id)
    )).scalar_one_or_none()
    if not sch:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Không tìm thấy lịch.")
    if part == "end" and not sch.end_time:
        return {"status": "error", "message": "Lịch này không có hành động kết thúc."}
    action_type = sch.end_action_type if part == "end" else sch.action_type
    action_value = sch.end_action_value if part == "end" else sch.action_value
    device = await _get(db, DeviceModel, DeviceModel.id == sch.device_id)
    label = f"Chạy thử lịch “{sch.name or sch.time}”" + (" (kết thúc)" if part == "end" else "")
    await _release(db)  # không giữ kết nối DB trong lúc chờ cloud
    try:
        ok = await execute_schedule_action(
            sch.brand, sch.device_id, action_type, action_value,
            invalidate_cache=_cache_invalidate,
        )
        await _record_command(device, device_id=sch.device_id, action_type=action_type,
                              action_value=action_value, source="schedule", success=ok,
                              member=member, detail=label)
        if not ok:
            return {"status": "error", "message": "Thiết bị không nhận lệnh."}
        return {"status": "success", "message": f"Đã chạy lịch #{schedule_id}"}
    except Exception as e:
        logger.error(f"Lỗi chạy lịch #{schedule_id}: {e}")
        await _record_command(device, device_id=sch.device_id, action_type=action_type,
                              action_value=action_value, source="schedule", success=False,
                              member=member, detail=f"{label}: {e}")
        return {"status": "error", "message": str(e)}

# =========================================================
# API - Kịch bản (1 nút chạy nhiều hành động)
# =========================================================
_MAX_SCENE_ACTIONS = 20


class SceneAction(BaseModel):
    device_id: str
    action_type: str                  # on | off | mode
    action_value: str | None = None


class SceneBody(BaseModel):
    name: str
    icon: str | None = None
    sort_order: int = 0
    actions: list[SceneAction] = []
    # {"operator": "AND"|"OR", "items": [...]} — kiểm kỹ ở scene_condition_engine.
    conditions: Any = None
    # Nhánh NGƯỢC LẠI (chạy khi điều kiện KHÔNG ĐẠT). Rỗng = không có.
    else_actions: list[SceneAction] | None = None
    # Kịch bản TỰ ĐỘNG: hệ thống tự kiểm mỗi `auto_interval_min` phút.
    auto_enabled: bool = False
    auto_interval_min: int | None = None


class SceneUpdate(BaseModel):
    name: str | None = None
    icon: str | None = None
    sort_order: int | None = None
    actions: list[SceneAction] | None = None
    conditions: Any = None  # không gửi = giữ nguyên; null / items rỗng = bỏ hết điều kiện
    # Không gửi = giữ nguyên (app cũ không biết các trường này). null / [] = bỏ nhánh.
    else_actions: list[SceneAction] | None = None
    auto_enabled: bool | None = None
    auto_interval_min: int | None = None


def _load_actions(text: str | None) -> list:
    """Cột actions/else_actions -> list (hỏng -> [] — chỉ để HIỂN THỊ; luồng chạy tự kiểm)."""
    try:
        data = json.loads(text or "[]")
    except (TypeError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _scene_to_dict(s: SceneModel) -> dict:
    conditions, broken = scene_conditions.load_stored(s.conditions)
    return {
        "id": s.id, "name": s.name, "icon": s.icon, "sort_order": s.sort_order,
        "actions": json.loads(s.actions or "[]"), "created_by": s.created_by,
        # Luôn là object (kể cả kịch bản cũ) — client khỏi phân biệt null.
        "conditions": conditions or {**scene_conditions.empty_conditions(), **({"invalid": True} if broken else {})},
        # Trường THÊM (app cũ bỏ qua).
        "else_actions": _load_actions(s.else_actions),
        "auto_enabled": bool(s.auto_enabled),
        "auto_interval_min": s.auto_interval_min,
        "auto_state": s.auto_state,
        "auto_last_run_ms": s.auto_last_run_ms,
        "auto_last_detail": s.auto_last_detail,
    }


def _condition_device_ids(raw) -> list[str]:
    """id thiết bị mà normalize_conditions SẼ hỏi tới (đọc phòng thủ — raw chưa kiểm)."""
    items = raw if isinstance(raw, list) else (raw.get("items") if isinstance(raw, dict) else None)
    if not isinstance(items, list) or len(items) > scene_conditions.MAX_CONDITIONS:
        return []  # engine từ chối trước khi hỏi thiết bị nào — khỏi tra
    return [str(i.get("device_id") or "").strip() for i in items
            if isinstance(i, dict) and i.get("type") in scene_conditions.DEVICE_TYPES
            and str(i.get("device_id") or "").strip()]


async def _normalize_scene_conditions(db: AsyncSession, member: MemberModel, raw) -> str | None:
    """Kiểm điều kiện (thiết bị tồn tại + NGƯỜI LƯU dùng được + trạng thái hợp lệ với loại) -> JSON hoặc NULL."""
    # normalize_conditions (thuần, không DB) gọi get_device ĐỒNG BỘ. Tra quyền
    # trước bằng AsyncSession, lưu cả kết quả lẫn lỗi 404/403; lookup ném đúng
    # lỗi đó ĐÚNG lúc engine hỏi tới — thứ tự báo lỗi y như trước (điều kiện
    # giờ sai đứng trước vẫn báo 400 trước 404 của thiết bị đứng sau).
    resolved: dict = {}
    for did in dict.fromkeys(_condition_device_ids(raw)):
        try:
            resolved[did] = await require_device_access(db, member, did)
        except HTTPException as e:
            resolved[did] = e

    def lookup(did: str):
        found = resolved.get(did)
        if isinstance(found, HTTPException):
            raise found
        if found is None:  # không thể xảy ra nếu _condition_device_ids khớp engine
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Không tìm thấy thiết bị.")
        return found

    try:
        norm = scene_conditions.normalize_conditions(raw, lookup)
    except ValueError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Điều kiện: {e}")
    return json.dumps(norm, ensure_ascii=False) if norm else None


async def _normalize_scene_actions(db: AsyncSession, member: MemberModel, actions: list[SceneAction],
                                   *, branch: str | None = None) -> str | None:
    """
    Kiểm từng hành động (thiết bị tồn tại + mình dùng được + hợp lệ với loại) -> JSON đã chuẩn hóa.
    `branch="else"`: nhánh NGƯỢC LẠI — được phép rỗng (trả None = không có nhánh).
    """
    prefix = "Ngược lại: " if branch == "else" else ""
    if not actions:
        if branch == "else":
            return None
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Kịch bản cần ít nhất 1 hành động.")
    if len(actions) > _MAX_SCENE_ACTIONS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{prefix}Tối đa {_MAX_SCENE_ACTIONS} hành động.")
    out = []
    for a in actions:
        device = await require_device_access(db, member, a.device_id)
        try:
            action_type, action_value = normalize_action(device, a.action_type, a.action_value)
        except ValueError as e:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{prefix}{device.name}: {e}")
        out.append({"device_id": device.id, "action_type": action_type, "action_value": action_value})
    return json.dumps(out, ensure_ascii=False)


_AUTO_RUNTIME_FIELDS = ("conditions", "actions", "else_actions", "auto_enabled", "auto_interval_min")


async def _apply_scene_rules(db: AsyncSession, scene: SceneModel, *, explicit_auto: bool,
                             explicit_else: bool, before: tuple | None = None) -> None:
    """
    Luật GỘP của kịch bản sau khi đã gán các trường (POST/PATCH):
      - nhánh NGƯỢC LẠI cần có điều kiện;
      - TỰ ĐỘNG cần ≥1 điều kiện về thiết bị/PM2.5, chu kỳ hợp lệ, và KHÔNG có
        hành động hệ thống không được tự chạy (mở cửa, cho ăn) ở cả hai nhánh.
    Vi phạm do CHÍNH request này bật/gửi (`explicit_*`) -> 400. Vi phạm phát
    sinh từ request của app cũ (không biết các trường mới, vd xóa hết điều kiện
    của một kịch bản tự động) -> TẮT tự động thay vì chặn app cũ, ghi log.
    Đổi nội dung liên quan -> reset trạng thái chạy nền (kiểm lại ngay, như mới).
    """
    conditions, broken = scene_conditions.load_stored(scene.conditions)
    if scene.else_actions and not conditions and not broken and explicit_else:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "Nhánh “Ngược lại” chỉ dùng được khi kịch bản có điều kiện.")
    if scene.auto_enabled:
        if scene.auto_interval_min is None:
            scene.auto_interval_min = scene_automation.DEFAULT_INTERVAL
        problems = []
        if not scene_conditions.has_device_condition(conditions):
            problems.append("Kịch bản tự động cần ít nhất 1 điều kiện về thiết bị hoặc PM2.5 "
                            "(chỉ có khung giờ thì dùng Hẹn giờ).")
        for a in _load_actions(scene.actions) + _load_actions(scene.else_actions):
            device = await _get(db, DeviceModel, DeviceModel.id == a.get("device_id"))
            reason = device is not None and scene_automation.auto_unsafe_reason(
                device, a.get("action_type"), a.get("action_value"))
            if reason:
                problems.append(reason)
        if problems:
            if explicit_auto:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, problems[0])
            logger.warning(f"🤖 Tắt tự động kịch bản #{scene.id}: {problems[0]}")
            scene.auto_enabled = False
    after = tuple(getattr(scene, f) for f in _AUTO_RUNTIME_FIELDS)
    if before is None or after != before:
        scene.auto_state = None
        scene.auto_next_check_ms = None
        scene.auto_last_detail = None


def _clean_auto_interval(value) -> int | None:
    if value is None:
        return None
    if value not in scene_automation.AUTO_INTERVALS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            f"Chu kỳ kiểm tra phải là {', '.join(map(str, scene_automation.AUTO_INTERVALS))} phút.")
    return value


def _clean_scene_name(name: str | None) -> str:
    name = (name or "").strip()
    if not 1 <= len(name) <= 40:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Tên kịch bản phải từ 1 đến 40 ký tự.")
    return name


@app.get("/api/scenes")
async def list_scenes(
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    # Kịch bản là của cả nhà: ai cũng thấy; chạy thì chỉ phần mình dùng được.
    scenes = (await db.execute(
        select(SceneModel).order_by(SceneModel.sort_order, SceneModel.id)
    )).scalars().all()
    return {"status": "success", "data": [_scene_to_dict(s) for s in scenes]}


@app.post("/api/scenes")
async def create_scene(
    body: SceneBody,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    require_scene_write(member)
    name = _clean_scene_name(body.name)
    actions = await _normalize_scene_actions(db, member, body.actions)
    conditions = await _normalize_scene_conditions(db, member, body.conditions)
    else_actions = await _normalize_scene_actions(db, member, body.else_actions or [], branch="else")
    scene = SceneModel(
        name=name, icon=body.icon, sort_order=body.sort_order,
        actions=actions, created_by=member.user_id, conditions=conditions,
        else_actions=else_actions, auto_enabled=bool(body.auto_enabled),
        auto_interval_min=_clean_auto_interval(body.auto_interval_min),
    )
    await _apply_scene_rules(db, scene, explicit_auto=True, explicit_else=True)
    db.add(scene)
    await db.commit()
    await db.refresh(scene)
    logger.info(f"🎬 Đã tạo kịch bản #{scene.id}: {scene.name}")
    return {"status": "success", "data": _scene_to_dict(scene)}


async def _get_scene(db: AsyncSession, scene_id: int) -> SceneModel:
    scene = await _get(db, SceneModel, SceneModel.id == scene_id)
    if scene is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Không tìm thấy kịch bản.")
    return scene


@app.patch("/api/scenes/{scene_id}")
async def update_scene(
    scene_id: int,
    body: SceneUpdate,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    require_scene_write(member)
    scene = await _get_scene(db, scene_id)
    fields = body.model_dump(exclude_unset=True)
    before = tuple(getattr(scene, f) for f in _AUTO_RUNTIME_FIELDS)
    if "name" in fields:
        scene.name = _clean_scene_name(fields["name"])
    if "icon" in fields:
        scene.icon = fields["icon"]
    if fields.get("sort_order") is not None:
        scene.sort_order = fields["sort_order"]
    if body.actions is not None:
        scene.actions = await _normalize_scene_actions(db, member, body.actions)
    if "conditions" in fields:
        scene.conditions = await _normalize_scene_conditions(db, member, body.conditions)
    if "else_actions" in fields:
        scene.else_actions = await _normalize_scene_actions(db, member, body.else_actions or [], branch="else")
    if fields.get("auto_enabled") is not None:
        scene.auto_enabled = bool(fields["auto_enabled"])
    if "auto_interval_min" in fields:
        scene.auto_interval_min = _clean_auto_interval(fields["auto_interval_min"])
    await _apply_scene_rules(
        db, scene, before=before,
        explicit_auto=bool(fields.get("auto_enabled")) or fields.get("auto_interval_min") is not None,
        explicit_else=bool(fields.get("else_actions")),
    )
    await db.commit()
    await db.refresh(scene)
    return {"status": "success", "data": _scene_to_dict(scene)}


@app.delete("/api/scenes/{scene_id}")
async def delete_scene(
    scene_id: int,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    require_scene_write(member)
    await db.delete(await _get_scene(db, scene_id))
    await db.commit()
    return {"status": "success", "message": f"Đã xóa kịch bản #{scene_id}"}


async def _run_scene(db: AsyncSession, member: MemberModel, scene: SceneModel) -> dict:
    """
    Chạy kịch bản TUẦN TỰ (không song song: 2 lệnh cùng connector Tuya chen nhau
    thì interlock stop->open của cửa có thể lẫn với lệnh khác). Hành động trên
    thiết bị ngoài khu của người chạy bị BỎ QUA và báo lại, không chạy thay.

    ĐIỀU KIỆN được đánh giá TRƯỚC lệnh đầu tiên: `passed` chạy `actions` (nhánh
    "then"); `failed` chạy `else_actions` nếu có (nhánh "else"), không có thì như
    `unknown`: trả `executed: False` mà không chạm connector nào. `unknown` KHÔNG
    BAO GIỜ chạy nhánh nào (vd máy lọc offline).
    """
    devices_by_id = {d.id: d for d in await visible_devices(db, member)}
    known_ids = None
    conditions, broken = scene_conditions.load_stored(scene.conditions)
    if conditions and not broken:
        known_ids = set((await db.execute(select(DeviceModel.id))).scalars().all())
    # Từ đây chỉ còn chờ cloud (đọc trạng thái + gửi lệnh) — trả kết nối DB.
    await _release(db)

    check = None
    branch = "then"
    else_actions = _load_actions(scene.else_actions)
    if broken or conditions:
        if broken:
            check = scene_conditions.broken_result()
        else:
            check = await scene_conditions.evaluate_conditions(
                conditions, visible_devices=devices_by_id, known_ids=known_ids,
                read_state=_read_state_fresh,
            )
        if check["result"] == scene_conditions.FAILED and else_actions:
            branch = "else"
        elif check["result"] != scene_conditions.PASSED:
            logger.info(f"🎬 Kịch bản #{scene.id} “{scene.name}” bị bỏ qua "
                        f"({check['result']}): {check['reason']}")
            return {"scene": scene.name, "executed": False, "results": [], "skipped": 0,
                    "conditions": check}

    results, skipped = [], 0
    for a in (json.loads(scene.actions or "[]") if branch == "then" else else_actions):
        device = devices_by_id.get(a.get("device_id"))
        if device is None:
            skipped += 1
            continue
        results.append(await _execute_device_action(
            device, a.get("action_type"), a.get("action_value"),
            member=member, source="scene", detail=f"Kịch bản “{scene.name}”",
        ))
    return {"scene": scene.name, "executed": True, "results": results, "skipped": skipped,
            "conditions": check, "branch": branch}


def _scene_skip_message(data: dict) -> str:
    return scene_conditions.SKIP_MESSAGES.get(data["conditions"]["result"],
                                              scene_conditions.SKIP_MESSAGES[scene_conditions.UNKNOWN])


@app.post("/api/scenes/{scene_id}/run")
async def run_scene(
    scene_id: int,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    data = await _run_scene(db, member, await _get_scene(db, scene_id))
    if not data["executed"]:
        # HTTP 200 + status "skipped": không phải lỗi máy chủ. App cũ (chỉ biết
        # "success") sẽ hiện `message` như một lỗi — vẫn đúng ý: không có gì chạy.
        return {"status": "skipped", "message": _scene_skip_message(data), "data": data}
    logger.info(f"🎬 {member.user_id} chạy kịch bản #{scene_id}: "
                f"{sum(r['success'] for r in data['results'])}/{len(data['results'])} ok, bỏ qua {data['skipped']}")
    return {"status": "success", "data": data}


# =========================================================
# API - Lịch sử lệnh điều khiển (ai / từ đâu / lúc nào)
# =========================================================
_HISTORY_SYNC_TIMEOUT = 10.0  # đọc nhật ký Tuya chậm thì trả dữ liệu đang có, lần sau bù


def _log_to_dict(r: CommandLogModel) -> dict:
    return {
        "id": r.id, "at_ms": r.at_ms, "device_id": r.device_id, "device_name": r.device_name,
        "action_label": r.action_label, "source": r.source, "user_name": r.user_name,
        "success": r.success, "detail": r.detail,
    }


@app.get("/api/history")
async def list_history(
    limit: int = 50,
    before_ms: int | None = None,
    device_id: str | None = None,
    sync: bool = True,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    """
    Lịch sử mới nhất trước, phân trang bằng `before_ms`. Chỉ thiết bị người gọi
    THẤY được (cùng luật device_query với /api/devices) — lịch sử là của cả nhà,
    không lọc theo người bấm. `sync=1` (mặc định) kéo nhật ký Tuya mới (nút vật
    lý, app Smart Life) trước khi trả; mỗi thiết bị tối đa 1 lần/60s.
    """
    devices = await visible_devices(db, member)
    if device_id is not None:
        devices = [await require_device_access(db, member, device_id)]
    if sync:
        await _release(db)  # chờ cloud tới 10s — không giữ kết nối của request
        try:
            # Session RIÊNG: timeout hủy giữa chừng không làm hỏng session của request.
            await asyncio.wait_for(
                _with_session(lambda s: device_history.sync_external_events(s, devices)),
                _HISTORY_SYNC_TIMEOUT,
            )
        except asyncio.TimeoutError:
            logger.warning("Đồng bộ nhật ký thiết bị quá lâu — trả lịch sử đang có.")
        except Exception as e:
            logger.warning(f"Đồng bộ nhật ký thiết bị lỗi: {e}")

    limit = max(1, min(limit, 200))
    stmt = select(CommandLogModel).where(CommandLogModel.device_id.in_([d.id for d in devices]))
    if before_ms is not None:
        stmt = stmt.where(CommandLogModel.at_ms < before_ms)
    rows = (await db.execute(
        stmt.order_by(CommandLogModel.at_ms.desc(), CommandLogModel.id.desc()).limit(limit)
    )).scalars().all()
    return {"status": "success", "data": [_log_to_dict(r) for r in rows], "has_more": len(rows) == limit}


# =========================================================
# API - Tôi là ai (app gọi ngay sau đăng nhập để biết vào màn hình nào)
# =========================================================
@app.get("/api/me")
async def whoami(
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_member),
):
    """
    Dùng get_member (KHÔNG chặn pending) — app phải đọc được trạng thái của
    chính mình để biết hiện màn hình chờ duyệt hay màn hình chính.
    """
    zones = [_zone_to_dict(z) for z in await accessible_zones(db, member)]
    zone_ids = await zone_ids_of(db, member.user_id)
    return {
        "status": "success",
        "data": {
            **member_to_dict(member, zone_ids),
            "zones": zones,
            "sort_order": await _safe_device_order(db, member),
        },
    }


async def _safe_device_order(db: AsyncSession, member: MemberModel) -> list[str]:
    """Thứ tự thiết bị cho /api/me — lỗi ở đây KHÔNG được làm hỏng /api/me
    (AuthGate dựa vào nó để quyết định cho vào app hay không)."""
    try:
        return await device_order_of(db, member)
    except Exception as e:
        logger.warning(f"Không đọc được sort_order của {member.user_id}: {e}")
        await db.rollback()
        return []


@app.patch("/api/me")
async def update_me(
    body: MeUpdate,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_member),
):
    """
    Sửa hồ sơ của chính mình. Dùng get_member (cho cả pending) để người mới đặt
    được tên thật — chủ nhà nhận ra ai đang chờ duyệt. Người bị chặn thì không.
    Không có trường vai/trạng thái: quyền chỉ đổi qua PATCH /api/members (chủ nhà).
    """
    if member.status == "blocked":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Tài khoản đã bị chặn.")
    fields = body.model_dump(exclude_unset=True)
    if "display_name" in fields:
        name = (fields["display_name"] or "").strip()
        if not 1 <= len(name) <= 40:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Tên hiển thị phải từ 1 đến 40 ký tự.")
        member.display_name = name
    if "avatar_color" in fields:
        color = fields["avatar_color"]
        if color is not None and not _re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Màu phải có dạng #RRGGBB.")
        member.avatar_color = color
    if "sort_order" in fields:
        ids = fields["sort_order"]
        if ids is None:
            member.sort_order = None
        else:
            if len(ids) > DEVICE_ORDER_MAX_ITEMS or any(len(i) > DEVICE_ORDER_MAX_ID_LEN for i in ids):
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Danh sách thứ tự thiết bị không hợp lệ.")
            # Gán list MỚI (không sửa tại chỗ) để SQLAlchemy nhận ra thay đổi cột JSON.
            member.sort_order = await sanitize_device_order(db, member, ids)
    await db.commit()
    await db.refresh(member)
    zone_ids = await zone_ids_of(db, member.user_id)
    return {
        "status": "success",
        "data": {
            **member_to_dict(member, zone_ids),
            "sort_order": await _safe_device_order(db, member),
        },
    }


@app.post("/api/auth/app-token")
async def create_app_token(
    member: MemberModel = Depends(get_current_member),
):
    """
    Cấp token dài hạn cho app lưu vào SharedPreferences.

    Dùng cho isolate nền của Android (Home Widget, shortcut đã pin) — nơi
    Supabase chưa được khởi tạo nên không lấy được access token. Xem
    `core/auth.py::issue_app_token` để biết vì sao không dùng cách khác.
    """
    token = issue_app_token(member.user_id, member.email)
    return {"status": "success", "data": {"app_token": token}}


# =========================================================
# API - Khu vực (chỉ chủ nhà sửa; ai cũng đọc được khu của mình)
# =========================================================
@app.get("/api/zones")
async def list_zones(
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    zones = await accessible_zones(db, member)
    return {"status": "success", "data": [_zone_to_dict(z) for z in zones]}


@app.post("/api/zones")
async def create_zone(
    body: ZoneCreate,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(require_owner),
):
    name = body.name.strip()
    if not name:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Tên khu vực không được để trống.")
    zone = ZoneModel(name=name, sort_order=body.sort_order, is_shared=body.is_shared)
    db.add(zone)
    await db.commit()
    await db.refresh(zone)
    logger.info(f"Đã tạo khu vực #{zone.id}: {zone.name}")
    return {"status": "success", "data": _zone_to_dict(zone)}


@app.patch("/api/zones/{zone_id}")
async def update_zone(
    zone_id: int,
    body: ZoneUpdate,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(require_owner),
):
    zone = await _get(db, ZoneModel, ZoneModel.id == zone_id)
    if zone is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Không tìm thấy khu vực.")
    fields = body.model_dump(exclude_unset=True)
    if "name" in fields:
        if not (fields["name"] or "").strip():
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Tên khu vực không được để trống.")
        fields["name"] = fields["name"].strip()
    for key, value in fields.items():
        setattr(zone, key, value)
    await db.commit()
    await db.refresh(zone)
    return {"status": "success", "data": _zone_to_dict(zone)}


@app.delete("/api/zones/{zone_id}")
async def delete_zone(
    zone_id: int,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(require_owner),
):
    zone = await _get(db, ZoneModel, ZoneModel.id == zone_id)
    if zone is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Không tìm thấy khu vực.")

    # Thiết bị KHÔNG bị xóa theo — chúng về "hộp thư đến" (zone_id NULL) để chủ
    # nhà gán lại. Xóa thiết bị theo khu là mất luôn cả lịch hẹn của chúng.
    moved = await _count(db, DeviceModel, DeviceModel.zone_id == zone_id)
    await db.execute(update(DeviceModel).where(DeviceModel.zone_id == zone_id).values(zone_id=None))
    await db.execute(delete(MemberZoneAccessModel).where(MemberZoneAccessModel.zone_id == zone_id))
    await db.delete(zone)
    await db.commit()
    logger.info(f"Đã xóa khu vực #{zone_id}; {moved} thiết bị về hộp thư đến")
    message = "Đã xóa khu vực"
    if moved:
        message += f"; {moved} thiết bị chuyển về mục chưa phân khu"
    return {"status": "success", "message": message}


# =========================================================
# API - Sơ đồ mặt bằng 2D (ai cũng xem; chỉ chủ nhà sửa)
# =========================================================
async def _floor_plan_response(row: FloorPlanModel | None, layout: dict, db: AsyncSession,
                               member: MemberModel) -> dict:
    return {
        "status": "success",
        "data": {
            **floor_plan.visible_layout(layout, await visible_device_ids(db, member)),
            # false = chưa ai cấu hình: app hiện bố cục mặc định + nhắc chủ nhà.
            "configured": row is not None,
            "updated_at_ms": row.updated_at_ms if row is not None else None,
        },
    }


@app.get("/api/floor-plan")
async def get_floor_plan(
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(get_current_member),
):
    """Phòng/cửa của cả nhà + vị trí CHỈ những thiết bị người gọi thấy được."""
    row = await _get(db, FloorPlanModel, FloorPlanModel.id == FLOOR_PLAN_ID)
    layout = floor_plan.parse_stored(row.layout) if row is not None else None
    if row is not None and layout is None:
        logger.warning("floor_plans.layout hỏng — trả bố cục mặc định")
    return await _floor_plan_response(row, layout or floor_plan.default_layout(), db, member)


@app.put("/api/floor-plan")
async def save_floor_plan(
    body: dict = Body(...),
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(require_owner),
):
    """Ghi đè CẢ sơ đồ (1 lần Lưu ở chế độ Sửa sơ đồ). Chỉ chủ nhà."""
    try:
        layout = floor_plan.sanitize_layout(body, await visible_device_ids(db, member))
    except ValueError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    row = await _get(db, FloorPlanModel, FloorPlanModel.id == FLOOR_PLAN_ID)
    if row is None:
        row = FloorPlanModel(id=FLOOR_PLAN_ID)
        db.add(row)
    row.layout = json.dumps(layout, ensure_ascii=False)
    row.updated_by = member.user_id
    row.updated_at_ms = int(time.time() * 1000)
    await db.commit()
    await db.refresh(row)
    logger.info(
        f"🗺️ {member.user_id} lưu sơ đồ: {len(layout['rooms'])} phòng, "
        f"{len(layout['doors'])} cửa, {len(layout['devices'])} thiết bị"
    )
    return await _floor_plan_response(row, layout, db, member)


# =========================================================
# API - Thành viên (chỉ chủ nhà)
# =========================================================
@app.get("/api/members")
async def list_members(
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(require_owner),
):
    rows = (await db.execute(
        select(MemberModel).order_by(MemberModel.status, MemberModel.email)
    )).scalars().all()
    # 1 truy vấn cho mọi grant thay vì 1 truy vấn / thành viên.
    grants: dict[str, list[int]] = {}
    for uid, zid in (await db.execute(
        select(MemberZoneAccessModel.user_id, MemberZoneAccessModel.zone_id)
    )).all():
        grants.setdefault(uid, []).append(zid)
    return {
        "status": "success",
        "data": [member_to_dict(m, sorted(grants.get(m.user_id, []))) for m in rows],
    }


@app.patch("/api/members/{user_id}")
async def update_member(
    user_id: str,
    body: MemberUpdate,
    db: AsyncSession = Depends(get_db),
    member: MemberModel = Depends(require_owner),
):
    """Duyệt / đổi vai / cấp khu. `zone_ids` thay CẢ BỘ grant, không phải add-remove."""
    target = await _get(db, MemberModel, MemberModel.user_id == user_id)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Không tìm thấy thành viên.")

    fields = body.model_dump(exclude_unset=True)

    if "role" in fields and fields["role"] not in ROLES:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"Vai không hợp lệ. Hợp lệ: {list(ROLES)}"
        )
    if "status" in fields and fields["status"] not in STATUSES:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"Trạng thái không hợp lệ. Hợp lệ: {list(STATUSES)}"
        )

    # Tự hạ vai / tự chặn mình = tự khóa mình khỏi nhà mình. Chặn ở API chứ không
    # chỉ ở UI: app bản cũ hoặc request gõ tay vẫn đi thẳng vào đây được.
    if target.user_id == member.user_id:
        if fields.get("role", target.role) != "owner":
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "Không thể tự hạ vai của chính mình."
            )
        if fields.get("status", target.status) != "active":
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Không thể tự chặn chính mình.")

    # Backstop cho "nhà mất chủ". Hiện tại KHÔNG chạm tới được: người thao tác
    # bắt buộc là owner/active (require_owner), nên hạ vai một owner khác thì
    # luôn còn ít nhất 2 owner, còn tự hạ vai đã bị chốt phía trên bắt. Giữ lại
    # vì nó rẻ và sẽ thành đường chạy thật nếu sau này nới chốt tự-hạ-vai.
    losing_owner = target.role == "owner" and (
        fields.get("role", "owner") != "owner" or fields.get("status", "active") != "active"
    )
    if losing_owner:
        remaining = await _count(
            db, MemberModel,
            MemberModel.role == "owner",
            MemberModel.status == "active",
            MemberModel.user_id != target.user_id,
        )
        if remaining == 0:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Đây là chủ nhà duy nhất — hãy chỉ định chủ nhà khác trước.",
            )

    zone_ids = fields.pop("zone_ids", None)
    for key, value in fields.items():
        setattr(target, key, value)

    if zone_ids is not None:
        valid = set((await db.execute(select(ZoneModel.id).where(ZoneModel.id.in_(zone_ids)))).scalars().all())
        unknown = set(zone_ids) - valid
        if unknown:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, f"Khu vực không tồn tại: {sorted(unknown)}"
            )
        await db.execute(delete(MemberZoneAccessModel).where(MemberZoneAccessModel.user_id == user_id))
        for zid in valid:
            db.add(MemberZoneAccessModel(user_id=user_id, zone_id=zid))

    await db.commit()
    await db.refresh(target)
    # Bị chặn / về chờ duyệt -> ngắt /ws của họ NGAY (không đợi vòng kiểm 2 phút).
    # Đổi khu không cần gì thêm: quyền được tính lại mỗi lần phát sự kiện.
    realtime.manager.revalidate_soon(user_id)
    logger.info(
        f"Đã cập nhật thành viên {target.email}: vai={target.role} trạng thái={target.status}"
    )
    return {"status": "success", "data": member_to_dict(target, await zone_ids_of(db, user_id))}


# =========================================================
# WebSocket — trạng thái thiết bị thời gian thực (services/realtime.py)
# =========================================================
# Câu trả lời của /ws bản cũ (chỉ echo). App ≤ 1.1.0 kết nối không token để
# hiện huy hiệu "Live" ở tab Trợ lý — giữ nguyên cho nó, KHÔNG kèm dữ liệu
# thiết bị nào.
_WS_LEGACY_ECHO = "📡 Server đã nhận lệnh, đang xử lý qua AI..."


async def _ws_audience(device_id: str | None, user_ids: set) -> tuple[set, set]:
    # Quyền do household.py quyết.
    return await _with_session(lambda db: realtime_audience(db, user_ids, device_id))


async def _ws_refresh(device_id: str, brand: str, name: str | None, max_age: float) -> None:
    """Đọc lại cho /ws (sau lệnh, watcher). Ai đó vừa đọc (< max_age) thì thôi —
    lần đọc đó đã phát rồi."""
    if _cache_entry(brand, device_id, max_age) is not None:
        return
    await _read_and_publish(SimpleNamespace(id=device_id, brand=brand, name=name))


async def _ws_watch_targets() -> list:
    async def load(db: AsyncSession) -> list:
        return [(d.id, d.brand, d.name) for d in (await db.execute(select(DeviceModel))).scalars().all()
                if device_kind(d) in realtime.WATCHED_KINDS]
    return await _with_session(load)


realtime.manager.configure(audience=_ws_audience, refresh=_ws_refresh, targets=_ws_watch_targets)


def _ws_parse(text: str) -> dict | None:
    try:
        msg = json.loads(text)
    except (TypeError, ValueError):
        return None
    return msg if isinstance(msg, dict) else None


async def _ws_authenticate(token: str | None) -> str:
    """
    user_id của thành viên ACTIVE sở hữu `token` — CÙNG đường với mọi endpoint
    HTTP (get_current_user → provision_member → get_current_member), nên token
    Supabase lẫn app-token đều dùng được và luật pending/blocked giống hệt.
    Ném HTTPException 401/403. Không bao giờ tin user_id do client tự gửi.
    """
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token) if token else None
    # Verify JWT đồng bộ (có thể tải JWKS qua mạng) → chạy ở thread, như FastAPI
    # làm với dependency `get_current_user` của mọi request HTTP.
    user = await asyncio.to_thread(get_current_user, creds)

    async def member_id(db: AsyncSession) -> str:
        return get_current_member(await provision_member(db, user)).user_id
    return await _with_session(member_id)


async def _ws_legacy(websocket: WebSocket) -> None:
    """App cũ: trả lời y như /ws trước đây cho tới khi nó tự ngắt."""
    await websocket.send_text(_WS_LEGACY_ECHO)
    while True:
        await websocket.receive_text()
        await websocket.send_text(_WS_LEGACY_ECHO)


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """
    Giao thức: app gửi frame đầu `{"event":"connection.auth","token":"<JWT>"}`
    (hoặc header `Authorization: Bearer`). Token KHÔNG đi trong URL — Render ghi
    log cả query string. Hợp lệ → `connection.ready`, sau đó chỉ nhận sự kiện
    của thiết bị mình được thấy. Server ping 25s, app trả `connection.pong`.
    Đóng 4401 = token sai, 4403 = chờ duyệt/bị chặn, 4429 = quá nhiều kết nối,
    1013 = DB chưa sẵn sàng.
    """
    mgr = realtime.manager
    if mgr.legacy_count >= realtime.MAX_LEGACY:
        await websocket.close(code=realtime.CLOSE_TOO_MANY)
        return
    await websocket.accept()
    if not db_ready:
        await websocket.close(code=realtime.CLOSE_UNAVAILABLE)
        return

    # --- Giai đoạn CHƯA xác thực (gồm app cũ chỉ echo) — có giới hạn số lượng.
    mgr.legacy_count += 1
    try:
        auth = websocket.headers.get("authorization") or ""
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else None
        if not token:
            first = await websocket.receive_text()
            msg = _ws_parse(first)
            if msg is None or msg.get("event") != realtime.AUTH:
                await _ws_legacy(websocket)
                return
            token = msg.get("token") or None  # xác thực TẮT: app chưa đăng nhập gửi rỗng
        try:
            user_id = await _ws_authenticate(token)
        except HTTPException as e:
            code = realtime.CLOSE_UNAUTHORIZED if e.status_code == 401 else realtime.CLOSE_FORBIDDEN
            await websocket.close(code=code)
            return
    except WebSocketDisconnect:
        return
    except Exception as e:
        logger.warning(f"WS: lỗi lúc xác thực: {e}")
        try:
            await websocket.close(code=1011)
        except Exception:
            pass
        return
    finally:
        mgr.legacy_count -= 1

    if mgr.user_count(user_id) >= realtime.MAX_PER_USER:
        await websocket.close(code=realtime.CLOSE_TOO_MANY)
        return

    conn = realtime.Connection(websocket, user_id)
    if not await conn.send(realtime.make_event(realtime.READY, data={
        "user_id": user_id, "ping_interval": realtime.PING_INTERVAL,
    })):
        return
    mgr.add(conn)
    try:
        while True:
            text = await websocket.receive_text()
            conn.touch()  # mọi frame (pong, ping...) đều chứng minh kết nối còn sống
            msg = _ws_parse(text)
            if msg is not None and msg.get("event") == realtime.PING:
                await conn.send(realtime.make_event(realtime.PONG))
    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.info(f"WS #{conn.id} đóng: {type(e).__name__}: {e}")
    finally:
        mgr.remove(conn)

# =========================================================
# Root & Favicon
# =========================================================
@app.api_route("/", methods=["GET", "HEAD"])
async def root(): 
    """
    Xử lý yêu cầu từ trình duyệt (GET) và UptimeRobot (HEAD).
    Việc hỗ trợ HEAD giúp giảm băng thông và tăng tốc độ phản hồi.
    """
    return {"message": "Hệ thống Smart Home Backend đang hoạt động!"}

@app.api_route("/health", methods=["GET", "HEAD"]) 
async def health_check():
    """
    Endpoint chuyên biệt cho việc kiểm tra trạng thái hệ thống.

    LUÔN trả 200 để UptimeRobot không báo động đỏ mỗi lần DB chớp; trạng thái
    DB nằm trong body (`db: false` = app sống nhưng DB chưa khởi tạo được).
    """
    return {"status": "online", "db": db_ready}

@app.get("/favicon.ico", include_in_schema=False)
async def favicon(): 
    return Response(content="", media_type="image/x-icon")

# ==========================================
# MIDDLEWARE ĐO THỜI GIAN PHẢN HỒI
# ==========================================
@app.middleware("http")
async def add_process_time_header(request: Request, call_next):
    # Ghi lại thời gian bắt đầu nhận request
    start_time = time.time()
    
    # Tiếp tục xử lý các logic của API
    response = await call_next(request)
    
    # Tính toán tổng thời gian xử lý (giây)
    process_time = time.time() - start_time
    
    # Thêm thông tin thời gian xử lý vào Header của phản hồi
    response.headers["X-Process-Time"] = str(process_time)
    
    # In ra log để bạn theo dõi trực tiếp trên Render Logs
    print(f"Path: {request.url.path} | Time: {process_time:.4f}s")
    
    return response