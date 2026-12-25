# Callflows — Luồng hoạt động chính

> Cập nhật qua `/sync-docs`. Mô tả chuỗi UI → service → backend → connector → thiết bị → response.

## 1. Cửa cuốn chạy tới % (preset)

```
dashboard_tab: chip preset "Mở nửa 50%" → _sendMode → DeviceApi.sendMode(brand, id, "50")
  → GET /api/test-control/tuya/{id}/mode?mode=50 (lịch/kịch bản: execute_schedule_action → set_mode)
  → TuyaConnector.set_mode: _is_switch==False, "50" khớp (c?)(1..99)  ("c20" = đóng chừa 20%)
      → _cancel_motion(id)                         # hủy lần chạy-tới-% trước, nếu còn
      → _go_to_percent(id, 50, "open"|"close"): _load_door_config (DB) — None → last_error "Cửa chưa hiệu chỉnh..." → False
          → _known_position(travel=max(open_s,close_s)): DP control settle ≥max(30s,travel) → 0/100 | _positions | None
          → plan_door_moves → vd [("open", 12s), ("stop", 0)]
            None: MỞ → [close hết, open X%, stop]; ĐÓNG → [open hết, close (100-X)%, stop]
          → _drive(lệnh đầu) (stop interlock + control)  → trả True cho người bấm
          → task nền _run_moves: sleep → _drive(stop) → _positions[id] = (50, now)
  ← status sau đó: door_state "partial", position 50 → card "Mở 50%"
```

**Đóng cửa tự động có kiểm tra** (lịch / kịch bản / giọng nói):
```
execute_schedule_action(mode close) → connector.close_and_verify(id)
  → set_mode(close) + task _verify_closed(sent_at):
      ×(tối đa 3 lần gửi lại) sleep 10 phút → _door_shadow
        ├─ DP control mới hơn sent_at & == close → xong
        ├─ DP control mới hơn sent_at & != close → có người mở/dừng → KHÔNG đóng đè
        └─ DP cũ hơn sent_at / offline / lỗi    → set_mode(close) lại, sent_at = now
```

**Bật trong X phút** (client, không endpoint mới):
```
dashboard_tab "Bật trong..." → _pickRunFor → _runFor(30)
  → DeviceApi.sendAction(on)
  → ScheduleApi.createSchedule(off, one_shot, time = (UTC+7 now + 30') làm tròn lên phút, days = thứ đó)
  → scheduler bắn lệnh tắt đúng giờ, one_shot tự disable
```

## 1b. Home Screen Widget (App Widget)

**Đẩy trạng thái lên widget (app đang mở hoặc khởi động):**
```
dashboard fetchDevices() thành công   (WidgetService.init() trong main() CHỈ đăng ký callback nền —
                                       không refreshAll nữa, tránh đọc trạng thái 2 lần mỗi lần mở app)
  → WidgetService.refreshAll(): DeviceApi.fetchDevices → phân loại khe (p/c/f)
       → mỗi khe: DeviceApi.fetchStatus → nhãn trạng thái → HomeWidget.saveWidgetData
  → HomeWidget.updateWidget(qualifiedAndroidName: ...SmartHomeWidgetProvider)
    → SmartHomeWidgetProvider.onUpdate đọc SharedPreferences → RemoteViews (ẩn khe {slot}_visible=0)
```

**Bấm nút trên widget (chạy nền, KHÔNG mở app):**
```
Nút widget (PendingIntent = HomeWidgetBackgroundIntent, URI smarthome://action?type&brand&id | smarthome://refresh)
  → HomeWidgetBackgroundReceiver → HomeWidgetBackgroundService (isolate nền)
    → widgetBackgroundCallback(uri) → WidgetService.handleUri
      ├─ action: _performAction (purifierCycle/doorToggle/feederFeed) qua DeviceApi
      └─ refresh: bỏ qua action
    → refreshAll() cập nhật lại widget
```

## 2. Lệnh giọng nói (AI parse)

```
ai_assistant_tab.dart (speech-to-text) → POST /api/ai/parse {text}
  → main.py: firewall device_keywords + "hẹn"/"lịch" (không có từ khóa → trả rỗng, bỏ qua AI)
  → câu đơn: parse_command_locally(text, devices)
  → câu phức (và/rồi/với/nhưng) hoặc local rỗng: parse_command_with_ai (OpenRouter)
  → execute_single_action cho mỗi action (asyncio.gather song song)
       ├─ intent == "schedule" → _create_schedule_from_intent (xem 2b, KHÔNG gọi connector)
       └─ còn lại: nhận cả action = on|off (AI) LẪN turn_on|turn_off (local parser)
            connector.turn_on/turn_off/set_mode theo brand → _cache_invalidate(brand, id)
  → trả {ai_understood, execution_results:[{device_name, action, success}]}
```

## 2b. Giọng nói TẠO lịch hẹn ("hẹn 16 giờ 30 bật quạt lọc mức cao")

