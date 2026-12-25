# Features — Danh sách chức năng & trạng thái

> Cập nhật qua `/sync-docs`. Mỗi feature có format chuẩn: **Status / Backend / Frontend / Key logic**.

## Format chuẩn

```


### Trạng thái thiết bị thời gian thực (WebSocket `/ws`)
- **Status:** ✅ code xong, chưa lên production (nhánh release/prod-ready)
- **Backend:** `services/realtime.py` (`ConnectionManager` = `realtime.manager`, `notify_state`, `notify_command`, `heartbeat_once`, `watch_once`, `revalidate_users`/`revalidate_soon`) · `core/household.py` `realtime_audience` · `main.py`: `_read_and_publish` (MỌI lần đọc thật: connector → cache kèm `read_at_ms` → `observe_state` VeSync → `notify_state`), `_record_command` (lịch sử TRƯỚC rồi `notify_command`; dùng ở control endpoint, `_execute_device_action` giọng nói/kịch bản, chạy thử lịch), `_ws_audience`/`_ws_refresh`/`_ws_watch_targets`, `_ws_authenticate`, `websocket_endpoint`; `update_member` → `revalidate_soon` · `scheduler._fire` → `notify_command` · lifespan `manager.start()/stop()` (chỉ khi `db_ready`) · `GET .../status` thêm `read_at_ms` · test `tests/test_realtime.py`, `tests/test_realtime_ws.py`
- **Frontend:** `core/realtime_service.dart` (`RealtimeService.instance`, `DeviceEvent`, `isFresherStatus`, `RealtimeTransport`) · `main.dart` `_MainScreenState` start (initState/resumed) / stop (paused/detached/dispose) · `dashboard_tab.dart` `SmartDeviceCard` (`_onRealtimeEvent`, `_onRealtimeStatus`, `_applyStatus`, `_shouldPoll`) · `floor_plan/floor_plan_tab.dart` · `DeviceApi.fetchStatusStamped` · `websocket_provider.dart` thành lớp mỏng · test `test/realtime_service_test.dart`
- **Key logic:**
  - **Giao thức:** frame đầu `{"event":"connection.auth","token":<JWT Supabase hoặc app-token>}` (hoặc header `Authorization: Bearer`); token KHÔNG trong URL (Render log query string). Xác thực CÙNG đường HTTP (`get_current_user` → `provision_member` → `get_current_member`) ⇒ pending/blocked bị từ chối; không bao giờ tin user_id client gửi. Đóng `4401` token sai/thiếu, `4403` chờ duyệt/bị chặn, `4429` > `MAX_PER_USER`=10 kết nối/tài khoản hoặc > `MAX_LEGACY`=20 kết nối chưa xác thực, `1013` DB chưa sẵn sàng. Thành công → `connection.ready`.
  - **Payload:** `{event, device_id, timestamp (ms lúc phát), data}`. `device.status_changed` `data={brand, state (= data của GET status), read_at_ms}`; `device.offline`/`device.online` đi kèm khi chuyển qua/lại offline; `device.command_completed` `data={brand, action_type, action_value, action_label, source, user_name, success:true}`; `connection.ping`/`connection.pong`.
  - **Quyền:** `realtime_audience` đọc DB MỖI lần phát (AsyncSession riêng qua `main._with_session`) ⇒ đổi khu/vai có hiệu lực ngay sự kiện kế; thành viên không còn active ⇒ kết nối bị ngắt 4403 (lúc phát, khi chủ nhà PATCH thành viên, và mỗi 2 phút). Không xác định được quyền ⇒ KHÔNG gửi.
  - **Phát:** chỉ khi trạng thái ĐỔI so với lần phát trước; bản đọc bắt đầu sớm hơn bản đã phát bị bỏ. Lệnh lỗi/`success` khác True ⇒ không phát gì. Lệnh thành công + có kết nối ⇒ đọc lại sau 1,5s/5s (cửa thêm 32s > hành trình 30s), lệnh mới thay lịch đọc của lệnh cũ, bỏ nếu cache trẻ hơn 1,2s (vòng xác nhận của app vừa đọc). Việc gửi chạy nền — lệnh không phải chờ.
  - **Watcher:** khi có ≥1 kết nối, 15s/lần đọc thiết bị loại purifier/curtain/switch (KHÔNG máy cho ăn), bỏ thiết bị vừa đọc < 13s. Không ai kết nối ⇒ không đọc gì, không đọc lại sau lệnh.
  - **App:** một kết nối cho cả app (`_gen` vô hiệu callback kết nối cũ); backoff 1s→60s jitter ±20%, bị từ chối 5 phút (bấm huy hiệu "Mất kết nối" = `reconnectNow`); watchdog im lặng 70s; handshake 10s; payload rác bỏ qua. Live ⇒ thẻ Dashboard/Sơ đồ thôi poll 6s; mất live ⇒ poll lại; vừa live lại ⇒ đọc lại 1 lần (bỏ nếu vừa đọc < 5s). `isFresherStatus(read_at_ms)` chặn kết quả HTTP cũ về muộn ghi đè sự kiện mới; `_pendingMode` tô sáng lạc quan giữ nguyên luật cũ; Sơ đồ bỏ sự kiện khi thiết bị đang `sending`. Home Widget/shortcut (isolate nền) KHÔNG dùng /ws.
  - **App cũ (≤1.1.0):** kết nối không gửi auth → nhánh echo như trước (huy hiệu "Live"), KHÔNG bao giờ nhận dữ liệu thiết bị.
  - **Nguồn thực sự real-time:** lệnh qua app/widget/shortcut, trợ lý, kịch bản, lịch (chạy thử + scheduler). **Vẫn cần đọc định kỳ (watcher 15s khi có người mở app):** app Smart Life/VeSync, nút vật lý/công tắc tường, lịch cài trong máy — các hãng không đẩy sự kiện về backend. Remote RF cửa cuốn: không phát hiện được (cloud không biết).

### Kịch bản TỰ ĐỘNG + nhánh NGƯỢC LẠI + điều kiện PM2.5
- **Status:** ✅ code xong, chưa lên production (nhánh release/prod-ready)
- **Backend:** `services/scene_automation.py` (`SceneAutomation.tick`, `decide_branch`, `auto_unsafe_reason`, `AUTO_INTERVALS`) · `scheduler.ScheduleEngine(automation=…)` (`_kick_automation` task riêng, `wait_automation`, `cancel_automation`; `_fire(..., source=)`) · `scheduler_loop(read_state=)` ← lifespan truyền `_read_state_fresh` · `worker/runner.py` (`SceneAutomation(Session)` đọc thẳng connector) · `scene_condition_engine` loại `air_quality` (`_normalize_air_quality`, `_eval_air`, `_memo_reader`, `has_device_condition`, `DEVICE_TYPES`) · cột `scenes.else_actions`, `auto_enabled`, `auto_interval_min`, `auto_next_check_ms`, `auto_state`, `auto_last_run_ms`, `auto_last_detail` · `main._apply_scene_rules`, `_clean_auto_interval`, `_load_actions`, `_run_scene` nhánh else · `vesync_connector._air_quality_fields`
- **Frontend:** `scene_editor_screen.dart` viết lại thành khối NẾU / THÌ (hoặc HÀNH ĐỘNG khi không điều kiện) / NGƯỢC LẠI / TỰ ĐỘNG (`_block`, `_AirQualityDialog`, `describeSceneLogic`, `autoUnsafeReason`, cảnh báo khi tự động ĐÓNG cửa) · `scene_api.dart` (`SceneCondition.air`, `Scene.elseActions/autoEnabled/autoIntervalMin/autoState/autoLastRunMs/autoLastDetail/allActions`, `sceneAutoIntervals`, `SceneRunResult.elseBranch`) · ⚡ trên thẻ kịch bản ở Dashboard · `core/device_status.dart` `AirQuality`/`airQualityOf` · `screens/air_quality_badge.dart` (Dashboard thẻ máy lọc + bảng điều khiển Sơ đồ) · Home Widget nối " • PM2.5 N" vào nhãn · `helpTopics` mục Kịch bản
- **Key logic:**
  - **PM2.5:** VeSync trả thêm `pm25` (µg/m³), `air_quality` (mức 1-4 do MÁY xếp), `filter_life` (%) — đọc `purifier.state.pm25`/`air_quality_level`/`filter_life` (KHÔNG `_read(..., 'air_quality')`: ở `purifier` deprecated đó là PM2.5). Thiếu/ngoài khoảng → bỏ key. Chỉ THÊM key ⇒ app cũ/Widget không vỡ. `_state_key` của /ws so cả dict ⇒ PM2.5 đổi = 1 sự kiện (≤1/15s/máy khi có app mở); `device_history._vesync_key` không đổi ⇒ không có lịch sử rác.
  - **Điều kiện `air_quality`** `{device_id, comparison: above|below, value: 1..999}` — chỉ máy lọc (khác → 400); `above` = `>`, `below` = `<`. Offline / không có `pm25` / lỗi đọc → unknown. Cùng thiết bị trong nhiều điều kiện ⇒ 1 lần đọc (`_memo_reader`).
  - **NGƯỢC LẠI** (`else_actions`, chuẩn hóa như `actions`, prefix lỗi "Ngược lại: "): chạy tay `failed` + có else → chạy else (`branch:"else"`); `unknown` KHÔNG BAO GIỜ chạy nhánh nào. Giọng nói từ chối kịch bản mở cửa ở CẢ hai nhánh; app hỏi xác nhận nếu nhánh nào có mở cửa.
  - **TỰ ĐỘNG** chạy theo SƯỜN: `passed` & `auto_state != passed` → THÌ; `failed` & `!= failed` → NGƯỢC LẠI (trống thì chỉ ghi `failed`); unknown → giữ nguyên. Kết quả không đổi ⇒ không gửi (ai chỉnh tay thì giữ). Lệnh lỗi → `retry_then`/`retry_else` ⇒ kỳ sau thử lại, không báo thành công. Chu kỳ ∈ {2,5,10,15,30,60} phút (mặc định 10).
  - **Chống trùng:** claim CAS `UPDATE scenes SET auto_next_check_ms=now+chu kỳ WHERE id AND next/state/conditions/actions/else/interval khớp ảnh chụp`; ghi kết quả chỉ khi `auto_next_check_ms` vẫn = mốc đã claim (sửa giữa chừng ⇒ bỏ kết quả cũ). Chạy trong task riêng do `ScheduleEngine.tick` khởi (không làm trễ cửa sổ 120s của lịch; lượt trước chưa xong thì bỏ lượt), thừa hưởng standby/heartbeat/`SCHEDULER_ENABLED`. Quyền = hệ thống (mọi thiết bị trong DB, như `scheduler_target_device`); gửi qua `scheduler._fire` (source `scene`, detail `Tự động: “tên”`, có lịch sử + /ws).
  - **Luật lưu** (`_apply_scene_rules`): bật tự động cần ≥1 điều kiện thiết bị/PM2.5 (chỉ giờ → dùng Hẹn giờ), không MỞ CỬA / máy cho ăn ở cả hai nhánh (cũng chặn lại lúc gửi); else cần có điều kiện. Request tự bật/gửi → 400; app cũ (không gửi trường mới) làm kịch bản vi phạm (vd xóa hết điều kiện) → tự TẮT tự động thay vì chặn. Đổi conditions/actions/else/auto_* → reset `auto_state`/`auto_next_check_ms`/`auto_last_detail`; đổi tên/icon thì không.
  - ⚠️ Cửa `clkg` không có cảm biến: "đang mở" suy từ lệnh cuối (app/công tắc tường); mở bằng remote RF ⇒ tự động không biết để đóng.
  - Test: `backend/tests/test_scene_automation.py`, `test_vesync_air_quality.py` · `frontend/test/zones_scenes_test.dart` (nhóm "PM2.5, NGƯỢC LẠI, TỰ ĐỘNG"), `test/air_quality_test.dart`.

### Điều kiện kịch bản (giờ + trạng thái thiết bị, AND/OR)
- **Status:** ✅ code xong, chưa lên production (nhánh release/prod-ready)
- **Backend:** `services/scene_condition_engine.py` (`normalize_conditions` lúc lưu, `load_stored`, `evaluate_conditions`, `combine`, `time_in_range`, `observed_state`, `SKIP_MESSAGES` — sạch HTTP/DB, quyền + cách đọc trạng thái do `main.py` truyền vào) · cột `scenes.conditions` · `main._normalize_scene_conditions`, `_read_state_fresh`, cổng điều kiện trong `_run_scene` (dùng chung endpoint `/run` lẫn giọng nói)
- **Frontend:** `core/scene_api.dart` (`SceneCondition`, `SceneConditions`, `SceneRunResult.fromResponse`/`conditionsBlocked`) · `core/device_type.dart` `conditionStateOptions` · mục "ĐIỀU KIỆN" trong `scene_editor_screen.dart` (`describeSceneCondition`, chọn khoảng giờ bằng 2 `showTimePicker`, chọn thiết bị → trạng thái, `SegmentedButton` "Tất cả đều đúng"/"Chỉ cần 1 đúng" khi ≥2 điều kiện) · snack cam trong `dashboard_tab._runScene` · 1 dòng `helpTopics`
- **Key logic:**
  - Schema `{"operator":"AND"|"OR","items":[{"type":"time_range","start":"HH:MM","end":"HH:MM","timezone":"Asia/Ho_Chi_Minh"}, {"type":"device_state","device_id","expected_state"}]}`. Lưu NULL khi không có điều kiện (= kịch bản cũ). GET luôn trả object (`{"operator":"AND","items":[]}` khi không có; thêm `invalid:true` nếu JSON trong DB hỏng). Tối đa 10 điều kiện.
  - **Ba giá trị** `passed|failed|unknown`, gộp kiểu Kleene. `passed` chạy THÌ; `failed` chạy NGƯỢC LẠI nếu có (xem mục Kịch bản TỰ ĐỘNG), không có thì bỏ qua; unknown luôn bỏ qua. Unknown = offline, lỗi/quá 12s đọc, trạng thái không rõ, cửa đang chạy (`opening`/`closing`) hoặc `stopped`, thiết bị đã xóa, thiết bị NGOÀI QUYỀN người chạy (không đọc luôn — không "mượn" thiết bị để vượt quyền). Offline KHÔNG BAO GIỜ thành "tắt".
  - Giờ: `[start, end)`, `start > end` = qua đêm; `start == end` → 400 lúc lưu (mơ hồ), gặp trong DB → unknown. Quy đổi theo `timezone` của điều kiện, không phụ thuộc giờ máy chủ Render.
  - Trạng thái mong muốn theo loại (`device_kind`): máy lọc/công tắc/chưa rõ = `on|off`; cửa = `open|closed` (đọc `door_state`); máy cho ăn KHÔNG làm điều kiện được ("ON" chỉ là online). Lúc lưu kiểm thiết bị tồn tại + người lưu dùng được (404/403) + trạng thái hợp lệ (400). ⚠️ Cửa `clkg` chỉ có DP `control` ⇒ `closed` là SUY từ lệnh cuối ≥30s; remote RF không lên cloud.
  - Đọc trạng thái luôn MỚI (`_read_state_fresh` bỏ cache 3s, rồi cập nhật cache + `observe_state`). Điều kiện giờ đánh giá trước; AND đã sai / OR đã đúng ⇒ không gọi cloud.
  - `/run` không đạt → HTTP 200 `{status:"skipped", message, data:{executed:false, results:[], skipped:0, conditions:{result,reason,items}}}`. App cũ (chỉ biết "success") hiện `message` như lỗi — vẫn đúng: không gì chạy. Đạt → như cũ + `executed:true`, `conditions`.
  - Không đổi quyền tạo/sửa/xóa/chạy; xác nhận MỞ CỬA ở app vẫn hỏi trước khi gọi `/run`; giọng nói vẫn từ chối kịch bản mở cửa trước cả điều kiện. PATCH không gửi `conditions` = giữ nguyên; `null`/items rỗng = xóa.
  - ⚠️ Thứ tự deploy: backend trước APK — backend cũ bỏ qua âm thầm field `conditions` (Pydantic ignore) ⇒ app mới tưởng đã lưu.
  - Test: `backend/tests/test_scene_conditions.py` (engine + HTTP) · migration ở `test_database_schema.py` · `frontend/test/zones_scenes_test.dart`.

### Sơ đồ mặt bằng 2D
- **Status:** ✅ code xong, chưa lên production (nhánh release/prod-ready)
- **Backend:** `models/floor_plan.py` (bảng `floor_plans`, 1 hàng id=1, `layout` JSON text) · `services/floor_plan.py` (`DEFAULT_LAYOUT`, `sanitize_layout`, `parse_stored`, `visible_layout` — thuần, không DB) · `GET /api/floor-plan` (active member) + `PUT /api/floor-plan` (`require_owner`) trong `main.py`
- **Frontend:** tab "Sơ đồ" (`main.dart`, index 1) · `core/floor_plan.dart` (`FloorPlan`/`PlanRoom`/`PlanDoor`/`DevicePlacement`, `PlanGeometry`, `FloorPlanApi`) · `core/device_status.dart` (`describeDeviceStatus`, `currentActionKey`, `statusConfirms`, `needsPolling`) · `screens/floor_plan/` (`floor_plan_tab.dart` màn + chế độ sửa, `floor_plan_painter.dart` vẽ phòng/tường/cửa/nhãn, `plan_device.dart` `DeviceMarker` + `DeviceLive`, `device_control_sheet.dart`, `plan_edit_sheets.dart`) · 2 mục `helpTopics`
- **Key logic:**
  - **Lưu ở DB, không ở máy**: sơ đồ là thuộc tính của NHÀ (như khu) — cả nhà thấy cùng 1 bố cục, chủ nhà sửa 1 lần. Không lưu từng máy (mỗi người phải tự đặt lại) và không hardcode (không sửa được trong app).
  - Đơn vị MÉT; thiết bị lưu theo tọa độ trong PHÒNG ⇒ không phụ thuộc màn hình/zoom, kéo phòng thì thiết bị + cửa đi theo. Kích thước thật mặc định: Phòng chính 4,09×3,00, Phòng tắm 2,17×3,06. **Không đoán** vị trí tương đối, cửa, vị trí thiết bị: mặc định để cạnh nhau, không cửa, `configured:false` ⇒ app hiện lời nhắc. Cửa vẽ = khe tường, KHÔNG vẽ chiều mở (chưa có dữ liệu).
  - Hiển thị: `PlanGeometry.fit` giữ tỷ lệ (không kéo giãn trục); icon là widget riêng đặt trong cùng `InteractiveViewer` và thu theo 1/zoom quanh đúng tâm ⇒ vị trí không lệch, kích thước icon không đổi. Mỗi thiết bị 1 `ValueNotifier<DeviceLive>` ⇒ đổi trạng thái chỉ vẽ lại icon đó; painter nằm trong `RepaintBoundary`.
  - Trạng thái icon: sáng = bật/mở; viền + chữ đỏ + ☁ = thiết bị `offline`; vòng xoay = đang gửi/chờ xác nhận hoặc cửa đang chạy; "?" = chưa đọc được (2 lần đọc lỗi liên tiếp → coi là cũ). Máy chủ không trả lời → banner đỏ + thử lại 5s, bảng điều khiển khóa nút.
  - Điều khiển: hành động lấy từ `deviceActionOptions` (cùng list với Hẹn giờ/Kịch bản — cửa chỉ mở/dừng/đóng, máy cho ăn 1-3 phần). Lệnh lỗi → báo lỗi; gửi được nhưng trạng thái thật không đổi sau ~10s → cảnh báo "chưa báo trạng thái mới", KHÔNG báo xác nhận.
  - Thiết bị chưa đặt → hàng dưới sơ đồ, vẫn chạm để điều khiển (không thiết bị nào bị "mất"). Chế độ sửa: tắt pan/zoom của khung nhìn (1 ngón dùng để kéo vật), chọn vật theo chỗ chạm xuống (`DragStartBehavior.down`), tỷ lệ chỉ tính lại khi thả (tránh co giãn dưới ngón tay).
  - Test: `backend/tests/test_floor_plan.py` (quyền, lọc theo khu, validate, DB cũ được tạo bảng không mất dữ liệu) · `frontend/test/floor_plan_test.dart` (tỷ lệ, mét↔px, kéo/hút/kẹp, diễn giải trạng thái) · `frontend/test/floor_plan_screen_test.dart` (vị trí icon trước/sau zoom+pan, chạm mở đúng thiết bị, lệnh lỗi không báo thành công, offline, chủ nhà sửa + lưu).

### Lịch sử điều khiển (ai / từ đâu / lúc nào)
- **Status:** ✅
- **Backend:** `models/command_log.py` (bảng `command_logs`) · `services/command_log.py` (`record`, `action_label`, `mark_sent`/`recently_sent`, `prune_old` 90 ngày) · `services/device_history.py` (`classify_tuya_logs` thuần, `sync_external_events`, `observe_state`) · `fetch_event_logs` trong `tuya_connector.py`/`rojeco_connector.py` (helper chung `fetch_tuya_logs`, CHỈ ĐỌC) · `GET /api/history` · `?via=` trên 2 endpoint control · `scheduler._fire`
- **Frontend:** `core/history_api.dart` (`HistoryEntry`, `HistorySource` — nơi duy nhất map nguồn → nhãn/icon) · `screens/history_screen.dart` (nhóm theo ngày, chip lọc thiết bị, "Chỉ ngoài app", tải thêm theo `before_ms`) · menu tài khoản → "Lịch sử điều khiển" · `via: 'widget'|'shortcut'` trong `widget_service.dart`/`shortcut_handler.dart` · mục hướng dẫn trong `helpTopics`
- **Key logic:**
  - Nguồn hệ thống: `app`/`widget`/`shortcut` (client tự khai qua `via`, chỉ nhận 3 giá trị này — không giả được `schedule`...), `voice` (detail = câu nói), `scene` (tên kịch bản), `schedule` (tên lịch; không có người khi tự chạy, có người khi "chạy thử").
  - Tên người = `display_name` > phần trước @ email. ⚠️ **Khi xác thực TẮT, mọi lệnh là của chủ nhà giả** ⇒ phải bật xác thực mới ghi đúng từng người.
  - **Tuya (đã kiểm với nhật ký thật 2026-11-05):** type 5 `event_from` = `cloud2cloud` (backend này, đã tự ghi kèm tên → bỏ), `2` (app Smart Life → `tuya_app`), khác → `external`. Type 7 luôn `event_from=1`; không có lệnh type 5 trong cửa sổ trước đó (20s; máy cho ăn 180s vì nhả hạt xong mới báo `feed_report`) ⇒ `device`. Chỉ xét DP `control`/`switch_1`/`manual_feed`/`feed_report` (máy bơm báo `remote_list` mỗi sáng — nhiễu). `stop` không có lệnh có thể là cửa tự dừng cuối hành trình. Máy cho ăn tự chạy 07:00/18:30 theo lịch cài trong máy → hiện là `device`.
  - Đồng bộ Tuya lúc mở màn lịch sử (không chạy nền — tiết kiệm quota): mỗi thiết bị ≤1 lần/60s, nhìn lại 7 ngày, `ext_id` chống trùng; lỗi/hết quota → bỏ qua, lần sau thử lại.
  - **VeSync:** không có nhật ký → so (status, mode, speed) với lần đọc thật trước; đổi mà hệ thống không gửi lệnh trong 60s ⇒ `external`. Chỉ thấy khi có người mở app; giờ = lúc PHÁT HIỆN. Mốc lưu trong RAM (restart mất mốc → lần đọc đầu không ghi).

### Thành viên: đăng ký tự do, chủ nhà thêm vào nhà · Mật khẩu · Hướng dẫn
- **Status:** ✅
- **Frontend:** `screens/admin_screen.dart` (ô tìm kiếm `foldVietnamese`, nhóm Chưa thuộc nhà / Trong nhà / Đã chặn, nút "Thêm vào nhà" = vai + khu + active trong 1 bước) · `screens/pending_screen.dart` ("Chưa thuộc nhà nào") · `screens/forgot_password_screen.dart` · đổi mật khẩu ở `profile_screen.dart` · `screens/help_screen.dart` + `screens/onboarding_screen.dart`
- **Backend:** không đổi API — "thêm vào nhà" = `PATCH /api/members/{id}` `{status: active, role, zone_ids}`; thông báo 403 pending đổi thành "chưa được thêm vào nhà".
- **Key logic:** đổi mật khẩu bắt nhập mật khẩu HIỆN TẠI (đăng nhập lại) trước `updateUser`; quên mật khẩu = `resetPasswordForEmail` -> `verifyOTP(type: recovery)` -> `updateUser(password)` -> đã đăng nhập. Mã dài 6-10 số (Supabase cho chỉnh độ dài).

### Kịch bản (scenes) + khu dùng chung + nhà theo khu
- **Status:** ✅ (nhánh release/prod-ready, chưa lên production)
- **Backend:** `models/scene.py` · `/api/scenes` (+ `/run`) · `zones.is_shared` · `core/household._visible_zone_ids` (khu được cấp HOẶC dùng chung — 1 subquery cho device/zone/schedule query) · `require_scene_write`
- **Frontend:** `core/scene_api.dart` · `screens/scene_editor_screen.dart` · hàng kịch bản + chip lọc khu trên `dashboard_tab.dart` · `core/zone_groups.dart` · admin menu khu "Dùng chung cả nhà"
- **Key logic:**
  - Hành động kịch bản CHUẨN HÓA lúc lưu qua `normalize_action` (sai loại → 400). Chạy TUẦN TỰ (tránh lệnh chen làm lẫn interlock cửa). Thiết bị ngoài khu người chạy → bỏ qua, báo `skipped`.
  - Kịch bản có MỞ CỬA: app hỏi xác nhận (`sceneOpensDoor`); gọi bằng giọng nói → TỪ CHỐI (nhận dạng có thể nghe nhầm).
  - Điều kiện chạy (giờ / trạng thái thiết bị, AND/OR): xem mục "Điều kiện kịch bản" ở đầu file.
  - Giọng nói: `local_parser.match_scene` — tên kịch bản xuất hiện trong câu (tên dài nhất thắng), xét TRƯỚC tường lửa từ khóa thiết bị; câu có giờ hẹn thì không khớp.
  - Chip "Phòng khách 1/3": thứ tự khu theo backend (sort_order), kéo-thả thiết bị chỉ ở "Tất cả". Ô thống kê dùng số thật (thiết bị/đang bật/khu) — trước đây "24°C / 60%" viết cứng.

### Giao diện sáng/tối + Hồ sơ cá nhân + đọc phản hồi
- **Status:** ✅
- **Backend:** `members.avatar_color` · `PATCH /api/me` (chỉ tên + màu của chính mình)
- **Frontend:** `theme/app_colors.dart` (`AppPalette`) · `core/theme_controller.dart` · `screens/profile_screen.dart` · `core/avatar.dart` · `core/voice_feedback.dart` (flutter_tts)
- **Key logic:** bản tối giữ NGUYÊN màu cũ; bản sáng màu nhấn đậm hơn cho đủ tương phản. Mặc định Tối. Icon status bar đổi theo nền (`AnnotatedRegion`). TTS dừng khi bật mic (tránh mic thu lại giọng đọc); speech_to_text `initialize` 1 lần, mic bị từ chối → giải thích + nút Mở Cài đặt.

### <Tên feature>
- **Status:** 📋 planned | 🚧 in progress | ✅ done
- **Backend:** model · service · endpoints liên quan
- **Frontend:** core · screens · widgets · native
- **Key logic:** điểm logic quan trọng/dễ sai
```

