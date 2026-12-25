import 'dart:async'; // Bắt buộc để dùng Timer
import 'package:flutter/foundation.dart' show listEquals;
import 'package:flutter/material.dart';
import 'package:flutter_animate/flutter_animate.dart';
import '../theme/app_colors.dart';
import '../core/auth_service.dart';
import '../core/avatar.dart';
import 'profile_screen.dart';
import '../core/config.dart';
import '../core/device_api.dart';
import '../core/device_order.dart';
import '../core/device_status.dart';
import 'air_quality_badge.dart';
import '../core/device_type.dart';
import '../core/household_api.dart';
import '../core/realtime_service.dart';
import '../core/scene_api.dart';
import '../core/startup_cache.dart';
import '../core/schedule_api.dart';
import '../core/zone_groups.dart';
import 'scene_editor_screen.dart';
import '../core/widget_service.dart';
import 'admin_screen.dart';
import 'history_screen.dart';
import 'door_setup_screen.dart';

class DashboardTab extends StatefulWidget {
  /// Tab Home có đang hiển thị không (IndexedStack giữ tab sống kể cả khi ẩn).
  /// Dùng để tạm dừng poll trạng thái khi người dùng ở tab khác.
  final bool isVisible;

  /// Hồ sơ người dùng trong nhà (vai, khu được cấp) — do AuthGate truyền
  /// xuống để không màn nào phải gọi lại /api/me.
  final HouseholdProfile profile;

  /// Gọi khi bấm Đăng xuất.
  final Future<void> Function()? onSignOut;

  /// Gọi khi người dùng sửa hồ sơ (tên/màu avatar) ở màn Hồ sơ.
  final ValueChanged<HouseholdProfile>? onProfileChanged;

  const DashboardTab({
    super.key,
    this.isVisible = true,
    this.profile = HouseholdProfile.openHouse,
    this.onSignOut,
    this.onProfileChanged,
  });

  @override
  State<DashboardTab> createState() => _DashboardTabState();
}

class _DashboardTabState extends State<DashboardTab> with WidgetsBindingObserver {
  final String baseUrl = AppConfig.baseUrl;
  List<dynamic> devices = [];
  bool isLoading = true;
  bool isOffline = false; // Cờ theo dõi trạng thái mạng
  bool isWaking = false;  // Đang đánh thức server (Render free-tier ngủ -> cold start)
  Timer? _retryTimer;     // Bộ đếm giờ tự thử lại
  Timer? _wakeTimer;      // Lần tải đầu quá 3s -> hiện "Đang đánh thức máy chủ..."
  // Đã có dữ liệu THẬT từ mạng -> bản cache (đọc song song) không được ghi đè.
  bool _hasNetworkData = false;
  bool _appActive = true; // App đang ở foreground? (pause poll khi vào nền)
  List<Scene> _scenes = [];
  final Set<int> _runningScenes = {};
  String _zoneFilter = allZonesKey;
  // Thứ tự khu theo backend (zones.sort_order), lấy TRƯỚC khi áp thứ tự kéo-thả.
  List<String> _zoneOrder = [];