```
parse_command_locally (local_parser.py)
  → extract_schedule_times(text) (vn_time_parser.py)
       ├─ None (không có giờ) → _extract_device_actions(text) → thi hành NGAY (đường cũ)
       └─ có giờ → CHỈ trả intent schedule (không bao giờ thi hành ngay):
            _extract_device_actions(cleaned_text)   # cụm giờ/buổi/ngày đã bị cắt
            ├─ rỗng → [] (AI fallback thử, prompt có few-shot schedule cùng shape)
            └─ khoảng "từ X đến Y": head/tail 2 hành động (tail thiếu thiết bị → ghép _BRAND_HINT);
                 1 hành động → end mặc định turn_off (cửa open→close; cửa close/stop → lịch đơn)
  → execute_single_action thấy intent == "schedule"
    → _create_schedule_from_intent (main.py):
         verb → cột lịch (turn_on/on→on, turn_off/off→off, set_mode→mode+value)
         resolve_target_days(time, day_offset, recurring, now VN)
           ├─ "mỗi ngày" → days rỗng, one_shot=False
           └─ còn lại → days = thứ ngày đích, one_shot=True (giờ đã qua hôm nay → roll sang mai)
         _create_schedule_row (validate + INSERT, dùng chung POST /api/schedules)
    → bubble "Đã hẹn [ngày mai ]16:30 • Chế độ 3" / "Đã hẹn 16:30→17:30 • ..., kết thúc: Tắt"
       (lỗi validate → "Lỗi hẹn giờ: ..." success=False; KHÔNG chạm connector/cache)
  → lịch hiện trong tab Hẹn giờ; scheduler_loop kích hoạt như lịch thường (one-shot tự tắt sau khi chạy)
```

## 3. Điều khiển trực tiếp từ Dashboard

```
dashboard_tab.dart (nút mode / switch bật-tắt)
  ├─ chặn double-tap: _sending==true → bỏ qua; tô sáng ngay nút vừa bấm (_pendingMode, lạc quan)
  → DeviceApi.sendAction/sendMode (GET /api/test-control/{brand}/{id}?action=  hoặc  /mode?mode=)
  → main.py → device_manager.get_connector(brand) → turn_on/turn_off/set_mode (trả bool)
       ├─ ok==false → trả {status:"error"} (KHÔNG còn luôn "success")
       └─ invalidate cache trạng thái (brand,id)
  → connector gọi cloud của hãng qua asyncio.to_thread (Tuya/Rojeco đồng bộ → không block event loop)
  ← DeviceApi._error(): null nếu body['status']=='success', ngược lại message (lý do thật)
  → _refreshAfterCommand: poll lại nhiều nhịp (~0.7/1.3/2/3s) với fresh=true (bỏ cache),
       dừng sớm khi trạng thái thật KHỚP mode vừa bấm
```
Ghi chú quan trọng — reconcile theo GIÁ TRỊ:
- `_pendingMode` (mode vừa bấm) chỉ bị xóa khi `_currentModeValue(status thật) == _pendingMode`
  (cloud xác nhận) HOẶC quá hạn `_pendingSince` (~10s). Nếu chưa khớp → GIỮ tô sáng lạc quan,
  tránh highlight nhảy về mode cũ khi cloud chưa kịp propagate.
- Nút cửa (Mở/Dừng/Đóng) KHÔNG bị khóa — luôn bấm được; nút đang hoạt động được tô sáng
  theo `door_state`/`_pendingMode` (backend tự chèn `stop` trước khi đảo chiều nên an toàn).

## 4. Đọc trạng thái thiết bị

```
dashboard_tab.dart / widget_service.dart → DeviceApi.fetchStatus(brand, id)
  → GET /api/devices/{brand}/{id}/status  (thêm ?fresh=1 để bỏ qua cache)
       ├─ (không fresh) cache còn hạn (<3s) → trả ngay {..., cached:true, read_at_ms của lần đọc đó}
       └─ _read_and_publish: connector.get_device_state → cache_set(read_at_ms) → observe_state (VeSync)
                             → realtime.notify_state (phát /ws nếu ĐỔI) → trả về
  → trả {status: success, data: {status, door_state/position | mode/speed}, read_at_ms}
```
Ghi chú: card máy lọc & cửa tự động poll `Timer.periodic(6s)` — CHỈ khi /ws KHÔNG live (xem §12) VÀ `pollingEnabled`
(tab Home hiển thị theo `DashboardTab.isVisible` từ IndexedStack VÀ app foreground theo
`WidgetsBindingObserver`); tab ẩn/app nền → `_setPolling(false)` dừng timer, hiển thị lại →
refresh ngay + poll tiếp (`didUpdateWidget`). Mỗi lần có data → `onStatusChanged` báo ON/OFF
thật về parent để header đếm "Đang bật" đúng.