---

## Features

### Hẹn giờ thiết bị (schedule server-side: đơn + khoảng)
- **Status:** ✅ done
- **Backend:** `ScheduleModel` (`models/schedule.py`, bảng `schedules`) · `ScheduleRunModel`/`SchedulerHeartbeatModel` (`models/schedule_run.py`) · `services/scheduler.py` (`ScheduleEngine` dùng chung + `scheduler_loop` + `execute_schedule_action` + `_is_time_due`/`_end_days`) · `household.scheduler_target_device` · `run_startup_migrations` (`core/database.py`) · `/api/schedules` GET/POST/PATCH/DELETE + `/api/schedules/{id}/run?part=start|end` + helper `_create_schedule_row` (`main.py`) · **worker tại nhà** `backend/worker/` (`python -m worker`) · test `test_scheduler_helpers.py`, `test_scheduler_engine.py`, `test_worker.py`.
- **Frontend:** `core/schedule_api.dart` (`Schedule` model + `ScheduleApi`) · `screens/schedule_tab.dart` (tab thứ 3 "Hẹn giờ": list + form bottom-sheet) · `main.dart` (NavigationDestination + IndexedStack).
- **Key logic:**
  - **Hẹn giờ ĐƠN**: 1 lịch = 1 thiết bị + 1 giờ (`"HH:MM"` giờ VN) + 1 hành động (`on`/`off`/`mode`+value) + ngày lặp (`days` CSV 0=Thứ2…6=CN, rỗng = mỗi ngày).
  - **Hẹn giờ KHOẢNG**: thêm `end_time` + `end_action_type/value` — 2 mốc trong 1 lịch (vd 16:30 lọc Cao → 17:30 lọc TB). `end_time` NULL = lịch đơn (backward compatible). **Qua đêm**: `end_time < time` hợp lệ, end kích hoạt NGÀY HÔM SAU — ngày check end dịch +1 mod 7 (`_end_days`); chỉ chặn end == start. Start và end bắn ĐỘC LẬP, mỗi mốc có fired-date riêng (`last_fired_date`/`last_end_fired_date`) → restart giữa khoảng vẫn trả thiết bị về trạng thái "sau".
  - **One-shot** (`one_shot=True`): lịch đơn tự `enabled=False` sau start; lịch khoảng tắt sau end. Lỡ trọn cửa sổ của hành động cuối (server ngủ) → tự tắt + log "lịch 1 lần đã lỡ giờ" (tránh bắn nhầm tuần sau cùng thứ). Dùng cho lịch tạo từ giọng nói.
  - Cột mới thêm bằng `run_startup_migrations(engine)`, gọi cùng `create_all` trong `init_db()` (`main.py`) — ALTER TABLE cột thiếu, idempotent (create_all KHÔNG alter bảng đã tồn tại). `init_db()` chạy **trong lifespan** bọc try/except (không phải tầng import): lỗi DB → boot degraded, không sập app.
  - Vòng lặp asyncio khởi động trong **lifespan** (`main.py`) — **chỉ khi `db_ready=True`**, tick **30s**: mốc "đến giờ" khi `0 <= now - giờ hẹn < 120s` (grace) VÀ fired-date != hôm nay. **Đánh dấu fired-date TRƯỚC khi gửi lệnh** → lệnh chậm/lỗi không bắn lặp (an toàn với motor cửa). Lỗi 1 lịch không dừng vòng lặp; start xử lý trước end trong cùng tick (khoảng ngắn hơn grace vẫn đúng thứ tự).
  - Hành động tái dùng nguyên primitive connector (`turn_on`/`turn_off`/`set_mode`) + `_cache_invalidate` sau lệnh (truyền callback từ main.py, tránh circular import). **Trước khi gửi** (mới): thiết bị phải còn trong `devices` (`scheduler_target_device`), **hãng lấy từ DB** (không tin `schedules.brand`), hành động qua `normalize_action` theo loại — sai (vd cửa nhận `on`) → `rejected`, không gửi, ghi lịch sử thất bại. Gửi có timeout 60s.
  - **Chống bắn trùng (nhiều tiến trình):** claim = 1 `UPDATE schedules … WHERE fired-date != hôm nay AND time/days/end_time/one_shot/thiết bị/hành động khớp ảnh chụp lúc đọc` (compare-and-set) + cùng transaction `INSERT schedule_runs` `UNIQUE(schedule_id, part, occurrence)`. rowcount ≠ 1 hoặc trùng UNIQUE → rollback, bỏ qua. Hệ quả: tắt/bật lại lịch trong cùng cửa sổ 120s KHÔNG bắn lần 2 (trước đây có). Không dùng advisory lock (pooler transaction mode, khóa rò = không ai bắn).
  - **Phục hồi:** `claimed → sending → success|retry|failed`; ghi `sending` TRƯỚC khi gọi connector. Hàng `claimed`/`sending` không cập nhật > `LEASE_SECONDS`=90 → tiến trình bất kỳ giành lại bằng CAS (status + updated_at_ms). `claimed` = chắc chắn chưa gửi → gửi nếu còn cửa sổ. `sending` = không biết → `RETRY_POLICIES`: máy lọc/công tắc gửi lại (10 phút, 3 lần), cửa (3 phút, 2 lần), **máy cho ăn không bao giờ gửi lại**, loại lạ không. Thất bại thì `retry` sau backoff 30s. Lịch bị sửa/xóa sau claim → không gửi lại. Bỏ cuộc → `abandoned`/`failed` + dòng lịch sử `success=false`.
  - **Nơi chạy** (`SCHEDULER_ENABLED`, chỉ cho vòng lặp trong API): trống/`1` = chạy như trước; `0` = tắt; `auto` = đứng chờ khi có nhịp tim worker `running` < 90s, tự tiếp quản khi worker im lặng/dừng sạch. Worker (`python -m worker`) dùng giờ **Postgres** (`clock_timestamp()`) làm đồng hồ (Pi không có RTC), engine DB riêng, không tự tạo bảng. Nhịp tim mọi tiến trình ở `scheduler_heartbeats`; `python -m worker status` đọc từ máy bất kỳ. Dọn `schedule_runs` > 30 ngày, nhịp tim > 7 ngày (mỗi giờ). Vận hành + chuyển đổi: `backend/worker/README.md`.
  - PATCH đổi `time`/bật `enabled` → reset `last_fired_date`; đổi `end_time`/bật enabled → reset `last_end_fired_date`; gửi `end_time: null` TƯỜNG MINH → xóa sạch bộ end (thành lịch đơn). Validate merged (giá trị mới ưu tiên, thiếu lấy từ row): action ∈ on/off/mode, mode cần value (cùng luật cho bộ end), time regex HH:MM, days CSV 0-6, có end_time thì bắt buộc end_action_type.
  - `/run` chạy ngay để test (KHÔNG đổi fired-date); `?part=end` chạy hành động kết thúc (lỗi rõ nếu lịch đơn).
  - Múi giờ cố định `ZoneInfo("Asia/Ho_Chi_Minh")` (server Render chạy UTC) — cần `tzdata` trong requirements.
  - ⚠️ Phụ thuộc server luôn thức (UptimeRobot ping `/health`); ổ đĩa Render free ephemeral → lịch mất khi **redeploy** (nâng cấp DB ngoài nếu cần bền).
  - Form frontend: `SegmentedButton` "Một mốc"/"Khoảng"; Khoảng hiện thêm tile Giờ kết thúc + chip Hành động kết thúc (đổi thiết bị reset cả 2 action key); end == start chặn bằng snackbar, end < start hiện ghi chú "Kết thúc vào ngày hôm sau (lịch qua đêm)". Card khoảng hiện `"16:30 → 17:30"` (fontSize 18, qua đêm thêm `⁺¹`) + `"Lọc Cao → Lọc TB • <tên>"` (`_actionSummary`); tag "1 lần" khi `oneShot`. Hành động theo **loại thiết bị** (`device_type.dart`): máy lọc = Bật/Tắt/Thấp/TB/Cao/Auto/Ngủ; cửa = Mở/Đóng; máy ăn = Nhả 1-3 phần. Tap card để sửa; Switch bật/tắt lịch (PATCH); nút xóa có dialog xác nhận.