  // Thứ tự kéo-thả đồng bộ theo tài khoản. null = chế độ cục bộ (bản build
  // chưa bật đăng nhập: mọi máy là cùng một "chủ nhà giả", không có gì để đồng bộ).
  DeviceOrderSync? _orderSync;
  // Thứ tự của tài khoản theo hiểu biết hiện tại: lúc đầu = server (/api/me),
  // sau mỗi lần kéo-thả = bản vừa kéo (đã/đang được gửi lên).
  late List<String> _accountOrder = widget.profile.sortOrder;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    if (AppConfig.authEnabled && widget.profile.userId.isNotEmpty) {
      _orderSync = DeviceOrderSync(
        userId: widget.profile.userId,
        send: (ids) async => await HouseholdApi.saveDeviceOrder(ids) == null,
      );
    }
    _bootstrap();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    // Vào nền -> dừng poll (tiết kiệm pin/mạng); trở lại -> poll tiếp ngay.
    final active = state == AppLifecycleState.resumed;
    // Rời app -> gửi ngay thứ tự đang chờ debounce, không đợi hết 2s.
    if (!active) _orderSync?.flush();
    if (mounted && active != _appActive) {
      setState(() => _appActive = active);
    }
  }

  @override
  void didUpdateWidget(covariant DashboardTab oldWidget) {
    super.didUpdateWidget(oldWidget);
    // Chuyển sang tab khác -> gửi ngay thứ tự đang chờ.
    if (oldWidget.isVisible && !widget.isVisible) _orderSync?.flush();
    // AuthGate vào app bằng hồ sơ CACHE rồi nhận /api/me mới ở nền: thứ tự
    // của tài khoản có thể đã đổi (sắp trên điện thoại khác). Đang có bản
    // kéo-thả chờ gửi thì giữ bản đó — ý định mới nhất của người dùng.
    final sync = _orderSync;
    if (sync != null &&
        !sync.hasPending &&
        !identical(oldWidget.profile, widget.profile) &&
        !listEquals(oldWidget.profile.sortOrder, widget.profile.sortOrder)) {
      _accountOrder = widget.profile.sortOrder;
      if (devices.isNotEmpty) {
        setState(() => devices = DeviceOrder.apply(List<dynamic>.from(devices), _accountOrder));
      }
    }
  }

  /// Thứ tự dùng để sắp danh sách vừa tải.
  /// Ưu tiên: bản kéo-thả CHƯA gửi được (ý định mới nhất của người dùng) >
  /// thứ tự tài khoản > thứ tự cục bộ cũ (chỉ seed 1 lần khi tài khoản chưa có).
  Future<List<String>> _resolveOrder() async {
    final sync = _orderSync;
    if (sync == null) return DeviceOrder.load(); // chế độ cục bộ như trước
    // Dùng chung 1 Future: lúc mở app, bản cache và bản mạng gọi song song —
    // lần gọi thứ hai cũng phải CHỜ khôi phục xong, không đọc thứ tự dở dang.
    await (_orderRestore ??= _restoreOrderOnce(sync));
    return sync.pending ?? _accountOrder;
  }

  Future<void>? _orderRestore;

  Future<void> _restoreOrderOnce(DeviceOrderSync sync) async {
    try {
      await sync.restore();
      if (sync.hasPending) {
        sync.flush(); // bản sót từ phiên trước (app bị tắt trước khi gửi)
      } else if (_accountOrder.isEmpty) {
        final legacy = await DeviceOrder.load();
        if (legacy.isNotEmpty) {
          _accountOrder = legacy;
          sync.schedule(legacy); // đẩy thứ tự đang có trên máy này lên tài khoản
        }
      }
      await DeviceOrder.clearLegacy();
    } catch (_) {
      // SharedPreferences lỗi: vẫn dùng thứ tự tài khoản.
    }
  }

  /// Kéo xuống để tải lại: lấy thêm thứ tự mới nhất của tài khoản (có thể vừa
  /// được sắp xếp trên điện thoại khác). Đang có bản chờ gửi thì giữ bản đó.
  Future<void> _pullToRefresh() async {
    final sync = _orderSync;
    if (sync != null && !sync.hasPending) {
      final me = await fetchMe();
      if (me.result == MeResult.ok && me.profile != null && !sync.hasPending) {
        _accountOrder = me.profile!.sortOrder;
      }
    }
    await fetchDevices();
  }

  // Mở app: hiện NGAY danh sách lần trước (cache) và tải bản mới SONG SONG.
  // Trước đây: chờ /health rồi /api/devices rồi /api/scenes, nối tiếp nhau.
  // Không ping /health riêng nữa: chính request tải thiết bị cũng đánh thức
  // server (Render free-tier ngủ, cold start 30-50s) — lần đầu dùng timeout dài
  // như /health cũ, và quá 3s chưa xong thì báo "Đang đánh thức máy chủ...".
  Future<void> _bootstrap() async {
    _wakeTimer = Timer(const Duration(seconds: 3), () {
      if (mounted && !_hasNetworkData && !isOffline) setState(() => isWaking = true);
    });
    unawaited(_restoreFromCache());
    await fetchDevices(initial: true);
    _wakeTimer?.cancel();
    if (mounted && isWaking) setState(() => isWaking = false);
  }

  /// Danh sách thiết bị + kịch bản lần trước. CHỈ danh sách — trạng thái sống
  /// thẻ tự đọc thật như cũ. Lỗi/hỏng/không có thì bỏ qua, chờ mạng như trước.
  Future<void> _restoreFromCache() async {
    final uid = widget.profile.userId;
    final cachedDevices = await StartupCache.loadDevices(uid);
    if (cachedDevices == null || cachedDevices.isEmpty || !mounted || _hasNetworkData) return;
    final cachedScenes = await StartupCache.loadScenes(uid);
    final order = await _resolveOrder();
    List<Scene>? scenes;
    try {
      if (cachedScenes != null) scenes = SceneApi.parseScenes(cachedScenes);
    } catch (_) {}
    if (!mounted || _hasNetworkData) return;
    setState(() {
      _zoneOrder = <String>{for (final d in cachedDevices) zoneKeyOf(d)}.toList();
      devices = DeviceOrder.apply(List<dynamic>.from(cachedDevices), order);
      if (scenes != null) _scenes = scenes;
      isLoading = false;
    });
  }

  /// Tên chào. Ưu tiên tên hiển thị, rồi phần trước @ của email; chưa đăng
  /// nhập (backend chạy xác thực TẮT) thì giữ lời chào chung.
  String get _greetingName => '${widget.profile.friendlyName ?? 'Nhà mình'} 🖖';

  Future<void> _openProfile() async {
    final updated = await Navigator.of(context).push<HouseholdProfile>(MaterialPageRoute(
      builder: (_) => ProfileScreen(profile: widget.profile, onSignOut: widget.onSignOut),
    ));
    if (updated != null) widget.onProfileChanged?.call(updated);
  }

  /// Nút tài khoản: hiện vai + khu được cấp, và lối đăng xuất. Không có nó thì
  /// người dùng không có cách nào thoát tài khoản trong app.
  Widget _accountMenu() {
    final p = widget.profile;
    const roleLabel = {
      'owner': 'Chủ nhà',
      'adult': 'Người lớn',
      'kid': 'Trẻ em',
      'guest': 'Khách',
    };
    return PopupMenuButton<String>(
      tooltip: 'Tài khoản',
      color: context.palette.surface,
      onSelected: (v) {
        if (v == 'signout') widget.onSignOut?.call();
        if (v == 'profile') _openProfile();
        if (v == 'history') {
          Navigator.of(context).push(MaterialPageRoute(builder: (_) => const HistoryScreen()));
        }
        if (v == 'admin') {
          Navigator.of(context).push(MaterialPageRoute(
            builder: (_) => AdminScreen(profile: p),
          ));
        }
      },
      itemBuilder: (_) => [
        PopupMenuItem<String>(
          enabled: false,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(p.email.isEmpty ? 'Chưa đăng nhập' : p.email,
                  style: TextStyle(color: context.palette.textMain, fontSize: 13)),
              const SizedBox(height: 2),
              Text(
                p.scopeLabel,
                style: TextStyle(color: context.palette.textSub, fontSize: 12),
              ),
            ],
          ),
        ),
        const PopupMenuDivider(),
        PopupMenuItem<String>(
          value: 'profile',
          child: Row(
            children: [
              Icon(Icons.person_outline, size: 18, color: context.palette.textSub),
              const SizedBox(width: 10),
              Text('Hồ sơ & giao diện', style: TextStyle(color: context.palette.textMain)),
            ],
          ),
        ),
        // Lịch sử: ai cũng xem được (chỉ thiết bị trong khu của mình — backend lọc).
        PopupMenuItem<String>(
          value: 'history',
          child: Row(
            children: [
              Icon(Icons.history, size: 18, color: context.palette.textSub),
              const SizedBox(width: 10),
              Text('Lịch sử điều khiển', style: TextStyle(color: context.palette.textMain)),
            ],
          ),
        ),
        // Chỉ chủ nhà mới có mục Quản trị — người khác bấm vào cũng chỉ nhận
        // 403 từ API, hiện nút ra là mời người ta vào ngõ cụt.
        // Menu LUÔN hiện kể cả khi chưa bật đăng nhập: chủ nhà cần vào đây
        // chia phòng TRƯỚC, rồi mới bật xác thực — ngược lại thì không có
        // khu nào để cấp cho trẻ em lúc duyệt.
        if (p.canAdmin)
          PopupMenuItem<String>(
            value: 'admin',
            child: Row(
              children: [
                Icon(Icons.admin_panel_settings_outlined, size: 18, color: context.palette.textSub),
                const SizedBox(width: 10),
                Text('Quản trị nhà', style: TextStyle(color: context.palette.textMain)),
              ],
            ),
          ),
        // Đăng xuất chỉ có nghĩa khi thật sự có đăng nhập.
        if (widget.onSignOut != null)
          PopupMenuItem<String>(
            value: 'signout',
            child: Row(
              children: [
                Icon(Icons.logout, size: 18, color: context.palette.textSub),
                const SizedBox(width: 10),
                Text('Đăng xuất', style: TextStyle(color: context.palette.textMain)),
              ],
            ),
          ),
      ],
      child: Container(
        padding: const EdgeInsets.fromLTRB(6, 6, 12, 6),
        decoration: BoxDecoration(
          color: context.palette.surface,
          borderRadius: BorderRadius.circular(16),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            UserAvatar(profile: p, size: 30),
            const SizedBox(width: 8),
            Text(
              roleLabel[p.role] ?? 'Tài khoản',
              style: TextStyle(color: context.palette.textMain, fontSize: 13),
            ),
            const SizedBox(width: 4),
            Icon(Icons.expand_more, size: 16, color: context.palette.textSub),
          ],
        ),
      ),
    );
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _retryTimer?.cancel(); // Tắt timer khi thoát màn hình
    _wakeTimer?.cancel();
    // Gửi nốt thứ tự đang chờ; gửi không được thì bản chờ vẫn nằm trong
    // SharedPreferences, lần mở app sau gửi tiếp.
    _orderSync?.flush();
    _orderSync?.dispose();
    super.dispose();
  }

  // Card báo trạng thái THẬT (từ poll) về đây để header đếm "Đang bật" đúng —
  // trước đây chỉ đếm is_active tĩnh từ /api/devices nên sai khi thiết bị
  // được bật/tắt từ remote vật lý hoặc app khác.
  void _onDeviceStatusChanged(dynamic device, bool isOn) {
    if (device['is_active'] == isOn) return;
    setState(() => device['is_active'] = isOn);
  }

  // 1. HÀM LẤY DỮ LIỆU ĐƯỢC NÂNG CẤP (Có Timeout và Auto-Retry)
  /// [initial] = lần tải lúc mở app: timeout dài để sống qua cold start Render.
  Future<void> fetchDevices({bool initial = false}) async {
    try {
      // Đi qua DeviceApi để CÓ header xác thực. Trước đây chỗ này gọi http.get
      // thẳng nên là call site duy nhất thiếu token — bật xác thực lên là
      // dashboard trống trơn trong khi mọi thứ khác vẫn chạy.
      // Thiết bị + kịch bản tải SONG SONG (trước đây nối tiếp).
      final (data, scenesRaw) = await (
        DeviceApi.fetchDevices(timeout: initial ? AppConfig.healthTimeout : AppConfig.apiTimeout),
        SceneApi.fetchScenesJson(),
      ).wait;
      if (data == null) {
        _handleOffline();
        return;
      }
      // Sắp theo thứ tự người dùng đã kéo-thả (theo tài khoản); thiết bị mới
      // xuống cuối, thiết bị đã xóa / mất quyền tự rơi khỏi danh sách.
      final order = await _resolveOrder();
      // Kịch bản lỗi thì giữ danh sách cũ (không làm hỏng màn hình chính).
      List<Scene>? scenes;
      try {
        if (scenesRaw != null) scenes = SceneApi.parseScenes(scenesRaw);
      } catch (_) {}
      if (!mounted) return;
      // Lưu cho lần mở app sau (chụp NGAY, trước khi thẻ sửa is_active).
      final uid = widget.profile.userId;
      unawaited(StartupCache.saveDevices(uid, data));
      if (scenesRaw != null && scenes != null) unawaited(StartupCache.saveScenes(uid, scenesRaw));
      _hasNetworkData = true;
      setState(() {
        _zoneOrder = <String>{for (final d in data) zoneKeyOf(d)}.toList();
        devices = DeviceOrder.apply(List<dynamic>.from(data), order);
        if (scenes != null) _scenes = scenes;
        // Khu đang lọc không còn thiết bị nào (bị xóa/chuyển) -> về "Tất cả".
        if (_zoneFilter != allZonesKey && !devices.any((d) => zoneKeyOf(d) == _zoneFilter)) {
          _zoneFilter = allZonesKey;
        }
        isLoading = false;
        isOffline = false; // Đã có mạng
      });
      _retryTimer?.cancel(); // Tắt bộ thử lại
      // Mạng vừa có lại mà thứ tự đang chờ thử lại -> gửi luôn, khỏi đợi backoff.
      if (_orderSync?.isRetrying == true) _orderSync!.flush();
      WidgetService.refreshAll(); // Đồng bộ trạng thái lên Home Screen Widget
    } catch (e) {
      _handleOffline();
    }
  }

  // 2. LOGIC TỰ ĐỘNG THỬ LẠI SAU MỖI 5 GIÂY
  void _handleOffline() {
    if (!mounted) return;
    setState(() {
      isLoading = false;
      isOffline = true;
      isWaking = false; // băng đỏ "Mất kết nối" thay cho "Đang đánh thức"
    });

    _retryTimer?.cancel();
    _retryTimer = Timer(const Duration(seconds: 5), () {
      debugPrint("Đang thử kết nối lại...");
      fetchDevices(); // Tự động gọi lại chính nó
    });
  }

  // 3. LOGIC ĐIỀU KHIỂN NÂNG CẤP: Báo lỗi ngay nếu rớt mạng
  Future<void> _toggleDeviceState(dynamic device, bool value) async {
    if (isOffline) {
      _showErrorSnackBar("Không thể điều khiển khi mất kết nối!");
      return;
    }

    setState(() => device['is_active'] = value);
    final action = value ? "on" : "off";
    final brand = device['brand'].toString().toLowerCase();
    final dId = device['id'].toString();

    // Dùng DeviceApi (chung baseUrl/timeout) — trả lý do nếu thiết bị không nhận lệnh.
    final err = await DeviceApi.sendAction(brand, dId, action);
    if (!mounted) return;
    if (err != null) {
      setState(() => device['is_active'] = !value); // Trả lại công tắc
      _showErrorSnackBar(err);
    }
  }

  void _showErrorSnackBar(String msg) {
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(content: Text(msg), backgroundColor: Colors.redAccent, duration: const Duration(seconds: 4)),
    );
  }

  // ---------------- Kịch bản ----------------
  Future<void> _runScene(Scene scene) async {
    if (_runningScenes.contains(scene.id)) return;
    // Kịch bản có MỞ CỬA: xác nhận trước — chạm nhầm 1 cái là cửa nhà mở toang.
    if (sceneOpensDoor(scene, devices)) {
      final ok = await showDialog<bool>(
        context: context,
        builder: (ctx) => AlertDialog(
          title: Text('Chạy "${scene.name}"?'),
          content: const Text('Kịch bản này sẽ MỞ CỬA CUỐN.'),
          actions: [
            TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Hủy')),
            TextButton(onPressed: () => Navigator.pop(ctx, true), child: const Text('Chạy')),
          ],
        ),
      );
      if (ok != true || !mounted) return;
    }
    setState(() => _runningScenes.add(scene.id));
    final (result, err) = await SceneApi.run(scene.id);
    if (!mounted) return;
    setState(() => _runningScenes.remove(scene.id));
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(
      content: Text(err ?? '${scene.name}: ${result!.summary}'),
      // Bỏ qua vì điều kiện: không phải lỗi, nhưng cũng không có gì chạy -> màu cam.
      backgroundColor: (err != null || result!.failed > 0)
          ? Colors.redAccent
          : (result.conditionsBlocked ? Colors.orange.shade800 : context.palette.primary),
    ));
  }

  Future<void> _editScene([Scene? scene]) async {
    final changed = await Navigator.of(context).push<bool>(MaterialPageRoute(
      builder: (_) => SceneEditorScreen(scene: scene, devices: devices),
    ));
    if (changed == true) fetchDevices();
  }

  Widget _scenesRow() {
    final p = context.palette;
    final canEdit = widget.profile.canEditScenes;
    return SizedBox(
      height: 86,
      child: ListView(
        scrollDirection: Axis.horizontal,
        padding: const EdgeInsets.symmetric(horizontal: 24),
        children: [
          for (final sc in _scenes)
            Padding(
              padding: const EdgeInsets.only(right: 12),
              child: InkWell(
                borderRadius: BorderRadius.circular(18),
                onTap: () => _runScene(sc),
                onLongPress: canEdit ? () => _editScene(sc) : null,
                child: Container(
                  width: 104,
                  padding: const EdgeInsets.all(12),
                  decoration: BoxDecoration(
                    color: p.card,
                    borderRadius: BorderRadius.circular(18),
                    border: Border.all(color: p.outline),
                  ),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    mainAxisAlignment: MainAxisAlignment.spaceBetween,
                    children: [
                      Row(
                        children: [
                          _runningScenes.contains(sc.id)
                              ? SizedBox(width: 22, height: 22, child: CircularProgressIndicator(strokeWidth: 2, color: p.primary))
                              : Icon(sceneIconOf(sc), color: p.primary, size: 24),
                          const Spacer(),
                          // Kịch bản TỰ ĐỘNG: hệ thống tự kiểm theo chu kỳ (không cần bấm).
                          if (sc.autoEnabled)
                            Tooltip(
                              message: 'Tự động • mỗi ${sc.autoIntervalMin ?? sceneAutoDefaultInterval} phút'
                                  '${sc.autoLastDetail != null ? '\n${sc.autoLastDetail}' : ''}',
                              child: const Icon(Icons.bolt_rounded, color: Colors.orange, size: 18),
                            ),
                        ],
                      ),
                      Text(sc.name, maxLines: 2, overflow: TextOverflow.ellipsis,
                          style: TextStyle(color: p.textMain, fontSize: 12, fontWeight: FontWeight.w600)),
                    ],
                  ),
                ),
              ),
            ),
          if (canEdit)
            InkWell(
              borderRadius: BorderRadius.circular(18),
              onTap: devices.isEmpty ? null : () => _editScene(),
              child: Container(
                width: 86,
                decoration: BoxDecoration(
                  borderRadius: BorderRadius.circular(18),
                  border: Border.all(color: p.primary.withValues(alpha: 0.4)),
                ),
                child: Column(
                  mainAxisAlignment: MainAxisAlignment.center,
                  children: [
                    Icon(Icons.add, color: p.primary),
                    Text('Kịch bản', style: TextStyle(color: p.primary, fontSize: 12)),
                  ],
                ),
              ),
            ),
        ],
      ),
    );
  }

  // ---------------- Nhà theo khu ----------------
  Widget _zoneChips(List<ZoneGroup> groups) {
    final p = context.palette;
    Widget chip(String key, String label, {bool shared = false}) {
      final selected = _zoneFilter == key;
      return Padding(
        padding: const EdgeInsets.only(right: 8),
        child: ChoiceChip(
          avatar: shared ? Icon(Icons.home_rounded, size: 16, color: selected ? Colors.white : p.primary) : null,
          label: Text(label),
          selected: selected,
          showCheckmark: false,
          selectedColor: p.primary,
          labelStyle: TextStyle(color: selected ? Colors.white : p.textMain, fontSize: 12),
          onSelected: (_) => setState(() => _zoneFilter = key),
        ),
      );
    }

    return SizedBox(
      height: 44,
      child: ListView(
        scrollDirection: Axis.horizontal,
        padding: const EdgeInsets.symmetric(horizontal: 24),
        children: [
          chip(allZonesKey, 'Tất cả ${devices.length}'),
          for (final g in groups) chip(g.key, '${g.name} ${g.on}/${g.total}', shared: g.shared),
        ],
      ),
    );
  }

  // Kéo-thả đổi thứ tự thiết bị (chỉ ảnh hưởng hiển thị, lưu cục bộ SharedPreferences).
  // Dùng onReorderItem: newIndex ĐÃ được điều chỉnh cho item bị gỡ tại oldIndex.
  void _onReorder(int oldIndex, int newIndex) {
    setState(() {
      final item = devices.removeAt(oldIndex);
      devices.insert(newIndex, item);
    });
    final ids = [for (final d in devices) '${d['id']}'];
    final sync = _orderSync;
    if (sync == null) {
      DeviceOrder.save(ids); // chế độ cục bộ như trước
    } else {
      // Giao diện đã đổi ngay (lạc quan); lưu lên tài khoản sau debounce 2s.
      _accountOrder = ids;
      sync.schedule(ids);
    }
  }

  @override
  Widget build(BuildContext context) {
    int activeCount = devices.where((d) => d['is_active'] == true).length;
    final zoneGroups = zoneGroupsOf(devices, _zoneOrder);
    // Kéo-thả chỉ khi xem "Tất cả": thứ tự lưu là thứ tự TOÀN BỘ danh sách.
    final canReorder = _zoneFilter == allZonesKey;
    final shown = devicesInZone(devices, _zoneFilter);

    return SafeArea(
      child: Column(
        children: [
          // THANH CẢNH BÁO MẤT MẠNG KẾT DÍNH (Sticky Banner)
          if (isOffline)
            Container(
              width: double.infinity,
              color: Colors.redAccent,
              padding: const EdgeInsets.symmetric(vertical: 4),
              child: const Row(
                mainAxisAlignment: MainAxisAlignment.center,
                children: [
                  SizedBox(width: 12, height: 12, child: CircularProgressIndicator(color: Colors.white, strokeWidth: 2)),
                  SizedBox(width: 8),
                  Text("Mất kết nối máy chủ. Đang thử lại...", style: TextStyle(color: Colors.white, fontSize: 12)),
                ],
              ),
            ).animate().fade().slideY(),

          // Đang hiện danh sách lần trước (cache) mà máy chủ chưa trả lời > 3s.
          if (isWaking && !isOffline && devices.isNotEmpty)
            Container(
              width: double.infinity,
              color: context.palette.surface,
              padding: const EdgeInsets.symmetric(vertical: 4),
              child: Row(
                mainAxisAlignment: MainAxisAlignment.center,
                children: [
                  SizedBox(
                    width: 12,
                    height: 12,
                    child: CircularProgressIndicator(color: context.palette.primary, strokeWidth: 2),
                  ),
                  const SizedBox(width: 8),
                  Text("Đang đánh thức máy chủ...",
                      style: TextStyle(color: context.palette.textSub, fontSize: 12)),
                ],
              ),
            ),

          Expanded(
            child: isLoading && devices.isEmpty
            ? Center(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    CircularProgressIndicator(color: context.palette.primary),
                    if (isWaking) ...[
                      const SizedBox(height: 16),
                      Text(
                        "Đang đánh thức máy chủ...",
                        style: TextStyle(color: context.palette.textSub, fontSize: 13),
                      ),
                    ],
                  ],
                ),
              )
            // 4. KÉO ĐỂ REFRESH (Pull to Refresh)
            : RefreshIndicator(
              onRefresh: _pullToRefresh,
              color: context.palette.primary,
              backgroundColor: context.palette.surface,
              child: CustomScrollView(
                physics: const AlwaysScrollableScrollPhysics(), // Ép cho phép cuộn để Refresh kể cả khi danh sách ngắn
                slivers: [
                  SliverToBoxAdapter(
                    child: Padding(
                      padding: const EdgeInsets.all(24.0),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Row(
                            mainAxisAlignment: MainAxisAlignment.spaceBetween,
                            children: [
                              Expanded(
                                child: Column(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  children: [
                                    Text("Welcome Home,", style: TextStyle(color: context.palette.textSub, fontSize: 14)),
                                    Text(
                                      _greetingName,
                                      maxLines: 1,
                                      overflow: TextOverflow.ellipsis,
                                      style: TextStyle(color: context.palette.textMain, fontSize: 28, fontWeight: FontWeight.bold),
                                    ),
                                  ],
                                ),
                              ),
                              _accountMenu(),
                            ],
                          ),
                          const SizedBox(height: 24),
                          Container(
                            padding: const EdgeInsets.all(20),
                            decoration: BoxDecoration(
                              gradient: context.palette.primaryGradient,
                              borderRadius: BorderRadius.circular(24),
                              boxShadow: [BoxShadow(color: context.palette.primary.withValues(alpha: 0.3), blurRadius: 20, offset: const Offset(0, 8))],
                            ),
                            child: Row(
                              mainAxisAlignment: MainAxisAlignment.spaceBetween,
                              children: [
                                _buildStat("Thiết bị", "${devices.length}", Icons.devices_other),
                                _buildStat("Đang bật", "$activeCount", Icons.bolt),
                                _buildStat("Khu vực", "${zoneGroups.where((g) => g.key != unassignedKey).length}", Icons.meeting_room),
                              ],
                            ),
                          ).animate().fade(duration: 500.ms).slideY(begin: 0.2),
                        ],
                      ),
                    ),
                  ),

                  if (devices.isEmpty && !isLoading)
                    SliverFillRemaining(
                      child: Center(child: Text("Không có dữ liệu thiết bị", style: TextStyle(color: context.palette.textSub))),
                    )
                  else ...[
                    if (_scenes.isNotEmpty || widget.profile.canEditScenes)
                      SliverToBoxAdapter(
                        child: Padding(padding: const EdgeInsets.only(bottom: 16), child: _scenesRow()),
                      ),
                    if (zoneGroups.length > 1)
                      SliverToBoxAdapter(
                        child: Padding(padding: const EdgeInsets.only(bottom: 8), child: _zoneChips(zoneGroups)),
                      ),
                    if (canReorder && devices.length > 1)
                      SliverToBoxAdapter(
                        child: Padding(
                          padding: const EdgeInsets.only(left: 24, right: 24, bottom: 4),
                          child: Row(
                            children: [
                              Icon(Icons.drag_indicator, size: 14, color: context.palette.textSub),
                              const SizedBox(width: 4),
                              Text("Kéo biểu tượng ⋮⋮ bên phải thẻ để sắp xếp", style: TextStyle(color: context.palette.textSub, fontSize: 11)),
                            ],
                          ),
                        ),
                      ),
                    SliverReorderableList(
                      itemCount: shown.length,
                      onReorderItem: _onReorder,
                      // Thẻ nổi lên gọn gàng (bo góc + đổ bóng) khi đang kéo.
                      proxyDecorator: (child, index, animation) => Material(
                        color: Colors.transparent,
                        elevation: 8,
                        shadowColor: Colors.black54,
                        borderRadius: BorderRadius.circular(24),
                        child: child,
                      ),
                      itemBuilder: (context, index) {
                        final device = shown[index];
                        // Key ổn định theo id (PK) để list giữ đúng state card khi đổi chỗ.
                        // CHỈ kéo bằng tay cầm riêng (drag handle) — không bọc cả thẻ, tránh
                        // xung đột cử chỉ với nút/switch bên trong (gây message lỗi khi nhấn giữ).
                        return Padding(
                          key: ValueKey('${device['id']}'),
                          padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 8),
                          child: SmartDeviceCard(
                            device: device,
                            baseUrl: baseUrl,
                            isOffline: isOffline, // Truyền trạng thái mạng vào Card
                            // Poll trạng thái CHỈ khi tab Home hiển thị + app ở foreground.
                            pollingEnabled: widget.isVisible && _appActive,
                            onToggle: (val) => _toggleDeviceState(device, val),
                            onStatusChanged: (isOn) => _onDeviceStatusChanged(device, isOn),
                            canSetupDoor: widget.profile.canAdmin,
                            dragHandle: canReorder
                                ? ReorderableDragStartListener(
                                    index: index,
                                    child: Padding(
                                      padding: const EdgeInsets.all(4),
                                      child: Icon(Icons.drag_indicator, color: context.palette.textSub, size: 22),
                                    ),
                                  )
                                : null,
                          ),
                        );
                      },
                    ),
                  ],
                  const SliverToBoxAdapter(child: SizedBox(height: 100)),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildStat(String label, String value, IconData icon) {
    return Column(
      children: [
        Icon(icon, color: Colors.white70, size: 20),
        const SizedBox(height: 8),
        Text(value, style: const TextStyle(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 16)),
        Text(label, style: const TextStyle(color: Colors.white70, fontSize: 12)),
      ],
    );
  }
}

// COMPONENT: THẺ THIẾT BỊ
class SmartDeviceCard extends StatefulWidget {
  final dynamic device;
  final String baseUrl;
  final bool isOffline;
  final bool pollingEnabled; // false khi tab ẩn / app ở nền -> dừng poll 6s
  final Function(bool) onToggle;
  final Function(bool)? onStatusChanged; // báo trạng thái THẬT về parent (đếm "Đang bật")
  final Widget? dragHandle; // tay cầm kéo-thả (null nếu không cho sắp xếp)
  final bool canSetupDoor; // chủ nhà: hiện nút ⚙ hiệu chỉnh cửa / preset %

  const SmartDeviceCard({
    super.key,
    required this.device,
    required this.baseUrl,
    required this.isOffline,
    required this.onToggle,
    this.pollingEnabled = true,
    this.onStatusChanged,
    this.dragHandle,
    this.canSetupDoor = false,
  });

  @override
  State<SmartDeviceCard> createState() => _SmartDeviceCardState();
}

class _SmartDeviceCardState extends State<SmartDeviceCard> {
  Map<String, dynamic>? _status; // trạng thái THẬT từ backend (nếu có)
  bool _sending = false;         // đang gửi lệnh -> chặn double-tap
  String? _pendingMode;          // mode vừa bấm (tô sáng lạc quan trước khi có trạng thái thật)
  DateTime? _pendingSince;       // thời điểm set _pendingMode (để timeout tránh kẹt highlight)
  Timer? _pollTimer;             // poll DỰ PHÒNG — chỉ chạy khi /ws không live

  // Thời gian thực (/ws): thẻ chỉ nghe sự kiện của CHÍNH thiết bị mình ⇒ sự
  // kiện chỉ rebuild thẻ này, không rebuild cả Dashboard.
  final RealtimeService _rt = RealtimeService.instance;
  StreamSubscription<DeviceEvent>? _rtSub;
  bool _rtLive = false;
  // Giờ MÁY CHỦ lúc đọc ra `_status` — chặn kết quả cũ về muộn ghi đè bản mới.
  int? _statusAtMs;
  DateTime? _lastRefreshAt;

  // Giữ tô sáng lạc quan tối đa 10s: nếu cloud vẫn chưa xác nhận thì thôi giữ
  // (tránh kẹt highlight sai khi lệnh thật sự không ăn).
  static const Duration _pendingTimeout = Duration(seconds: 10);

  String get _brand => widget.device['brand'].toString().toLowerCase();
  String get _id => widget.device['id'].toString();
  String get _name => widget.device['name'].toString();

  DeviceType get _type => deviceTypeOf(_name, category: widget.device['category'] as String?);
  bool get _isAirPurifier => _type == DeviceType.airPurifier;
  bool get _isFeeder => _type == DeviceType.feeder;
  bool get _isCurtain => _type == DeviceType.curtain;
  bool get _isSwitch => _type == DeviceType.powerSwitch;

  // Máy bơm cũng poll: biết nó ĐANG CHẠY hay không là thông tin quan trọng
  // (có thể bị bật/tắt từ app Tuya hay nút vật lý).
  bool get _needsStatus => _isAirPurifier || _isCurtain || _isSwitch;

  @override
  void initState() {
    super.initState();
    _rtLive = _rt.isLive;
    _rtSub = _rt.eventsFor(_id).listen(_onRealtimeEvent);
    _rt.status.addListener(_onRealtimeStatus);
    // Máy lọc & cửa: poll trạng thái thật 6s KHI /ws không live. Máy cho ăn chỉ
    // đọc khi hiện lên + sau khi bấm cho ăn (tiết kiệm quota API Tuya).
    if (_needsStatus || _isFeeder) _refreshStatus();
    if (_needsStatus) _setPolling(_shouldPoll);
  }

  /// Poll 6s chỉ khi thẻ đang hiển thị VÀ /ws không live (dự phòng). /ws live
  /// thì máy chủ tự đọc định kỳ + đẩy thay đổi về, mọi máy dùng chung.
  bool get _shouldPoll => widget.pollingEnabled && !_rtLive;

  @override
  void didUpdateWidget(covariant SmartDeviceCard oldWidget) {
    super.didUpdateWidget(oldWidget);
    // Tab ẩn / app vào nền -> dừng poll; hiển thị lại -> refresh ngay + poll tiếp.
    // /ws đang live thì sự kiện đã giữ thẻ đúng trong lúc ẩn -> khỏi đọc lại.
    if (widget.pollingEnabled != oldWidget.pollingEnabled) {
      if (widget.pollingEnabled && !_rtLive && (_needsStatus || _isFeeder)) _refreshStatus();
      if (_needsStatus) _setPolling(_shouldPoll);
    }
  }

  void _onRealtimeStatus() {
    final live = _rt.isLive;
    if (!mounted || live == _rtLive) return;
    _rtLive = live;
    // Vừa nối (lại): đồng bộ 1 lần — sự kiện trong lúc mất kết nối đã bị lỡ.
    // Vừa đọc (< 5s, vd. lúc mở app) thì thôi.
    final recent = _lastRefreshAt != null &&
        DateTime.now().difference(_lastRefreshAt!) < const Duration(seconds: 5);
    if (live && !recent && (_needsStatus || _isFeeder)) _refreshStatus();
    if (_needsStatus) _setPolling(_shouldPoll);
  }

  void _onRealtimeEvent(DeviceEvent e) {
    // Chỉ `device.status_changed` mang trạng thái; offline/online đi kèm nó.
    final s = e.state;
    if (s == null || !mounted || widget.isOffline) return;
    _applyStatus(s, e.readAtMs);
  }

  // Bật/tắt vòng poll DỰ PHÒNG (khi /ws không live). Thiết bị Tuya (cửa, máy bơm) 30s: mỗi nhịp
  // là 1 call Tuya Cloud trên MỖI điện thoại đang mở app — gói Trial có quota.
  // Sau lệnh vẫn đọc fresh ngay (_refreshAfterCommand). Máy lọc giữ 6s.
  void _setPolling(bool enabled) {
    _pollTimer?.cancel();
    final every = Duration(seconds: (_isCurtain || _isSwitch) ? 30 : 6);
    _pollTimer = enabled ? Timer.periodic(every, (_) => _refreshStatus()) : null;
  }

  @override
  void dispose() {
    _pollTimer?.cancel();
    _rtSub?.cancel();
    _rt.status.removeListener(_onRealtimeStatus);
    super.dispose();
  }

  /// Suy ra "modeValue tương đương" từ trạng thái THẬT, để đối chiếu với
  /// _pendingMode (mode vừa bấm). Trả null nếu không xác định được.
  String? _currentModeValue(Map<String, dynamic> s) {
    if (_isCurtain) {
      final ds = '${s['door_state'] ?? ''}'.toLowerCase();
      if (ds == 'partial') return '${s['position']}'; // vừa chạy tới % -> khớp preset vừa bấm
      return const {
        'open': 'open',
        'opening': 'open',
        'closed': 'close',
        'closing': 'close',
        'stopped': 'stop',
      }[ds];
    }
    if (_isAirPurifier) {
      // PurifierStep.mode: off/on -> null; low->'1', med->'2', high->'3', auto, sleep.
      return PurifierCycle.steps[PurifierCycle.indexFromStatus(s)].mode;
    }
    return null;
  }

  Future<void> _refreshStatus({bool fresh = false}) async {
    if (widget.isOffline || !mounted) return;
    _lastRefreshAt = DateTime.now();
    final r = await DeviceApi.fetchStatusStamped(_brand, _id, fresh: fresh);
    if (!mounted) return;
    _applyStatus(r?.data, r?.readAtMs);
  }

  /// Áp trạng thái THẬT — từ HTTP (poll, đọc sau lệnh) hoặc từ /ws. `raw` null
  /// = đọc lỗi (giữ trạng thái cũ, chỉ xét hết hạn tô sáng lạc quan).
  void _applyStatus(Map<String, dynamic>? raw, int? readAtMs) {
    // Kết quả bắt đầu đọc TRƯỚC trạng thái đang hiện (vd. poll HTTP chậm về
    // sau sự kiện /ws) là bản cũ -> bỏ, không cho nhảy ngược.
    final s = (raw != null && isFresherStatus(readAtMs, _statusAtMs)) ? raw : null;
    setState(() {
      if (s != null) {
        _status = s;
        if (readAtMs != null) _statusAtMs = readAtMs;
      }
      // Chỉ bỏ tô sáng lạc quan khi trạng thái thật ĐÃ KHỚP mode vừa bấm
      // (cloud xác nhận), hoặc đã quá hạn chờ. Nếu chưa khớp -> GIỮ highlight
      // để không nhảy về mode cũ khi cloud chưa kịp propagate.
      if (_pendingMode != null) {
        // Cửa "c20" (đóng chừa) khớp vị trí 20 như "20".
        final want = doorPercentOf(_pendingMode)?.toString() ?? _pendingMode;
        final matched = s != null && _currentModeValue(s) == want;
        final expired = _pendingSince != null &&
            DateTime.now().difference(_pendingSince!) >= _pendingTimeout;
        if (matched || expired) {
          _pendingMode = null;
          _pendingSince = null;
        }
      }
    });
    // Báo trạng thái ON/OFF thật về parent để header đếm "Đang bật" chính xác.
    if (s != null) {
      widget.onStatusChanged?.call('${s['status']}'.toUpperCase() == 'ON');
    }
  }

  /// Sau khi gửi lệnh: poll lại nhiều nhịp (đọc FRESH bỏ cache) tới khi trạng
  /// thái thật khớp mode vừa bấm, bắt kịp độ trễ propagation của cloud.
  Future<void> _refreshAfterCommand() async {
    final hadPending = _pendingMode != null;
    const delays = [
      Duration(milliseconds: 700),
      Duration(milliseconds: 1300),
      Duration(seconds: 2),
      Duration(seconds: 3),
    ];
    for (var i = 0; i < delays.length; i++) {
      await Future.delayed(delays[i]);
      if (!mounted) return;
      await _refreshStatus(fresh: true);
      // Có pending: dừng sớm khi cloud đã xác nhận (reconcile xong).
      if (hadPending && _pendingMode == null) return;
      // Không pending (switch on/off): chỉ cần vài nhịp, tránh khóa switch quá lâu.
      if (!hadPending && i >= 1) return;
    }
  }

  void _snack(String msg, Color color) {
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(content: Text(msg), backgroundColor: color, duration: const Duration(seconds: 3)),
    );
  }

  Future<void> _sendMode(String label, String modeValue) async {
    if (widget.isOffline) {
      _snack("Không thể điều khiển khi mất kết nối!", Colors.redAccent);
      return;
    }
    if (_sending) return; // chặn double-tap: đang gửi lệnh trước đó

    // Tô sáng ngay nút vừa bấm (lạc quan) để phản hồi tức thì, không đợi round-trip.
    setState(() {
      _sending = true;
      _pendingMode = modeValue;
      _pendingSince = DateTime.now();
    });
    try {
      final err = await DeviceApi.sendMode(_brand, _id, modeValue);
      if (!mounted) return;
      if (err == null) {
        _snack('Đã chọn: $label', context.palette.primary);
        _refreshAfterCommand(); // reconcile trạng thái thật (có lặp lại vài nhịp)
      } else {
        setState(() {
          _pendingMode = null; // bỏ tô sáng lạc quan khi lệnh thất bại
          _pendingSince = null;
        });
        _snack(err, Colors.redAccent);
      }
    } finally {
      if (mounted) setState(() => _sending = false);
    }
  }

  Future<void> _openDoorSetup() async {
    final cfg = await Navigator.push<Map<String, dynamic>>(
      context,
      MaterialPageRoute(builder: (_) => DoorSetupScreen(device: Map<String, dynamic>.from(widget.device as Map))),
    );
    if (cfg != null && mounted) setState(() => widget.device['door_config'] = cfg);
  }

  Future<void> _pickRunFor() async {
    final minutes = await showModalBottomSheet<int>(
      context: context,
      backgroundColor: context.palette.surface,
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.all(16),
          child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text('Bật $_name trong', style: TextStyle(color: ctx.palette.textMain, fontWeight: FontWeight.bold, fontSize: 16)),
            const SizedBox(height: 12),
            Wrap(spacing: 8, runSpacing: 8, children: [
              for (final m in const [15, 30, 45, 60, 90])
                ActionChip(label: Text('$m phút'), onPressed: () => Navigator.pop(ctx, m)),
            ]),
          ]),
        ),
      ),
    );
    if (minutes != null) await _runFor(minutes);
  }

  /// Bật ngay + tạo lịch 1 lần TẮT sau [minutes] — dùng lại hạ tầng Hẹn giờ
  /// (nằm trong DB nên vẫn tắt dù app đóng / server khởi động lại).
  Future<void> _runFor(int minutes) async {
    // Lịch backend chạy theo giờ Việt Nam -> tính theo UTC+7, không theo múi giờ máy.
    final vn = DateTime.now().toUtc().add(Duration(hours: 7, minutes: minutes));
    // Làm tròn LÊN phút: scheduler bắn trong [HH:MM, +120s).
    final end = DateTime.utc(vn.year, vn.month, vn.day, vn.hour, vn.minute).add(const Duration(minutes: 1));
    final hhmm = '${end.hour.toString().padLeft(2, '0')}:${end.minute.toString().padLeft(2, '0')}';
    setState(() => _sending = true);
    try {
      final err = await DeviceApi.sendAction(_brand, _id, 'on');
      if (!mounted) return;
      if (err != null) {
        _snack(err, Colors.redAccent);
        return;
      }
      final schedErr = await ScheduleApi.createSchedule(
        name: '$_name: tự tắt sau $minutes phút',
        brand: _brand,
        deviceId: _id,
        actionType: 'off',
        time: hhmm,
        days: '${end.weekday - 1}', // Dart 1=Thứ 2 -> backend 0=Thứ 2
        oneShot: true,
      );
      if (!mounted) return;
      _snack(schedErr == null ? 'Đã bật — tự tắt lúc $hhmm' : 'Đã bật nhưng KHÔNG hẹn được giờ tắt: $schedErr',
          schedErr == null ? Colors.green : Colors.orangeAccent);
      _refreshAfterCommand();
    } finally {
      if (mounted) setState(() => _sending = false);
    }
  }

  Widget _buildModeButton(String label, String modeValue, Color glowColor, {bool selected = false, bool enabled = true}) {
    return ActionChip(
      label: Text(
        label,
        style: TextStyle(
          fontSize: 12,
          fontWeight: FontWeight.w600,
          color: selected ? Colors.white : (enabled ? context.palette.textMain : context.palette.textSub),
        ),
      ),
      backgroundColor: selected ? glowColor : context.palette.surface,
      side: BorderSide(color: glowColor.withValues(alpha: selected ? 0.9 : 0.3), width: 1),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
      onPressed: enabled ? () => _sendMode(label, modeValue) : null,
    );
  }

  @override
  Widget build(BuildContext context) {
    // Trạng thái bật/tắt: ưu tiên trạng thái THẬT nếu đã lấy được.
    bool isActive = _status != null
        ? '${_status!['status']}'.toUpperCase() == 'ON'
        : (widget.device['is_active'] == true);

    Color glowColor = context.palette.primary;
    IconData icon = Icons.device_hub;

    if (_isAirPurifier) { glowColor = context.palette.cyan; icon = Icons.air; }
    if (_isFeeder) { glowColor = context.palette.purple; icon = Icons.pets; }
    if (_isCurtain) { glowColor = context.palette.success; icon = Icons.blinds; }
    if (_isSwitch) { glowColor = context.palette.cyan; icon = Icons.water_drop; }

    // ----- Trạng thái cửa (để đổi icon/nhãn + tô sáng nút đang hoạt động) -----
    final String doorState = '${_status?['door_state'] ?? 'unknown'}'.toLowerCase();
    String? statusLabel;
    if (_isCurtain && _status != null) {
      icon = (doorState == 'closed' || doorState == 'closing') ? Icons.blinds_closed : Icons.blinds;
      statusLabel = {
        'open': 'Đang mở',
        'opening': 'Đang mở...',
        'closed': 'Đã đóng',
        'closing': 'Đang đóng...',
        'stopped': 'Đã dừng',
        'partial': _status!['position'] != null ? 'Mở ${_status!['position']}%' : 'Mở một phần',
      }[doorState];
    }
    // % đang chọn: preset vừa bấm (lạc quan) hoặc vị trí backend vừa đưa cửa tới.
    // Đang chờ: so đúng mode (phân biệt "20"/"c20"); không chờ: so % vị trí.
    bool doorPresetActive(DoorPreset p) => _pendingMode != null
        ? _pendingMode == p.modeValue
        : doorState == 'partial' && '${_status?['position']}' == '${p.percent}';
    // Nút cửa đang hoạt động (để tô sáng): ưu tiên lệnh vừa bấm (lạc quan),
    // nếu chưa có thì suy từ trạng thái thật. KHÔNG khóa nút nào -> luôn bấm được
    // (backend đã tự chèn 'stop' trước khi đảo chiều nên an toàn).
    final String? activeDoorMode = (_pendingMode != null && const ['open', 'close', 'stop'].contains(_pendingMode))
        ? _pendingMode
        : const {
            'open': 'open',
            'opening': 'open',
            'closed': 'close',
            'closing': 'close',
            'stopped': 'stop',
          }[doorState];

    // ----- Máy lọc: xác định chip mode đang chạy để highlight + nhãn trạng thái -----
    final int purifierIndex = _isAirPurifier ? PurifierCycle.indexFromStatus(_status) : 0;
    // Ưu tiên mode vừa bấm (lạc quan) để tô sáng ngay, rồi mới reconcile theo trạng thái thật.
    final String purifierKey = _pendingMode != null
        ? (const {'1': 'low', '2': 'med', '3': 'high', 'auto': 'auto', 'sleep': 'sleep'}[_pendingMode]
            ?? PurifierCycle.steps[purifierIndex].key)
        : PurifierCycle.steps[purifierIndex].key;
    if (_isAirPurifier && _status != null) {
      final bool purifierOn = '${_status!['status']}'.toUpperCase() == 'ON';
      statusLabel = purifierOn ? 'Đang chạy: ${PurifierCycle.steps[purifierIndex].label}' : 'Đã tắt';
    }

    // ----- Máy cho ăn: online/offline + đang nhả hạt (máy không báo mức hạt/pin) -----
    if (_isFeeder && _status != null) {
      final bool feederOnline = '${_status!['status']}'.toUpperCase() == 'ON';
      final lastFeed = _status!['last_feed'];
      statusLabel = !feederOnline
          ? 'Mất kết nối'
          : _status!['feed_state'] == 'feeding'
              ? 'Đang nhả hạt...'
              : (lastFeed is int && lastFeed > 0 ? 'Sẵn sàng • lần trước $lastFeed phần' : 'Sẵn sàng');
    }

    if (_isSwitch && _status != null) {
      statusLabel = const {'ON': 'Đang chạy', 'OFF': 'Đã tắt'}['${_status!['status']}'.toUpperCase()]
          ?? 'Mất kết nối';
    }
    // Backend báo lý do mất kết nối (vd "Tuya 28841004: ..." khi gói Tuya Cloud
    // hết hạn) -> hiện thẳng, đừng để người dùng đoán.
    if (_status?['error'] != null) statusLabel = '${_status!['error']}';

    bool showSwitch = !_isFeeder && !_isCurtain;

    return AnimatedContainer(
      duration: const Duration(milliseconds: 300),
      padding: const EdgeInsets.all(20),
      decoration: BoxDecoration(
        color: context.palette.card,
        borderRadius: BorderRadius.circular(24),
        border: Border.all(color: isActive ? glowColor.withValues(alpha: 0.5) : context.palette.outline, width: 1.5),
        boxShadow: isActive ? [BoxShadow(color: glowColor.withValues(alpha: 0.15), blurRadius: 20, spreadRadius: 2)] : [],
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Container(
                padding: const EdgeInsets.all(12),
                decoration: BoxDecoration(color: isActive ? glowColor.withValues(alpha: 0.2) : context.palette.surface, shape: BoxShape.circle),
                child: Icon(icon, color: isActive ? glowColor : context.palette.textSub, size: 24),
              ),
              const SizedBox(width: 16),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(_name, style: TextStyle(color: context.palette.textMain, fontWeight: FontWeight.bold, fontSize: 16)),
                    Text(
                      statusLabel ?? widget.device['brand'].toString().toUpperCase(),
                      style: TextStyle(color: statusLabel != null ? glowColor : context.palette.textSub, fontSize: 12),
                    ),
                  ],
                ),
              ),
              if (showSwitch)
                Switch.adaptive(
                  value: isActive,
                  activeTrackColor: glowColor,
                  onChanged: (widget.isOffline || _sending)
                      ? null
                      : (v) {
                          setState(() => _sending = true);
                          widget.onToggle(v);
                          // Reconcile trạng thái thật + mở khóa switch sau khi cloud kịp cập nhật.
                          _refreshAfterCommand().whenComplete(() {
                            if (mounted) setState(() => _sending = false);
                          });
                        },
                ),
              if (widget.dragHandle != null) ...[
                const SizedBox(width: 4),
                widget.dragHandle!,
              ],
            ],
          ),
          const SizedBox(height: 16),
          // PM2.5 từ cảm biến của máy (có cả khi máy tắt; backend cũ/máy không cảm biến thì ẩn).
          if (_isAirPurifier && airQualityOf(_status) != null) ...[
            AirQualityBadge(airQualityOf(_status)!),
            const SizedBox(height: 12),
          ],
          if (_isAirPurifier)
            Wrap(spacing: 8.0, runSpacing: 8.0, children: [
              _buildModeButton('Thấp', '1', glowColor, selected: purifierKey == 'low'),
              _buildModeButton('TB', '2', glowColor, selected: purifierKey == 'med'),
              _buildModeButton('Cao', '3', glowColor, selected: purifierKey == 'high'),
              _buildModeButton('Auto', 'auto', glowColor, selected: purifierKey == 'auto'),
              _buildModeButton('Sleep', 'sleep', glowColor, selected: purifierKey == 'sleep'),
            ]),
          if (_isFeeder)
            Wrap(spacing: 8.0, runSpacing: 8.0, children: [
              _buildModeButton('Nhả 1 phần', '1', glowColor),
              _buildModeButton('Nhả 2 phần', '2', glowColor),
              _buildModeButton('Nhả 3 phần', '3', glowColor),
            ]),
          if (_isCurtain)
            Wrap(spacing: 8.0, runSpacing: 8.0, children: [
              _buildModeButton('Mở cửa', 'open', glowColor, selected: activeDoorMode == 'open'),
              _buildModeButton('Dừng', 'stop', Colors.redAccent, selected: activeDoorMode == 'stop'),
              _buildModeButton('Đóng cửa', 'close', glowColor, selected: activeDoorMode == 'close'),
              for (final p in doorPresetsOf(widget.device as Map))
                _buildModeButton('${p.name} • ${p.shortLabel}', p.modeValue, glowColor,
                    selected: doorPresetActive(p)),
              if (widget.canSetupDoor)
                ActionChip(
                  avatar: Icon(Icons.tune, size: 16, color: glowColor),
                  label: Text(doorConfigOf(widget.device as Map) == null ? 'Hiệu chỉnh mở %' : 'Cài đặt',
                      style: TextStyle(fontSize: 12, color: context.palette.textMain)),
                  backgroundColor: context.palette.surface,
                  side: BorderSide(color: glowColor.withValues(alpha: 0.3)),
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                  onPressed: _openDoorSetup,
                ),
            ]),
          if (_isSwitch || _isAirPurifier) ...[
            if (_isAirPurifier) const SizedBox(height: 8),
            ActionChip(
              avatar: Icon(Icons.timer_outlined, size: 16, color: glowColor),
              label: Text('Bật trong...', style: TextStyle(fontSize: 12, color: context.palette.textMain)),
              backgroundColor: context.palette.surface,
              side: BorderSide(color: glowColor.withValues(alpha: 0.3)),
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
              onPressed: (widget.isOffline || _sending) ? null : _pickRunFor,
            ),
          ],

        ],
      ),
    );
  }
}