Cách connector suy trạng thái (đều đọc cloud THẬT, không dùng lịch sử lệnh app):
- VeSync: `purifier.update()` → đọc `device_status`/`mode`/`fan_level` (trạng thái vật lý thật).
- Tuya cửa: đọc DP status từ cloud → ưu tiên **vị trí thật** (`_POSITION_DPS`) → **tình trạng thật**
  (`_WORK_STATE_DPS`) → chỉ fallback DP `control` (lệnh cuối, có thể kẹt) khi không có 2 nguồn trên;
  không nhận ra DP → `unknown` + log `[Tuya Door] ⚠️`.

Tuya lỗi (gói hết hạn, quota, sai id) → connector đặt `last_error` → status trả `{status:"offline", error}`,
lệnh trả `{status:"error", message: last_error}` → app hiện nguyên văn `Tuya <code>: <msg>`.

## 5. Hẹn giờ thiết bị (scheduler server-side)

**Tạo/sửa lịch từ app:**
```
schedule_tab.dart (FAB ＋ / tap card) → _ScheduleForm (bottom sheet)
  chọn thiết bị (dropdown từ /api/devices) → loại lịch (SegmentedButton "Một mốc" | "Khoảng")
  → hành động theo loại thiết bị (device_type.dart) → giờ (TimePicker)
  → [Khoảng] giờ kết thúc + hành động kết thúc (end == start chặn snackbar;
       end < start = qua đêm, hiện ghi chú "Kết thúc vào ngày hôm sau")
  → ngày lặp (FilterChip T2..CN → CSV 0-6) → tên tùy chọn
  → ScheduleApi.createSchedule / updateSchedule (POST | PATCH /api/schedules, JSON body;
       edit chuyển Khoảng → Một mốc gửi end_time: null TƯỜNG MINH để xóa khoảng)
    → main.py _create_schedule_row / PATCH validate merged (_validate_schedule_fields:
         action_type, HH:MM, days CSV, bộ end cùng luật, chặn end == start)
    → INSERT/UPDATE bảng schedules; PATCH đổi time/end_time/bật enabled → reset fired-date tương ứng
```

**Vòng lặp kích hoạt** — CÙNG bộ máy `ScheduleEngine` ở 2 nơi:
```
API (Render):  main.py lifespan → init_db() → register_default_connectors
                 → CHỈ KHI db_ready VÀ SCHEDULER_ENABLED != 0:
                   create_task(scheduler_loop(invalidate_cache=_cache_invalidate, mode=on|auto))
Worker (nhà):  python -m worker → nạp .env → WorkerConfig → engine DB riêng
                 → wait_for_db (SELECT 1 + verify_schema 5 bảng, backoff 5→60s)
                 → register_default_connectors → ScheduleEngine(role=worker, use_db_clock)
                 → run_forever (SIGTERM/Ctrl+C: xong tick rồi mark_stopped)

ScheduleEngine.tick (mỗi 30s):
  now = giờ DB (worker/Postgres) | giờ máy (API), TZ Asia/Ho_Chi_Minh
  [auto] có nhịp tim worker running < 90s → ghi nhịp tim "standby", DỪNG tick
  _recover: schedule_runs claimed/sending kẹt > 90s, retry > 30s
     → lịch còn muốn (tồn tại, cùng giờ/thiết bị/hành động) + trong cửa sổ + RETRY_POLICIES
         ? CAS giành lại (status, updated_at_ms) → _execute
         : abandoned/failed (+ lịch sử success=false nếu kết quả chưa từng được ghi)
  duyệt schedules enabled==True (ảnh chụp _Snap):
    start ĐẾN GIỜ: weekday ∈ days (rỗng = mọi ngày) VÀ 0 <= now - time < 120s VÀ last_fired_date != hôm nay
    end ĐẾN GIỜ:   có end_time VÀ weekday ∈ _end_days (qua đêm +1) VÀ 0 <= now - end_time < 120s
                   VÀ last_end_fired_date != hôm nay
    one_shot lỡ trọn cửa sổ mốc cuối → UPDATE có điều kiện enabled=False + log
    mỗi mốc đến giờ → claim():
         UPDATE schedules SET fired-date=hôm nay [, enabled=False nếu one_shot mốc cuối]
           WHERE id AND enabled AND fired-date != hôm nay AND (time, days, end_time, one_shot,
                 device_id, action) = ảnh chụp          # rowcount != 1 → tiến trình khác thắng
         + INSERT schedule_runs(status=claimed) UNIQUE(schedule_id, part, occurrence)  → COMMIT
      → _execute: scheduler_target_device (còn trong nhà?) → normalize_action(device, …)
           lỗi → rejected + lịch sử thất bại, KHÔNG gửi
         → UPDATE status=sending, attempts+1 (COMMIT trước khi gửi; ghi lỗi = không gửi)
         → _fire: wait_for(execute_schedule_action(brand TỪ DB, …), 60s)
              → connector turn_on/turn_off/set_mode → invalidate_cache (API)
              → command_log.record(source=schedule) → realtime.notify_command (worker: no-op)
         → success | retry (theo loại, còn lượt+cửa sổ) | failed
  _housekeeping (mỗi giờ) → nhịp tim "running"
```
Ghi chú: Render được UptimeRobot ping /health giữ thức; worker tại nhà loại bỏ phụ thuộc này.
`/api/schedules/{id}/run` chạy ngay để test (không đổi fired-date, không tạo schedule_runs;
`?part=end` chạy hành động kết thúc). Start xử lý trước end trong cùng tick. Restart giữa
khoảng: end vẫn bắn độc lập. Restart tiến trình: quyết định chống trùng nằm trong DB → không
gửi lặp. Lệnh của worker không phát /ws — app thấy qua watcher 15s/poll.