### Quản lý thiết bị (devices)
- **Status:** ✅ done
- **Backend:** `DeviceModel` (`models/device.py`) · `/api/devices` GET/POST/DELETE (`main.py:118-155`).
- **Frontend:** `device_api.dart` (`fetchDevices`/`fetchStatus`/`sendMode`/`sendAction`) · `dashboard_tab.dart` (list + card).
- **Key logic:** loại thiết bị phân ở client qua `core/device_type.dart` (**nơi duy nhất**): `deviceTypeOf(name, category:)` — `category` từ backend (`purifier`/`curtain`/`feeder`/`switch`) thắng, NULL/lạ → suy từ TÊN ('bơm'/'tăng áp'/'công tắc'→powerSwitch — kiểm TRƯỚC vì "tăng áp" chứa "ăn"; 'lọc'→airPurifier, 'cửa'→curtain, 'mèo'/'ăn'→feeder). Card powerSwitch: switch bật/tắt + nhãn Đang chạy/Đã tắt/Mất kết nối, poll 6s như máy lọc — dùng chung bởi dashboard, widget_service, schedule_tab. Card máy lọc & cửa có nhãn trạng thái sống (`statusLabel`) đọc từ `/status`. Base URL/timeout gom về `core/config.dart` (`AppConfig`).

