# backend/app/models/scene.py
from sqlalchemy import BigInteger, Boolean, Column, Integer, String, Text, false

from app.core.database import Base


class SceneModel(Base):
    """
    Kịch bản: 1 nút chạy nhiều hành động (vd "Ra khỏi nhà" = đóng cửa + tắt máy
    lọc + tắt máy bơm).

    `actions` là JSON text `[{"device_id", "action_type", "action_value"}]` —
    đã CHUẨN HÓA qua services/device_actions.normalize_action lúc lưu, nên khi
    chạy không phải đoán. Lưu JSON thay vì bảng con vì kịch bản luôn được đọc/
    ghi nguyên khối, không bao giờ truy vấn theo từng hành động.

    Không gắn khu: kịch bản là của cả nhà. Ai cũng chạy được, nhưng chỉ những
    hành động trên thiết bị người đó dùng được (core/household.py quyết định).
    """

    __tablename__ = "scenes"

    id = Column(Integer, primary_key=True, autoincrement=True, index=True)
    name = Column(String, nullable=False)
    icon = Column(String, nullable=True)        # tên icon Material phía app; NULL = icon mặc định
    sort_order = Column(Integer, nullable=False, default=0)
    actions = Column(Text, nullable=False, default="[]")
    created_by = Column(String, nullable=True)  # chỉ để audit
    # Điều kiện chạy: JSON text {"operator": "AND"|"OR", "items": [...]} đã chuẩn
    # hóa (services/scene_condition_engine.py). NULL = không điều kiện — kịch bản
    # cũ giữ nguyên hành vi. Thêm bằng run_startup_migrations (bảng đã có).
    conditions = Column(Text, nullable=True)
    # Nhánh NGƯỢC LẠI: cùng shape `actions`, chạy khi điều kiện KHÔNG ĐẠT (failed —
    # unknown thì không nhánh nào). NULL = không có nhánh này (hành vi cũ).
    else_actions = Column(Text, nullable=True)

    # ---- Kịch bản TỰ ĐỘNG (services/scene_automation.py) ----
    # Bật thì bộ máy nền kiểm điều kiện mỗi `auto_interval_min` phút và chỉ chạy
    # khi kết quả ĐỔI (không đạt -> đạt chạy `actions`, đạt -> không đạt chạy
    # `else_actions`) ⇒ người trong nhà chỉnh tay thì giữ nguyên.
    auto_enabled = Column(Boolean, nullable=False, default=False, server_default=false())
    auto_interval_min = Column(Integer, nullable=True)
    # Mốc kiểm tra kế tiếp (epoch ms). Claim bằng compare-and-set trên cột này ⇒
    # nhiều tiến trình (Render + worker) không chạy trùng. NULL = kiểm ngay.
    auto_next_check_ms = Column(BigInteger, nullable=True)
    # Kết quả lần kiểm gần nhất đã XỬ LÝ: passed | failed | retry_then | retry_else
    # (lệnh lỗi -> kỳ sau thử lại). NULL = chưa kiểm lần nào kể từ lần sửa cuối.
    auto_state = Column(String, nullable=True)
    auto_last_run_ms = Column(BigInteger, nullable=True)   # lần GỬI LỆNH gần nhất
    auto_last_detail = Column(Text, nullable=True)          # mô tả ngắn lần kiểm/chạy gần nhất