## 4b. Khởi động app (cache-first, tải song song)

```
dashboard_tab.dart _bootstrap() (initState)
  ├─ _restoreFromCache()  (song song)  StartupCache.loadDevices/loadScenes(profile.userId)
  │     có cache & mạng chưa về → hiện NGAY danh sách lần trước (isLoading=false)
  │     ⇒ thẻ dựng ngay và tự đọc trạng thái THẬT (trạng thái sống KHÔNG cache)
  ├─ Timer 3s: mạng chưa về → isWaking=true → "Đang đánh thức máy chủ..."
  │     (spinner khi chưa có gì; băng mỏng trên danh sách khi đang hiện cache)
  └─ fetchDevices(initial: true)
        (GET /api/devices [timeout 35s — sống qua cold start Render], GET /api/scenes).wait   # SONG SONG
        → ok: _hasNetworkData=true (cache không ghi đè nữa), lưu StartupCache, setState
        → lỗi: _handleOffline → băng đỏ, thử lại 5s (vẫn thấy danh sách cache)
Không còn GET /health riêng: request tải thiết bị tự đánh thức server.
Mọi request API lúc mở app dùng ApiHttp.client (http.Client dùng chung, keep-alive) — không bắt tay TLS lại mỗi lần.
```

## 4c. Sắp xếp thứ tự thiết bị (kéo-thả, đồng bộ theo tài khoản)

```
Tải danh sách:
  AuthGate GET /api/me → profile.sortOrder        # backend: device_order_of = members.sort_order ∩ device_query
  fetchDevices → _resolveOrder()
       lần đầu: DeviceOrderSync.restore()   (bản chờ 'device_order_pending_v2:<uid>' từ phiên trước → flush)
                tài khoản chưa có thứ tự + còn 'device_order_v1' → schedule(v1) 1 lần; xóa v1
       → sync.pending ?? _accountOrder
       (authEnabled=false → DeviceOrder.load() cục bộ như cũ)
    → DeviceOrder.apply(devices, order): sắp theo id; thiết bị mới → cuối; id đã xóa/mất quyền bị bỏ
    → render SliverReorderableList (item key=ValueKey(id); proxyDecorator = Material bo góc + bóng)
  Kéo xuống làm mới → _pullToRefresh: fetchMe() (khi không có bản chờ) → _accountOrder mới → fetchDevices

Kéo đổi chỗ (chỉ ở chip "Tất cả"):
  kéo TAY CẦM riêng (dragHandle = ReorderableDragStartListener, tránh xung đột cử chỉ với nút/switch)
    → onReorderItem(oldIndex, newIndex)  [newIndex đã điều chỉnh]
    → _onReorder: devices.removeAt/insert (setState — lạc quan)
    → DeviceOrderSync.schedule(ids): lưu bản chờ xuống SharedPreferences, hẹn 2s (kéo tiếp → hủy hẹn cũ)
    → hết 2s / app vào nền / rời tab / dispose → flush()
         → HouseholdApi.saveDeviceOrder → PATCH /api/me {"sort_order": ids}
              backend: >500 / id >128 ký tự → 400; sanitize_device_order (khử trùng, bỏ id lạ/ngoài quyền)
         → ok: xóa bản chờ (chỉ khi không có bản mới hơn)
         → lỗi: giữ bản chờ, thử lại 5s → 15s → 60s; fetchDevices thành công → gửi ngay
```

## 6. Khởi động backend (lifespan → init_db)