### Điều khiển bật/tắt & chế độ
- **Status:** ✅ done
- **Backend:** `/api/test-control/{brand}/{id}?action=` và `/mode?mode=` (`main.py`) → connector `turn_on/turn_off/set_mode`.
- **Frontend:** `DeviceApi.sendMode`/`sendAction` · nút mode + switch trong `dashboard_tab.dart`.
- **Key logic:**
  - Endpoint kiểm tra `bool` connector trả về — lệnh thất bại → `{status:"error", message}` với `message` = `connector.last_error` (vd `Tuya 28841004: ...`, reset trước mỗi lệnh). `DeviceApi.sendAction/sendMode` trả `String?` (null = OK) và snack đúng lý do.
  - Frontend: `_sending` chặn double-tap; `_pendingMode` tô sáng lạc quan nút vừa bấm. **Reconcile theo giá trị**: `_refreshStatus` chỉ xóa `_pendingMode` khi `_currentModeValue(status thật)` KHỚP mode vừa bấm (hoặc quá hạn `_pendingSince` ~10s) → highlight KHÔNG nhảy về mode cũ khi cloud chưa propagate. `_refreshAfterCommand` poll lại nhiều nhịp (~0.7/1.3/2/3s) với `fresh=true` (bỏ cache), dừng sớm khi đã khớp.
  - Nút cửa (Mở/Dừng/Đóng) KHÔNG bị khóa — luôn bấm được; tô sáng nút khớp `door_state` (`activeDoorMode`). Backend tự chèn `stop` trước open/close nên an toàn.
  - Connector Tuya/Rojeco dùng `asyncio.to_thread` cho call HTTP đồng bộ → không block event loop. Mode phụ thuộc brand (tuya: open/close/stop; vesync: low/med/high/auto/sleep/off).

### Trạng thái sống thiết bị
- **Status:** ✅ done
- **Backend:** `/api/devices/{brand}/{id}/status` (`main.py`, opt `?fresh=1` bỏ cache) → `connector.get_device_state`; cache in-memory TTL ~3s (`_status_cache`), tự xóa sau mỗi lệnh điều khiển.
- **Frontend:** `DeviceApi.fetchStatus(brand, id, {fresh})` (`device_api.dart`) — dùng ở dashboard & Home Widget; card máy lọc/cửa tự động poll `Timer.periodic(6s)` (dùng cache) **chỉ khi /ws không live** (xem "Trạng thái thiết bị thời gian thực"), refresh sau lệnh dùng `fresh:true`. **Poll tự tạm dừng** khi tab Home ẩn (`DashboardTab.isVisible` từ IndexedStack) hoặc app vào nền (`WidgetsBindingObserver`), refresh ngay khi hiển thị lại (`didUpdateWidget` + `_setPolling`). Card báo ON/OFF thật về parent qua `onStatusChanged` → header đếm "Đang bật" chính xác (trước đây chỉ đếm `is_active` tĩnh).
- **Key logic:** shape khác nhau theo brand; field chung là `status` (ON/OFF/offline). Tuya thêm `door_state`/`position`; VeSync thêm `mode`/`speed`. Rojeco: `status` ON(online)/offline + `feed_state` (standby/feeding/done) + `last_feed` (DP `feed_report`); card + widget hiện "Sẵn sàng • lần trước N phần" / "Đang nhả hạt..." / "Mất kết nối".
  - VeSync connector viết cho pyvesync 3.4.2: `_read()` ưu tiên `purifier.state.*` (tránh property deprecated), bọc try/except. `set_mode` ưu tiên API mới `set_fan_speed`/`set_auto_mode`/`set_sleep_mode` (fallback hàm cũ), validate theo `purifier.fan_levels`.
  - **Tuya cửa — suy `door_state` từ trạng thái THẬT trên cloud, KHÔNG từ lịch sử lệnh app.** `get_device_state` đọc DP status từ cloud rồi ưu tiên theo thứ tự: (1) **vị trí thật** (thử lần lượt `_POSITION_DPS`=`percent_state`/`position`/`curtain_position`/`percent_control`) → 100=open, 0=closed, giữa=partial; (2) **tình trạng thật** (`_WORK_STATE_DPS`=`work_state`/`doorcontrol_state`/`situation_set`/`door_state`) map qua `_WORK_STATE_MAP`; (3) **chỉ khi không có (1)(2)** mới fallback DP `control` (= LỆNH CUỐI echo trên cloud, có thể cũ/kẹt). Không nhận ra DP nào → `unknown` + in cảnh báo `[Tuya Door] ⚠️ ... dps=...`. Tên DP là danh sách ứng viên (hằng số đầu `tuya_connector.py`) — bổ sung tên nếu log báo thiết bị dùng tên khác.

### Trợ lý giọng nói (AI)
- **Status:** ✅ done
- **Backend:** `/api/ai/parse` (`main.py`) — firewall từ khóa thiết bị → local parser (câu đơn) hoặc AI (câu phức có "và/rồi/với/nhưng") → thực thi song song `asyncio.gather`.
- **Frontend:** `ai_assistant_tab.dart` (speech-to-text) · `chat_bubble.dart` · `websocket_provider.dart`.
- **Key logic:**
  - Câu không chứa từ khóa thiết bị bị chặn sớm (không gọi AI); firewall có thêm "hẹn"/"lịch" cho câu hẹn giờ. Local parser ưu tiên để tiết kiệm chi phí LLM.
  - **Executor nhận cả 2 bộ giá trị action**: AI phát `on`/`off`, local parser phát `turn_on`/`turn_off` — dispatch trong `execute_single_action` khớp cả hai (fix lỗi lệnh local "bật/tắt máy lọc" không chạy). Sau mỗi action gọi `_cache_invalidate` (như endpoint control) để status đọc lại không dính cache cũ.
  - `ai_parser.py`: client OpenRouter khởi tạo **lười** (`_get_client`) — thiếu `OPENROUTER_API_KEY` app vẫn boot, chỉ AI fallback bị vô hiệu (trả `[]` + log warning).
  - Frontend: request có timeout 30s; non-200 hiện bubble lỗi (trước đây `_isTyping` kẹt vô hạn); `dispose()` giải phóng controller/timer/mic. Huy hiệu "Live" đọc trạng thái kết nối /ws DÙNG CHUNG của `RealtimeService` (live sau `connection.ready`); bấm khi mất kết nối = nối lại ngay. Không còn gửi/nhận echo.

### Giọng nói TẠO lịch hẹn (NL → schedule)
- **Status:** ✅ done
- **Backend:** `services/vn_time_parser.py` (MỚI: `extract_schedule_times` + `resolve_target_days`) · `local_parser.py` (intent schedule, refactor `_extract_device_actions`) · `main.py` (`_create_schedule_from_intent`, `_verb_to_schedule_action`, `_action_label_vn`) · prompt few-shot schedule trong `ai_parser.py` · test `backend/tests/test_vn_time_parser.py`.
- **Frontend:** không cần sửa — bubble "Đã hẹn 16:30 • Chế độ 3" render bằng `chat_bubble.dart` sẵn có; lịch mới hiện trong tab Hẹn giờ sau refresh.
- **Key logic:**
  - **Trigger = parse được mốc giờ.** `parse_command_locally` gọi `extract_schedule_times(text)` TRƯỚC: None → đường thi hành ngay như cũ (hành vi không đổi); có giờ → CHỈ trả `{"intent":"schedule", brand, id, action, mode, time, end_time, end_action, end_mode, day_offset, recurring_daily}` hoặc `[]` (AI fallback thử). KHÔNG BAO GIỜ trộn schedule + immediate → "hẹn 16h30 bật quạt" không thể bật quạt luôn.
  - `vn_time_parser` nhận: "16 giờ 30"/"16h30"/"16:30"/"X giờ rưỡi"/"X giờ Y phút", giờ chữ 1-12 ("bảy giờ"), buổi sáng/trưa/chiều/tối/đêm (cửa sổ quanh mốc, loại trừ "tối đa"; khoảng thiếu buổi 1 bên → chia sẻ buổi nếu giữ được end > start), "mai"→day_offset 1, "mỗi ngày/hàng ngày"→recurring, "từ X đến/tới Y"→khoảng (end < start = qua đêm). Trả kèm `cleaned_text/head/tail` (đã cắt cụm giờ/buổi — tránh "đêm" trong "11 giờ đêm" match nhầm mode sleep).
  - Trích thiết bị/hành động chạy trên `cleaned_text` (tái dùng nguyên keyword matching cũ). Khoảng 2 hành động: parse riêng head/tail quanh mốc "đến" (tail thiếu từ khóa thiết bị → ghép mồi `_BRAND_HINT`); khoảng 1 hành động → end mặc định Tắt, cửa mở→đóng, cửa đóng/dừng KHÔNG đoán (an toàn: không tự mở cửa → rơi về lịch đơn).
  - `_create_schedule_from_intent` (main.py): map verb parser (`turn_on/turn_off/set_mode` | `on/off`) → cột lịch (`on/off/mode`), `resolve_target_days` ghim thứ ngày đích + `one_shot=True` (recurring → days rỗng, không one-shot; giờ đã qua hôm nay → tự roll sang mai), tạo row qua `_create_schedule_row` dùng chung với POST endpoint, KHÔNG chạm connector/cache. Lỗi validate → bubble "Lỗi hẹn giờ: ..." success=False.
  - AI fallback (câu phức): prompt `ai_parser.py` rule 4 + 3 few-shot schedule, output shape GIỐNG HỆT local parser → cùng đi qua `_create_schedule_from_intent`; thời gian AI trả bị re-validate server-side (regex) nên garbage không crash.

### Sắp xếp thứ tự thiết bị (kéo-thả, đồng bộ theo tài khoản)
- **Status:** ✅ done
- **Backend:** `members.sort_order` (JSON/JSONB, nullable, `deferred`) · `core/household.py` `device_order_of` (đọc + lọc theo `device_query`) / `sanitize_device_order` (khử trùng, bỏ id lạ/ngoài quyền) · `GET`/`PATCH /api/me` · migration `_WANTED_COLUMNS["members"]["sort_order"]` · test `tests/test_device_order.py`.
- **Frontend:** `core/device_order.dart` (`DeviceOrder.apply` + `DeviceOrderSync`) · `HouseholdProfile.sortOrder` · `HouseholdApi.saveDeviceOrder` · `dashboard_tab.dart` (`SliverReorderableList`, `_resolveOrder`, `_pullToRefresh`) · test `test/device_order_test.dart`.
- **Đồng bộ:**
  - Thứ tự ban đầu = `profile.sortOrder` (AuthGate đã gọi `/api/me`). Kéo xuống làm mới gọi lại `fetchMe()` để nhận thứ tự vừa sắp trên máy khác (bỏ qua nếu đang có bản chờ gửi).
  - Kéo-thả → đổi giao diện ngay → `DeviceOrderSync.schedule(ids)`: ghi bản chờ vào SharedPreferences `device_order_pending_v2:<userId>`, hẹn gửi sau **2s** (kéo tiếp thì hủy hẹn cũ, chỉ gửi bản mới nhất); không có 2 request song song.
  - Gửi lỗi → giữ bản chờ, thử lại 5s → 15s → 60s (dừng ở 60s); `fetchDevices` thành công khi đang thử lại → gửi ngay.
  - App vào nền / rời tab Home / màn bị hủy → `flush()` gửi ngay. App bị kill trước khi gửi → lần mở sau `restore()` nạp lại và gửi; **bản chờ thắng thứ tự server** (ý định mới nhất của người dùng).
  - Chuyển tiếp: tài khoản chưa có thứ tự mà máy còn `device_order_v1` cũ → đẩy lên 1 lần rồi xóa key cũ.
  - Bản build chưa bật đăng nhập (`AppConfig.authEnabled` false) → giữ chế độ CỤC BỘ `device_order_v1` như cũ (mọi máy là cùng chủ nhà giả).
  - Hai máy cùng tài khoản sắp gần như đồng thời → bản lưu sau thắng.