```
uvicorn app.main:app
  → import app.main
      core/database.py (tầng import):
        DATABASE_URL = normalize_database_url(os.getenv("DATABASE_URL", ""))
          rỗng          → "sqlite:///./smarthome.db"
          "postgres://" → đổi thành "postgresql://"   # SQLAlchemy 2.x chỉ nhận dạng này
        async_engine = make_async_engine(url)     # lười: CHƯA mở kết nối
          sqlite   → sqlite+aiosqlite, connect_args timeout=30 (busy timeout)
          postgres → postgresql+asyncpg, pool_pre_ping + recycle 1800 + pool 5+5 + pool_timeout 10s,
                     asyncpg timeout 10s / command_timeout 30s / ssl=require (ngoài localhost)
        AsyncSessionLocal = make_session_factory(async_engine)   # expire_on_commit=False
      ⚠️ KHÔNG chạm DB ở tầng import: exception ở đây làm uvicorn chết với
         "Error loading ASGI app", không route nào chạy, kể cả /health.
         (Import driver asyncpg/aiosqlite thì CÓ xảy ra ở đây — phải có trong requirements.)

  → lifespan(app)  [try/except → cờ db_ready]
      log "Đang khởi tạo Database (SQLite|Postgres)..."
      await init_db_async()  → async_engine.connect() → conn.run_sync(init_db):
        1. Base.metadata.create_all(bind)        # checkfirst=True → no-op nếu SQL file đã apply
        2. run_startup_migrations(bind)          # ALTER TABLE cột thiếu; DDL theo dialect
        3. verify_schema(bind)                   # raise kèm tên bảng/cột thiếu
        4. enable_rls(bind)                      # chỉ Postgres; ENABLE RLS, KHÔNG viết policy
        5. seed_defaults(bind)                   # 3 thiết bị nếu bảng devices rỗng, giữ nguyên id
        ⚠️ verify (3) phải TRƯỚC seed (5): ngược lại schema lệch làm seed ném
           OperationalError thô, che mất thông báo nói rõ thiếu cột nào.
      thành công → db_ready=True; nếu IS_SQLITE → log WARNING cảnh báo mất dữ liệu khi redeploy
      thất bại   → db_ready=False, KHÔNG raise (boot degraded)

  → register_default_connectors(device_manager) (connector_manager.py, dùng chung với worker;
       mỗi hãng bọc try/except riêng — 1 hãng lỗi không sập app)
  → scheduler_mode() đọc SCHEDULER_ENABLED (trống/1=on, 0=off, auto, lạ=on)
  → scheduler_task = create_task(scheduler_loop(mode=…)) CHỈ KHI db_ready VÀ mode != off
       (db lỗi mà vẫn chạy thì tick 30s log stack trace vĩnh viễn)

  → GET /health → {"status":"online", "db": db_ready}   # LUÔN 200
```

## 7. Phân quyền theo khu vực (mọi request đã đăng nhập)

```
Request có Bearer token
  → core/auth.py get_current_user()
      auth_disabled()?  (AUTH_DISABLED tường minh > bật khi có SUPABASE_URL hoặc SUPABASE_JWT_SECRET)
        TẮT  → CurrentUser giả, is_admin=True     # giai đoạn chưa gắn đăng nhập
        BẬT  → app-token (iss=smarthome-app, APP_TOKEN_SECRET)?  -> dùng luôn (Home Widget)
                 sub == DEV_USER_ID (cấp lúc xác thực TẮT, mang quyền chủ nhà giả) → 401
               không phải → _decode_supabase_token theo `alg` trong header:
                 ES256/RS256 → khóa công khai JWKS {SUPABASE_URL}/auth/v1/.well-known/jwks.json
                               (PyJWKClient cache), kiểm aud=authenticated + iss  # project của nhà
                 HS256       → SUPABASE_JWT_SECRET                                # project kiểu cũ
                 khác        → 401
               -> sub + email; thiếu/sai token -> 401
      is_admin = email ∈ ADMIN_EMAILS

  → core/household.py get_member()  [Depends]
      provision_member(db, user):
        chưa có hàng members -> tạo guest/pending (người lạ lần đầu)
        email ∈ ADMIN_EMAILS       -> LUÔN nâng owner/active (cứu hộ)

  → get_current_member()  [Depends, dùng ở MỌI endpoint trừ /api/me]
        status blocked -> 403 "Tài khoản đã bị chặn."
        status pending -> 403 "Đang chờ chủ nhà phê duyệt."   # app hiện màn chờ

  → endpoint gọi ĐÚNG MỘT trong các hàm sau (quyền không nằm trong thân endpoint):

     device_query(db, member)              # GET /api/devices, POST /api/ai/parse
       owner|adult -> query(DeviceModel)                       # thấy cả zone_id NULL
       kid|guest   -> INNER JOIN member_zone_access ON zone_id  # NULL tự rơi ra

     require_device_access(db, member, id) # control, status, tạo lịch
       thấy được        -> trả DeviceModel
       có trong nhà      -> 403   # ngoài khu của mình; trong nhà không giấu nhau
       không có trong nhà -> 404

     schedule_query(db, member)            # GET /api/schedules
       lọc theo THIẾT BỊ, KHÔNG theo created_by — lịch là của cả nhà

     require_schedule_write(db, member, id) # PATCH/DELETE /api/schedules
       require_can_schedule  (guest -> 403)
       + thấy được lịch      (ngoài khu -> 403)
       + owner|adult, HOẶC created_by == mình  (kid sửa lịch người khác -> 403)

     require_owner(member)                 # POST/PATCH/DELETE devices, zones, members
       không phải owner -> 403
```