- **Key logic:**
  - Kéo bằng **tay cầm riêng** (`dragHandle` = `ReorderableDragStartListener` bọc icon `drag_indicator` ở cuối header thẻ), KHÔNG bọc cả thẻ. ⚠️ Bọc cả thẻ bằng `ReorderableDelayedDragStartListener` gây **xung đột cử chỉ** với nút/switch bên trong → nhấn giữ trúng nút hiện message lỗi; tay cầm riêng loại bỏ xung đột này.
  - `_onReorder` dùng `onReorderItem` (newIndex ĐÃ điều chỉnh cho item bị gỡ) → `removeAt`/`insert` rồi `DeviceOrderSync.schedule([ids])` (chế độ cục bộ: `DeviceOrder.save`). `proxyDecorator` bọc thẻ đang kéo trong `Material` (bo góc + đổ bóng).
  - `fetchDevices` gọi `DeviceOrder.apply(devices, order)`: sắp theo thứ tự đã lưu; thiết bị CHƯA có trong thứ tự (mới thêm) giữ thứ tự backend và đẩy xuống cuối.
  - Card bỏ animation entrance để tránh nhấp nháy khi kéo; key `ValueKey(id)` giữ state card (poll không restart) khi đổi chỗ. Gợi ý "Kéo biểu tượng ⋮⋮ bên phải thẻ để sắp xếp" hiện khi có >1 thiết bị.

### Cửa cuốn mở theo % (hiệu chỉnh thời gian + preset)
- **Status:** ✅ done
- **Backend:** cột `devices.door_config` (JSON text `{open_s, close_s, presets:[{name, percent, dir?}]}`; `dir` `open` mặc định — không gửi thì không lưu — | `close`), `PATCH /api/devices/{id}` (`DoorConfig`/`DoorPreset` pydantic: 3–120s, % 1–99, `dir` Literal, ≤8 preset, chủ nhà). `TuyaConnector.set_mode(id, "1".."99" | "c1".."c99")` → `_go_to_percent(id, %, direction)`. `device_actions` cho cửa nhận cả hai dạng ⇒ dùng được trong lịch/kịch bản. `command_log.action_label`: "Mở tới N%" / "Đóng chừa N%".
- **Frontend:** `screens/door_setup_screen.dart` (bấm giờ đo + sửa tay + preset slider + chọn Mở/Đóng `SegmentedButton`), chip preset + ⚙ trên card cửa (`canSetupDoor` = `profile.canAdmin`), `deviceActionOptions(type, presets: doorPresetsOf(device))` ở form Hẹn giờ/Kịch bản (value `DoorPreset.modeValue`), `deviceActionLabel` → "Mở tới N%" / "Đóng chừa N%", `doorPercentOf(mode)` parse cả `N`/`cN`.
- **Key logic:**
  - Cửa `clkg` KHÔNG báo vị trí ⇒ chạy tới % bằng THỜI GIAN, tuyến tính (`# ponytail` — lệch thì chỉnh %). `plan_door_moves(current, target, open_s, close_s, direction)`: vị trí biết (lệnh open/close cuối đã settle ≥ `max(30s, max(open_s, close_s))`, hoặc % backend vừa đặt mà sau đó không ai gửi lệnh khác) → đi thẳng; không biết → preset MỞ đóng hết (+2s) rồi mở lên, preset ĐÓNG (`cN`) mở hết (+2s) rồi đóng xuống; bước cuối luôn `stop`.
  - `cN` vẫn là MỞ CỬA về an toàn (về mốc có thể mở hết): kịch bản cần xác nhận, kịch bản TỰ ĐỘNG cấm (`auto_unsafe_reason`, `main` `opens_door`, `_opensDoorValue`). App cũ lưu lại door_config làm mất `dir`.
  - Lệnh đầu gửi ngay (endpoint trả đúng/sai), phần còn lại là task nền `_motions[id]`; **mọi lệnh cửa mới hủy task** (không thì `stop` trễ chặn lệnh mới). Interlock `stop` trước open/close giữ nguyên (`_drive`).
  - `_positions[id] = (%, lúc stop)` (bộ nhớ, mất khi restart) → `get_device_state` trả `door_state:"partial"`, `position` khi DP `control == stop` không mới hơn lúc mình stop (+5s lệch đồng hồ). Card hiện "Mở N%".
  - Kịch bản có mode số cho cửa = mở cửa ⇒ cần xác nhận (app) / giọng nói từ chối.

### Kiểm tra lại sau lệnh đóng cửa tự động
- **Status:** ✅ done
- **Backend:** `scheduler.execute_schedule_action` (dùng chung bởi scheduler, kịch bản, AI) — `mode close` + connector có `close_and_verify` → `TuyaConnector.close_and_verify`.
- **Key logic:** sau 10 phút đọc `shadow/properties`: DP `control` có thời điểm ≥ lúc gửi → `close` = xong, khác (người mở/dừng) = **tôn trọng, không đóng đè** (lựa chọn của chủ nhà); DP cũ hơn lúc gửi / offline / Tuya lỗi → gửi lại, tối đa 3 lần cách 10 phút. Task trong bộ nhớ (`_background`, `# ponytail` — restart thì mất). Nút bấm tay không áp. Không cảm biến ⇒ remote RF/vật cản không thấy.

### Bật trong X phút
- **Status:** ✅ done
- **Frontend:** chip "Bật trong..." trên card máy bơm (switch) + máy lọc → 15/30/45/60/90 phút → `dashboard_tab._runFor`.
- **Key logic:** không có endpoint mới — `sendAction(on)` rồi `ScheduleApi.createSchedule(action off, oneShot: true, time = giờ VN (UTC+7, không theo múi giờ máy) của now+X làm tròn LÊN phút, days = thứ của mốc đó)`. Lịch nằm trong DB ⇒ tắt đúng giờ dù app đóng/server restart; hủy bằng cách xóa lịch ở tab Hẹn giờ. Guest không tạo được lịch → snack báo đã bật nhưng không hẹn được giờ tắt.

### ~~Home-screen Shortcut (icon xử lý nhanh)~~
- **Status:** ❌ đã bỏ (app đã nhanh, không cần). Xóa `shortcut_service/handler.dart`, drawables `ic_*`, gói `quick_actions`, MethodChannel trong `MainActivity.kt`. Icon đã ghim trên điện thoại giờ chỉ mở app — tự gỡ.

### Home Screen Widget (App Widget)
- **Status:** ✅ done
- **Backend:** dùng lại `/api/devices`, `/status`, `/mode`, `/test-control`.
- **Frontend:** `core/widget_service.dart` (đẩy dữ liệu + callback nền) · `DeviceApi.fetchDevices` · `SmartHomeWidgetProvider.kt` · `res/layout/smart_home_widget.xml` · `res/xml/smart_home_widget_info.xml` · package `home_widget` · đăng ký receiver/service trong `AndroidManifest.xml`.
- **Key logic:**
  - 3 khe cố định theo loại (`deviceTypeOf` — category trước, rồi tên): p=máy lọc, c=cửa, f=máy cho ăn. Khe không có thiết bị → ẩn (`{slot}_visible`).
  - Dữ liệu đẩy qua `HomeWidget.saveWidgetData` (string), vẽ lại bằng `updateWidget(qualifiedAndroidName: com.example.frontend.SmartHomeWidgetProvider)`.
  - Nút bấm → `HomeWidgetBackgroundIntent` (URI `smarthome://action?type&brand&id` hoặc `smarthome://refresh`) → `widgetBackgroundCallback` (@pragma vm:entry-point) chạy NỀN, gọi DeviceApi rồi `refreshAll()` cập nhật lại. KHÔNG mở app.
  - App đang mở: `dashboard_tab.fetchDevices` thành công → `WidgetService.refreshAll()` đồng bộ widget.
  - App ĐÓNG: `WidgetRefreshWorker` (WorkManager, 15 phút, cần mạng) bắn `smarthome://refresh` → `refreshAll()` ở isolate nền (chỉ đọc). Trước đây widget chỉ cập nhật khi mở app/bấm ↻.
  - ⚠️ Giới hạn: chỉ hiện 1 thiết bị/loại (nếu có 2 máy lọc chỉ hiện 1). Trạng thái phụ thuộc backend (Render free có thể ngủ → "Không rõ").

### Automation engine
- **Status:** 📋 planned (đóng băng)
- **Backend:** `automation_engine.py` — không được import trong `main.py`.
- **Key logic:** chưa kích hoạt; tính năng Hẹn giờ dùng `services/scheduler.py` riêng (persist DB) thay vì engine này (rule in-memory).