Vai và grant đọc từ DB **mỗi request** ⇒ chủ nhà duyệt/đổi vai/chặn thì có hiệu
lực ngay ở request kế tiếp, không cần đăng nhập lại. Chi phí:
`get_current_member` = 1 select theo PK, `require_device_access` = 1 select có
index. Dashboard poll 6s cho 3 card ≈ 1.5 req/s.

## 8. Khởi động app có đăng nhập (AuthGate) + isolate nền

```
main()
  AppConfig.authEnabled?   (có SUPABASE_URL + SUPABASE_ANON_KEY từ --dart-define)
    KHÔNG → bỏ qua init Supabase             # bản build hiện tại trên máy cả nhà
    CÓ    → await AuthService.init()         # TRƯỚC runApp, nếu không AuthGate
                                             # sẽ nháy màn đăng nhập ở cold start
  runApp → AuthGate

AuthGate._bootstrap()   (đang chạy dở thì dùng chung _inFlight — không 2 lần /api/me đua nhau)
  listener onAuthChange CHỈ phản ứng signedIn/signedOut — stream là REPLAY: trước đây
    initialSession + tokenRefreshed làm mỗi lần mở app gọi /api/me 2-3 lần + dựng lại MainScreen
  !authEnabled                  → ready(HouseholdProfile.openHouse)   # chạy như cũ
  chưa đăng nhập & không app-token → signedOut → LoginScreen
  ngược lại:
    chưa ở app & StartupCache.loadProfile(currentUserId: user?.id) có (cùng user, status active)
        → ready(hồ sơ cache) NGAY, /api/me chạy nền
    không cache → loading
    GET /api/me
      200 + status active   → ready(profile) (+ refreshAppToken, saveProfile nền) → MainScreen.didUpdateWidget
      200 + pending/blocked → pending        → PendingScreen
      401                   → handleUnauthorized() (xóa app-token + StartupCache) → signedOut
      lỗi mạng / 5xx        → đã vào app bằng cache: Ở LẠI (Dashboard có băng đỏ)
                              chưa vào app: offline → OfflineScreen   # KHÔNG đăng xuất

LoginScreen.signIn()
  Supabase signInWithPassword
    → AuthService.refreshAppToken():
        POST /api/auth/app-token  (Bearer = access token Supabase)
        → 200: lưu SharedPreferences['app_token_v1']
        → 401/403 (pending/blocked/token cũ): XÓA app-token cũ — widget không dùng tiếp token chủ nhà giả
  → onSignedIn → _bootstrap() lại
```

### Isolate NỀN (Home Widget)

```
Người dùng bấm nút trên Home Widget khi app ĐÃ TẮT
  → Android khởi động isolate nền (@pragma('vm:entry-point'))
      ⚠️ Supabase.instance CHƯA init ở đây, và không được init
         (hai isolate refresh song song -> Supabase xoay vòng refresh token
          -> isolate này vô hiệu hóa token của isolate kia -> đăng xuất ngẫu nhiên)
  → WidgetService._performAction → DeviceApi.sendMode(...)
      → DeviceApi._headers() → AuthService.headers() → accessToken()
          _supabaseReady == false (static của isolate mới)  -> bỏ qua Supabase
          → readAppToken() từ SharedPreferences             -> Bearer <app-token>
  → backend verify app-token (iss="smarthome-app") → điều khiển thiết bị
```

Thiếu app-token thì nhánh này trả `{}` không có header ⇒ 401 ⇒ widget hiện
"Không rõ" và nút bấm **không làm gì, không báo lỗi**. Đó là lý do
`test/auth_service_test.dart` chạy đúng trong điều kiện Supabase CHƯA init.

## 9. Lịch sử điều khiển

### Ghi (mọi lệnh hệ thống gửi)
```
App/Widget → DeviceApi.sendAction/sendMode(..., via)  (trả String? lý do lỗi)
  → GET /api/test-control/...?via=app|widget|shortcut
      → connector.turn_on/off/set_mode → _cache_invalidate
      → _log_control → command_log.record(source=via, member, success)
Giọng nói / Kịch bản → _execute_device_action(..., db, member, source=voice|scene, detail)
      → execute_schedule_action → command_log.record
Lịch hẹn tự chạy → scheduler._fire → execute_schedule_action → record(source=schedule, member=None)
Chạy thử lịch   → /api/schedules/{id}/run → record(source=schedule, member=người bấm)
record() cũng mark_sent(device_id) → để VeSync không coi hậu quả lệnh mình là "ngoài app"
```