### Đăng nhập (Supabase Auth) + AuthGate
- **Status:** 🚧 code xong, chưa bật production (chờ tạo project Supabase và build APK kèm khóa)
- **Backend:** `core/auth.py` (`issue_app_token`, chấp nhận app-token trong `get_current_user`; `_decode_supabase_token` verify ES256 qua JWKS của `SUPABASE_URL` hoặc HS256 qua `SUPABASE_JWT_SECRET`) · `POST /api/auth/app-token`
- **⚠️ Project Supabase của nhà ký token bằng ES256** (Settings → JWT Keys). App dùng **Publishable key** `sb_publishable_...` (thay "anon key" cũ) cho `--dart-define=SUPABASE_ANON_KEY`.
- **Frontend:** `core/auth_service.dart` · `screens/auth_gate.dart` · `screens/login_screen.dart` · `screens/pending_screen.dart` (+ `OfflineScreen`) · header gắn ở `device_api`/`schedule_api`/`ai_assistant_tab`/`dashboard_tab` · `main.dart` init Supabase trước `runApp` · test `test/auth_service_test.dart`, `test/widget_test.dart`
- **Key logic:**
  - **⚠️ Isolate nền là đường hỏng ÂM THẦM của phase này.** `widgetBackgroundCallback` (`@pragma('vm:entry-point')`) chạy ở **isolate riêng**, nơi `Supabase.instance` chưa từng được khởi tạo ⇒ không lấy được access token ⇒ Home Widget hiện "Không rõ" và nút bấm **không làm gì, không báo lỗi, không crash**. Ba cách sai đã loại: (a) init Supabase trong isolate → hai isolate refresh song song, mà Supabase **xoay vòng refresh token** ⇒ isolate này vô hiệu hóa token của isolate kia, cả nhà bị đăng xuất ngẫu nhiên; (b) cache access token 1 giờ → hỏng mỗi khi bấm widget sau 1 giờ, tức hầu như luôn; (c) bỏ qua → mất 2 tính năng đầu bảng. **Giải:** `POST /api/auth/app-token` cấp JWT dài hạn do backend ký (`iss="smarthome-app"`), lưu SharedPreferences — đọc được ở mọi isolate. Thu hồi = đổi `APP_TOKEN_SECRET`.
  - **⚠️ Token cấp lúc xác thực TẮT:** khi đó mọi request là chủ nhà giả (`DEV_USER_ID` + email `ADMIN_EMAILS`), nên app-token xin được cũng mang danh tính đó, sống 10 năm, ký cùng secret. Sau khi bật, `get_current_user` **từ chối app-token có `sub == DEV_USER_ID`** (401) — nếu không, widget của người pending/bị chặn (không xin được token mới để ghi đè) vẫn có toàn quyền chủ nhà. `refreshAppToken()` gặp 401/403 thì xóa token cũ. Bật xác thực KHÔNG cần đổi `APP_TOKEN_SECRET`.
  - Lifespan log `❌` khi xác thực BẬT mà thiếu secret ký app-token (project ES256 không có `SUPABASE_JWT_SECRET` để fallback ⇒ `APP_TOKEN_SECRET` là bắt buộc).
  - `accessToken()` thử Supabase trước (tự refresh khi hết hạn), rồi rơi xuống app-token. Cờ `_supabaseReady` là static của isolate nên ở isolate nền nó false và Supabase bị bỏ qua thay vì ném lỗi.
  - **`headers()` NÉM `NotAuthenticatedException`** thay vì im lặng bỏ header. Hành vi cũ khiến server trả 401 và UI báo "Mất kết nối máy chủ" — sai chẩn đoán, sai cách phục hồi.
  - **Mở app nhanh (cache-first)**: có hồ sơ cache (`StartupCache`, cùng user, `active`) ⇒ vào `ready` ngay, `/api/me` làm mới ở nền (401 → đăng xuất, hết active → màn chờ, lỗi mạng → ở lại app). Dashboard hiện danh sách thiết bị/kịch bản lần trước rồi thay bằng dữ liệu mạng (tải song song, không còn ping `/health` riêng). Cache xóa khi đăng xuất/401. Trạng thái sống không bao giờ lấy từ cache.
  - **`AuthGate` 5 trạng thái** `loading | signedOut | pending | offline | ready`. `loading` tồn tại vì thiếu nó thì cold start **nháy màn đăng nhập** trong lúc session đã lưu chưa resolve xong. `offline` tồn tại vì rớt mạng **khác** hết phiên — đăng xuất người dùng chỉ vì Render đang ngủ là bắt gõ lại mật khẩu vô cớ. `dispose()` cancel `StreamSubscription` (thiếu là setState trên widget đã chết).
  - **401 ≠ 403.** 401 = phiên chết → đăng xuất. 403 = "chờ chủ nhà duyệt" hoặc "ngoài khu được cấp" → hiện thông báo, **không** đăng xuất.
  - **Chuyển tiếp an toàn:** `AppConfig.authEnabled` false khi chưa truyền khóa (`--dart-define-from-file=supabase.json`, file gitignore, mẫu `frontend/supabase.example.json`) ⇒ AuthGate vào thẳng app với `HouseholdProfile.openHouse`, khớp backend đang để xác thực TẮT. Không có nhánh này thì bản build thiếu khóa **kẹt ở màn login vĩnh viễn**.
  - **Mọi call site đều phải có header.** `dashboard_tab.fetchDevices` trước đây gọi `http.get` thẳng — call site duy nhất thiếu token; bật xác thực lên là dashboard trống trơn trong khi mọi thứ khác vẫn chạy. Nay đi qua `DeviceApi`.
  - anon key nằm trong APK nên **không phải bí mật**; an toàn đến từ RLS deny-all trên mọi bảng.
  - Giữ luồng **đăng ký** ở `login_screen`: ăn khớp cơ chế chờ-duyệt ở backend. Bỏ nó thì chủ nhà phải tự tạo tài khoản và đặt lại mật khẩu cho từng người trong dashboard Supabase.

### Khu vực + thành viên + phân quyền theo khu
- **Status:** 🚧 backend xong, chưa có UI (Phase 2-3 mới làm màn hình đăng nhập/quản trị)
- **Backend:** `core/household.py` · `core/auth.py` · `models/member.py`, `models/zone.py` · `devices.zone_id`, `schedules.created_by` · `main.py` `/api/me`, `/api/zones`, `/api/members`, `PATCH /api/devices/{id}` + rescope toàn bộ endpoint cũ · test `tests/test_household_scope.py`
- **Frontend:** `core/household_api.dart` (Zone/Member model + CRUD) · `screens/admin_screen.dart` (2 tab) · lối vào ở menu tài khoản trên `dashboard_tab.dart`, chỉ hiện khi `can_admin` · test `test/admin_screen_test.dart`
- **Key logic:**
  - **Mô hình:** thiết bị thuộc **khu vực**, thành viên được cấp quyền theo **khu**. Không phải `devices.user_id` sở hữu phẳng — mô hình đó không chia sẻ được thiết bị, mà cả nhà vốn dùng chung cửa cuốn và máy lọc khí.
  - **Không có bảng `homes`.** Một cột luôn bằng 1 trên mọi bảng là trả giá ngay để dùng sau nhiều năm. Điều làm "nhiều nhà" rẻ về sau là dồn hết scoping vào `core/household.py`: lúc cần chỉ thêm cột `home_id` + sửa 2 hàm, không đụng endpoint nào.
  - **Ma trận quyền** (một cơ chế duy nhất): `owner` quản trị được tất cả · `adult` thấy mọi khu, không quản trị · `kid` chỉ khu được cấp, tạo được lịch, chỉ sửa lịch của chính mình · `guest` chỉ khu được cấp, không tạo lịch · `pending`/`blocked` bị 403 mọi nơi trừ `/api/me`.
  - **Cấp theo KHU chứ không theo từng thiết bị:** per-device là O(thành viên × thiết bị) hàng phải bảo trì mỗi lần mua thêm ổ cắm; per-zone thì thiết bị mới **thừa hưởng** quyền từ phòng.
  - **`zone_id IS NULL` = "hộp thư đến"**: thiết bị vừa import chưa gán phòng, chỉ owner/adult thấy. Rơi ra **miễn phí** từ `INNER JOIN` trong `device_query` — không có case đặc biệt nào.
  - **403 chứ không 404** khi thiết bị có trong nhà nhưng ngoài khu của mình — trong nhà không cần giấu nhau việc thiết bị đó tồn tại.
  - Vai và grant đọc từ DB **mỗi request** ⇒ duyệt / đổi vai / chặn có hiệu lực ngay ở request kế tiếp, không bắt đăng nhập lại (khác hẳn nhét role vào JWT).
  - Quyền **không bao giờ xuất hiện trong thân endpoint** — endpoint chỉ gọi `device_query` / `require_device_access` / `require_owner` / `require_schedule_write`.
  - **Người lạ đăng nhập lần đầu** → `guest`/`pending`, 0 grant: đăng nhập được, `/api/me` được, mọi thứ khác 403 "Đang chờ chủ nhà phê duyệt". Email trong `ADMIN_EMAILS` **luôn** được nâng lên `owner`/`active`, kể cả khi hàng trong DB đã bị hạ vai — cứu hộ để chủ nhà không tự khóa mình khỏi nhà mình.
  - **Lịch hẹn là của CẢ NHÀ**: `schedule_query` lọc theo THIẾT BỊ (ai thấy thiết bị thì thấy lịch của nó), không theo `created_by`. Cột `created_by` chỉ dùng để chặn kid sửa lịch bố mẹ đặt.
  - **Chặn tự khóa mình ở tầng API** (không chỉ UI — app bản cũ hoặc request gõ tay vẫn đi thẳng vào): không tự hạ vai, không tự chặn mình, không hạ vai/chặn `owner` cuối cùng.
  - **Hai bug sẵn có sửa cùng lúc:** `DELETE /api/devices/{id}` giờ xóa luôn lịch của thiết bị (trước đây lịch mồ côi vẫn được scheduler bắn vào thiết bị không tồn tại, mỗi ngày, mãi mãi); `POST /api/devices` idempotent (id trùng = "đã có trong nhà").
  - **UI quản trị (Phase 3):** tab **Thành viên** ghim người chờ duyệt lên đầu — đó là việc cần làm, không phải danh sách để cuộn tìm; **ẩn ô tick khu với owner/adult** vì hai vai này thấy mọi khu theo luật vai, tick vào chẳng đổi gì mà lại khiến chủ nhà tưởng mình cấp thiếu. Tab **Khu vực** ghim pseudo-zone "Chưa phân khu" ở CUỐI và mặc định mở: thiết bị mới import rơi vào `zone_id NULL`, không hiện ở đâu thì chủ nhà không biết chúng tồn tại.
  - **Menu tài khoản LUÔN hiện**, kể cả khi chưa bật đăng nhập: chủ nhà cần vào Quản trị **chia phòng trước** rồi mới bật xác thực — ngược lại thì lúc duyệt trẻ em không có khu nào để cấp.
  - Chốt *"không hạ vai chủ nhà cuối cùng"* trong `update_member` hiện **không chạm tới được**: người thao tác bắt buộc đã là owner/active nên hạ vai owner khác thì luôn còn ≥2 owner, còn tự hạ vai đã bị chốt "chính mình" bắt trước. Giữ làm backstop; test ghim **bất biến** "nhà không bao giờ mất chủ" chứ không ghim nhánh code đó.
  - ⚠️ **Xác thực TỰ SUY** — xem section "Cấu hình & bảo mật (env)".