### Đọc + kéo sự kiện ngoài app
```
Menu tài khoản → "Lịch sử điều khiển" → HistoryScreen
  → HistoryApi.fetch() → GET /api/history?limit=50   (timeout app 20s)
      devices = device_query(member)          # chỉ thiết bị mình thấy
      sync_external_events(devices)           # wait_for 10s; mỗi thiết bị ≤ 1 lần/60s
        tuya/rojeco: fetch_event_logs(type 5) + (type 7), 7 ngày   (CHỈ ĐỌC)
          → classify_tuya_logs → _insert_events (bỏ ext_id đã có)
      → command_logs WHERE device_id IN devices ORDER BY at_ms DESC
  → "Tải thêm": ?before_ms=<dòng cuối>&sync=false

Dashboard poll /status (máy lọc VeSync, đọc thật không cache)
  → device_history.observe_state → đổi so với lần trước & không có lệnh 60s → record source=external
```

## 10. Sơ đồ mặt bằng 2D

### Xem + điều khiển
```
Tab "Sơ đồ" lần đầu hiển thị (isVisible) → FloorPlanTab._load
  → song song: DeviceApi.fetchDevices (GET /api/devices, đã lọc khu)
               FloorPlanApi.fetch      (GET /api/floor-plan → visible_layout: devices ∩ device_query)
  → PlanGeometry.fit(plan, khung) → CustomPaint(FloorPlanPainter) + DeviceMarker tại toPx(phòng.xy + thiết bị.xy)
  → đọc /status mọi thiết bị; poll 6s (máy lọc/cửa/công tắc) khi tab hiển thị + foreground
Chạm icon → showDeviceControlSheet (deviceActionOptions theo loại)
  → chọn hành động → DeviceApi.sendMode / sendAction (via=app)
      → GET /api/test-control/... (kiểm quyền, normalize, connector, ghi Lịch sử — y như Dashboard)
  → false  → "Thiết bị không nhận lệnh" (không báo thành công)
  → true   → đọc /status?fresh=1 theo confirmDelays (0,7/1,3/2/3/3 s) tới khi statusConfirms
           → "Đã xác nhận: …" hoặc cảnh báo "chưa báo trạng thái mới"
  (chỉ ValueNotifier của thiết bị đó đổi → chỉ icon + bảng đó vẽ lại)
```

### Sửa (chỉ chủ nhà)
```
Nút "Sửa" (profile.canAdmin) → _draft = _plan; tắt pan/zoom khung nhìn
  kéo: _hitTest (thiết bị > cửa > phòng) → moveDevice (tự đổi phòng, kẹp) | slideDoor | moveRoom (hút 5 cm + khít mép)
  chạm: phòng → thêm cửa / kích thước; cửa → bề rộng / xóa; thiết bị → bỏ khỏi sơ đồ; hàng dưới → pickRoom → placeDevice
  "Lưu" → FloorPlanApi.save → PUT /api/floor-plan (require_owner → sanitize_layout → 400 nếu sai, không ghi)
        → floor_plans id=1 ← JSON; trả về bản đã lọc → thoát chế độ sửa
```

## 11. Chạy kịch bản (có điều kiện)

```
Dashboard chạm thẻ kịch bản → _runScene
  → sceneOpensDoor? → hộp xác nhận "sẽ MỞ CỬA CUỐN" (điều kiện KHÔNG bỏ qua bước này)
  → SceneApi.run → POST /api/scenes/{id}/run (40s timeout)
      → main._run_scene
          devices_by_id = device_query(người chạy)
          scene_conditions.load_stored(scenes.conditions)
            NULL / items rỗng → không điều kiện (kịch bản cũ) → chạy như trước
            JSON hỏng        → broken_result() = unknown → BỎ QUA
            có điều kiện     → evaluate_conditions:
               1. time_range trước (giờ theo timezone của điều kiện, không theo máy chủ)
               2. AND đã có failed / OR đã có passed → KHÔNG đọc thiết bị (tiết kiệm quota)
               3. device_state song song: ngoài quyền/đã xóa → unknown (không đọc);
                  _read_state_fresh (connector.get_device_state, BỎ cache 3s, timeout 12s)
                  offline / lỗi / cửa đang chạy / không rõ → unknown
               4. gộp Kleene AND/OR → passed | failed | unknown
          failed + có else_actions → nhánh "else" (chạy else_actions như dưới)
          unknown / failed không else → logger.info, return {executed:false, results:[], conditions:{result, reason, items}}
                     (KHÔNG chạm connector nào)
          = passed → hành động TUẦN TỰ qua _execute_device_action (ngoài khu → skipped, ghi Lịch sử)
          → data kèm branch: "then" | "else"
      → executed:false → {status:"skipped", message:"Kịch bản đã bỏ qua: …", data}
  → SceneRunResult.fromResponse → snack (cam = bỏ qua vì điều kiện, đỏ = có lệnh lỗi)

Giọng nói "đi ngủ" → /api/ai/parse → match_scene
  → kịch bản MỞ CỬA → từ chối (trước cả điều kiện)
  → _run_scene (cùng cổng điều kiện) → executed:false → bubble "Kịch bản đã bỏ qua: … <lý do>"
```

## 11b. Kịch bản TỰ ĐỘNG (chạy nền, không ai bấm)

```
ScheduleEngine.tick (30s, api trên Render hoặc worker tại nhà; đứng chờ thì dừng ở đây)
  → _kick_automation(now): task riêng nếu lượt trước đã xong (không await — lịch không bị trễ)
      → SceneAutomation.tick(now)
          SELECT scenes WHERE auto_enabled AND (auto_next_check_ms IS NULL OR <= now)
          mỗi kịch bản:
            1. _claim: UPDATE ... SET auto_next_check_ms = now + chu kỳ WHERE (ảnh chụp khớp) → rowcount 1 mới làm
            2. evaluate_conditions(visible_devices = MỌI thiết bị trong DB, read_state tiêm vào)
                 api: main._read_state_fresh (cache + /ws) | worker: connector.get_device_state
                 time_range quyết trước → ngoài khung giờ không đọc thiết bị
            3. decide_branch(result, auto_state):
                 passed & trước != passed → THÌ | failed & trước != failed → NGƯỢC LẠI | còn lại → không gửi
            4. từng hành động TUẦN TỰ: thiết bị từ DB → normalize_action → auto_unsafe_reason (mở cửa / cho ăn → chặn)
                 → scheduler._fire(source="scene", detail "Tự động: “tên”") → connector → command_logs → notify_command
            5. _finish: UPDATE auto_state (passed|failed|retry_then|retry_else), auto_last_detail, auto_last_run_ms
                 WHERE auto_next_check_ms = mốc đã claim (kịch bản bị sửa giữa chừng → bỏ kết quả)
```

## 12. Trạng thái thời gian thực (WebSocket /ws)

### Kết nối
```
AuthGate ready → MainScreen.initState / app resumed → RealtimeService.instance.start()
  → WebSocketChannel.connect(AppConfig.wsUrl) → chờ ready (10s)
  → gửi {"event":"connection.auth","token": AuthService.accessToken()}
  → main.websocket_endpoint
      legacy_count >= 20 → đóng 4429 ; db_ready=false → 1013
      frame đầu không phải connection.auth → nhánh echo app cũ (không dữ liệu thiết bị)
      _ws_authenticate (thread): get_current_user → provision_member → get_current_member
          401 → đóng 4401 ; 403 (pending/blocked) → 4403 ; >10 kết nối/tài khoản → 4429
      → gửi connection.ready → manager.add(Connection)
  → app: status=live → SmartDeviceCard/FloorPlanTab thôi poll 6s, đọc lại 1 lần (nếu chưa đọc < 5s)
App vào nền (paused) / đăng xuất (dispose MainScreen) → stop() đóng kết nối
Mất kết nối / im lặng > 70s / không có ready trong 10s → retrying → backoff 1s,2s,4s… ≤60s (±20%)
  (4401/4403/4429 → 5 phút) → trong lúc đó các thẻ poll 6s như cũ
```

### Lệnh → mọi máy (vd. mẹ bấm, con thấy)
```
Bất kỳ đường gửi lệnh (control endpoint, trợ lý, kịch bản, chạy thử lịch, scheduler._fire)
  → connector → invalidate cache → command_log.record (lịch sử) → realtime.notify_command
      success khác True → DỪNG (không phát gì)
      không ai kết nối → DỪNG (không đọc lại)
      → nền: broadcast_device(command_completed)
             → _ws_audience (thread): household.realtime_audience(user_ids, device_id)
                  không active → đóng 4403 ; thấy thiết bị (device_query) → nhận
             → gửi song song, mỗi socket khóa riêng + timeout 5s; lỗi → gỡ socket đó
      → hẹn đọc lại 1,5s / 5s (cửa thêm 32s): _ws_refresh → cache trẻ hơn 1,2s thì bỏ
             → _read_and_publish → notify_state → status_changed (nếu ĐỔI)
  → app: SmartDeviceCard._onRealtimeEvent → _applyStatus(state, read_at_ms)
             read_at_ms < bản đang hiện → bỏ ; else setState thẻ đó + onStatusChanged
```

### Thay đổi ngoài app (Smart Life, nút vật lý, app VeSync)
```
Có ≥1 kết nối → watcher 15s/lần: thiết bị purifier/curtain/switch (không máy cho ăn)
  → bỏ thiết bị vừa đọc < 13s → _read_and_publish → notify_state → status_changed nếu ĐỔI
  (một app nào đó đang poll dự phòng / đọc fresh cũng phát cho mọi máy qua cùng đường)
Heartbeat 25s: ping mọi kết nối; im lặng > 75s → đóng 1001; mỗi 2 phút kiểm lại thành viên
```