### Lưu dữ liệu bền (Postgres/Supabase)
- **Status:** 🚧 code xong, chưa bật trên production (chờ đặt `DATABASE_URL` trên Render — bước 4 của `backend/docs/SUPABASE_SETUP.md`)
- **Backend:** `core/database.py` · `docs/supabase_schema.sql` · `docs/SUPABASE_SETUP.md` · `tests/test_database_schema.py`
- **Frontend:** không đổi gì — app không cần build lại.
- **Key logic:**
  - **Vấn đề:** ổ đĩa Render free là ephemeral; container dựng lại mỗi lần deploy nên `backend/smarthome.db` (đang bị track trong git) bị ghi đè bằng bản chụp trong repo ⇒ **mọi lịch hẹn người dùng tạo đều mất sau mỗi lần deploy**. Postgres nằm ngoài container nên không bị.
  - `DATABASE_URL` quyết định DB. Không đặt → fallback SQLite y như cũ (dev offline không đổi gì). `normalize_database_url` đổi `postgres://` → `postgresql://` (SQLAlchemy 2.x chỉ nhận dạng sau; thiếu bước này thì lỗi mơ hồ `NoSuchModuleError`).
  - `normalize_database_url` / `async_database_url` / `async_connect_args` / `make_async_engine` tách thành hàm thuần để test được **mà không phải reload module** — reload tạo `Base` mới, models đã nằm trong `sys.modules` nên không đăng ký lại ⇒ `create_all` không tạo gì.
  - **Async (SQLAlchemy 2.0)**: driver `asyncpg` (prod) / `aiosqlite` (dev), `AsyncSession` ở MỌI nơi (request, /ws, scheduler, worker). Luật dùng session + bẫy rollback-expire / populate_existing / cột deferred: xem mục "DB ASYNC" trong `CLAUDE.md`. Test riêng: `tests/test_async_db.py` (không giữ kết nối khi chờ cloud, không rò kết nối kể cả request 4xx, trợ lý chạy song song, DB rớt → 503, ghi lịch sử lỗi không làm hỏng lệnh).
  - Pool Postgres: `pool_pre_ping` (Render ngủ → kết nối chết) + `pool_recycle=1800` (Supabase pooler cắt kết nối cũ) + `pool_timeout=10` (pool cạn → 503 sau 10s, không treo 30s). Session pooler (5432) dùng prepared statement bình thường; transaction pooler (6543) tự tắt.
  - `init_db()` theo thứ tự: `create_all` → `run_startup_migrations` → `verify_schema` → `enable_rls` → `seed_defaults`. **verify phải TRƯỚC seed**: ngược lại thì schema lệch làm seed ném `OperationalError` thô, che mất thông báo nói rõ thiếu cột nào.
  - `run_startup_migrations` chạy cho **cả hai dialect**; DDL tách riêng vì Boolean của SQLite là `INTEGER` còn Postgres là `BOOLEAN` — dùng chung một DDL sẽ lỗi trên Postgres.
  - `verify_schema()` raise kèm tên bảng/cột thiếu → `lifespan` bắt → boot degraded, `/health` trả `db:false`. Không có nó thì schema lệch chỉ lộ ra ở request 500 đầu tiên.
  - `enable_rls()` bật RLS trên Postgres nhưng **không viết policy**: Supabase grant sẵn quyền cho role `anon`/`authenticated` mà anon key nằm ngay trong APK; bật RLS không policy = deny-all, còn backend nối bằng role `postgres` nên bỏ qua RLS và vẫn chạy.
  - `seed_defaults()` nạp 3 thiết bị nếu bảng `devices` rỗng, **giữ NGUYÊN id** (slot Home Widget lưu theo `brand`+`id`, đổi id là hỏng mà không báo lỗi). Chỉ chạy khi rỗng ⇒ không ghi đè tên người dùng đã sửa hay thiết bị đã xóa.
  - ⚠️ Bẫy kết nối: phải dùng chuỗi **Session pooler** của Supabase (IPv4, port 5432). Direct connection chỉ có IPv6 mà Render free không hỗ trợ → `Network is unreachable`.
  - Phase 1a **chỉ đổi chỗ lưu**. Chưa có đăng nhập, chưa có phân quyền, chưa có bảng thành viên/khu vực.

### Cấu hình & bảo mật (env)
- **Status:** ✅ done
- **Backend:** `load_dotenv()` đầu `main.py` · `backend/.env` (thật, gitignore) · `backend/.env.example` (mẫu).
- **Key logic:** `VESYNC_EMAIL/PASSWORD` (main.py), `TUYA_ACCESS_ID/KEY/API_ENDPOINT` (tuya_connector + rojeco_connector dùng chung), `OPENROUTER_API_KEY` (ai_parser), `DATABASE_URL` (core/database.py), `SUPABASE_URL` (verify ES256 qua JWKS) / `SUPABASE_JWT_SECRET` (HS256 cũ) + `ADMIN_EMAILS` + `APP_TOKEN_SECRET` + `AUTH_DISABLED` (core/auth.py).
  - ⚠️ **Xác thực TỰ SUY, không mặc định bật.** `AUTH_DISABLED` không đặt ⇒ suy từ `SUPABASE_JWT_SECRET`: thiếu secret thì backend **không verify nổi token**, bật xác thực chỉ làm mọi request 401 và app cả nhà chết. Mà service Render được tạo tay trên dashboard nên **KHÔNG đọc `render.yaml`** — quên set biến là đủ gây sự cố thật. Có secret ⇒ tự bật. Đặt `AUTH_DISABLED=0` tường minh để ép bật kể cả khi thiếu secret (fail closed). Lifespan log to trạng thái mỗi lần boot: `🔒 Xác thực BẬT` / `🔓 Xác thực TẮT`.
  - `ADMIN_EMAILS` (phân tách dấu phẩy) là **cứu hộ cấp env**: các email này luôn thành `owner`/`active` mỗi lần đăng nhập, kể cả khi vai trong DB bị hạ. Trên Render set qua Dashboard > Environment. Lifespan bọc try/except từng connector — 1 hãng lỗi không sập app; Tuya/Rojeco `connect()` chạy `asyncio.to_thread` và chỉ set `is_connected` khi token response `success`.

---

## Bảng trạng thái Database

| Table | Status | Ghi chú |
|---|---|---|
| devices (`DeviceModel`) | ✅ | id (PK = id hãng), name, brand, is_active, **zone_id** (FK zones, ON DELETE SET NULL, NULL = "hộp thư đến"), **category** (`purifier`\|`curtain`\|`feeder`\|`switch`, NULL = suy từ tên; PATCH validate → 400). `seed_defaults()` nạp 3 thiết bị (kèm category) khi bảng rỗng, giữ nguyên id. |
| zones (`ZoneModel`) | ✅ | id, name, sort_order. `seed_defaults()` tạo khu 'Nhà' khi bảng rỗng và gán thiết bị chưa phân khu vào đó. |
| members (`MemberModel`) | ✅ | user_id (PK, = auth.users.id dạng text), email, display_name, role (owner\|adult\|kid\|guest), status (pending\|active\|blocked). |
| member_zone_access (`MemberZoneAccessModel`) | ✅ | (user_id, zone_id) PK ghép. Grant CHỈ cho kid/guest — owner/adult thấy mọi khu theo luật vai nên không có hàng nào ở đây. |
| floor_plans (`FloorPlanModel`) | ✅ | 1 hàng id=1: `layout` JSON text `{rooms, doors, devices}` (mét), `updated_by`, `updated_at_ms`. Bảng mới do `create_all` tạo (không ALTER); RLS bật qua `_REQUIRED_SCHEMA`. Không có hàng = bố cục mặc định. |
| schedule_runs (`ScheduleRunModel`) | ✅ code, chưa lên prod | 1 hàng / lần đến hạn: schedule_id (không FK), part start\|end, occurrence `YYYY-MM-DDTHH:MM` (UNIQUE cùng schedule_id+part), due_at_ms, label, device_id, brand (từ DB), action đã chuẩn hóa, status, attempts, worker_id, claimed/updated_at_ms, detail. `create_all` tạo; RLS qua `_REQUIRED_SCHEMA`. |
| scheduler_heartbeats (`SchedulerHeartbeatModel`) | ✅ code, chưa lên prod | worker_id (PK, duy nhất theo tiến trình), role api\|worker, host, pid, state running\|standby\|stopped, started_at_ms, last_seen_ms, detail (`v=<commit>`). |
| schedules (`ScheduleModel`) | ✅ | id, name, brand, device_id, action_type, action_value, time, days, enabled, last_fired_date + end_time, end_action_type, end_action_value, last_end_fired_date, one_shot, **created_by** (lịch khoảng/one-shot; cột mới qua `run_startup_migrations`, chạy được trên cả SQLite lẫn Postgres). |

**Nơi lưu:** `DATABASE_URL` → Postgres (Supabase); không đặt → SQLite `backend/smarthome.db`.
⚠️ Còn chạy SQLite trên Render thì **lịch hẹn mất mỗi lần redeploy** (ổ đĩa ephemeral + file DB bị track trong git). Log lúc boot nói rõ đang dùng loại nào và cảnh báo nếu là SQLite. Cách khắc phục: `backend/docs/SUPABASE_SETUP.md`.
