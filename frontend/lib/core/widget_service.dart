import 'package:home_widget/home_widget.dart';

import 'device_api.dart';
import 'device_status.dart';
import 'device_type.dart';

/// Loại nút trên widget. GIỮ NGUYÊN chuỗi: URI `smarthome://action?type=...` của
/// widget đã đặt trên màn hình chính đang mang các giá trị này.
class _WidgetAction {
  static const String purifierCycle = 'purifier_cycle';
  static const String feederFeed = 'feeder_feed';
  static const String doorToggle = 'door_toggle';
}

/// Tên đầy đủ của AppWidgetProvider phía Android (khớp package + class).
const String _androidWidgetProvider = 'com.example.frontend.SmartHomeWidgetProvider';

/// Callback chạy NỀN khi bấm nút trên widget (không mở app).
/// Bắt buộc là hàm top-level + @pragma('vm:entry-point') để isolate nền gọi được.
@pragma('vm:entry-point')
Future<void> widgetBackgroundCallback(Uri? uri) async {
  if (uri == null) return;
  await WidgetService.handleUri(uri);
}

/// Cầu nối giữa app và Home Screen Widget:
/// - Đẩy trạng thái sống của thiết bị lên widget.
/// - Xử lý nút bấm trên widget (chạy nền) rồi cập nhật lại.
class WidgetService {
  /// Gọi 1 lần trong main(): đăng ký callback nền.
  ///
  /// KHÔNG nạp dữ liệu ở đây: Dashboard gọi [refreshAll] ngay sau khi tải được
  /// danh sách thiết bị. Trước đây gọi cả hai ⇒ mỗi lần mở app đọc trạng thái
  /// mọi thiết bị 2 lần, tranh băng thông/máy chủ với chính Dashboard.
  static Future<void> init() async {
    await HomeWidget.registerInteractivityCallback(widgetBackgroundCallback);
  }

  /// Lấy toàn bộ thiết bị + trạng thái, đẩy lên widget rồi yêu cầu vẽ lại.
  /// (Phân loại thiết bị dùng chung device_type.dart với dashboard.)
  static Future<void> refreshAll() async {
    final devices = await DeviceApi.fetchDevices();
    if (devices == null) {
      // Không lấy được: vẫn yêu cầu vẽ lại để giữ dữ liệu cũ.
      await _update();
      return;
    }

    await _clearSlots();
    for (final d in devices) {
      final name = '${d['name']}';
      final brand = '${d['brand']}'.toLowerCase();
      final id = '${d['id']}';
      switch (deviceTypeOf(name, category: d['category'] as String?)) {
        case DeviceType.airPurifier:
          await _fillPurifier(brand, id, name);
        case DeviceType.curtain:
          await _fillCurtain(brand, id, name);
        case DeviceType.feeder:
          await _fillFeeder(brand, id, name);
        case DeviceType.powerSwitch: // widget chỉ có 3 khe cố định
        case DeviceType.unknown:
          break;
      }
    }
    await _update();
  }

  /// Xử lý URI từ nút widget: smarthome://refresh hoặc smarthome://action?type&brand&id
  static Future<void> handleUri(Uri uri) async {
    if (uri.host == 'refresh') {
      await refreshAll();
      return;
    }
    final type = uri.queryParameters['type'] ?? '';
    final brand = uri.queryParameters['brand'] ?? '';
    final id = uri.queryParameters['id'] ?? '';
    if (type.isNotEmpty && brand.isNotEmpty && id.isNotEmpty) {
      await _performAction(type, brand, id);
    }
    await refreshAll();
  }

  static Future<void> _performAction(String type, String brand, String id) async {
    switch (type) {
      case _WidgetAction.purifierCycle:
        final s = await DeviceApi.fetchStatus(brand, id);
        final step = PurifierCycle.next(PurifierCycle.indexFromStatus(s));
        await PurifierCycle.apply(brand, id, step, via: 'widget');
        break;
      case _WidgetAction.doorToggle:
        final s = await DeviceApi.fetchStatus(brand, id);
        final ds = '${s?['door_state']}'.toLowerCase();
        final closed = ds == 'closed' || ds == 'closing';
        await DeviceApi.sendMode(brand, id, closed ? 'open' : 'close', via: 'widget');
        break;
      case _WidgetAction.feederFeed:
        await DeviceApi.sendMode(brand, id, '1', via: 'widget');
        break;
    }
  }

  // ---- Điền dữ liệu từng khe ----
  static Future<void> _fillPurifier(String brand, String id, String name) async {
    final s = await DeviceApi.fetchStatus(brand, id);
    final idx = PurifierCycle.indexFromStatus(s);
    final on = s != null && '${s['status']}'.toUpperCase() == 'ON';
    final base = s == null
        ? 'Không rõ'
        : (on ? 'Đang chạy: ${PurifierCycle.steps[idx].label}' : 'Đã tắt');
    // Chỉ nối thêm TEXT — layout native của widget không đổi.
    final air = airQualityOf(s);
    final label = air == null ? base : '$base • PM2.5 ${air.pm25}';
    await _saveSlot('p', name, label, _WidgetAction.purifierCycle, brand, id);
  }

  static Future<void> _fillCurtain(String brand, String id, String name) async {
    final s = await DeviceApi.fetchStatus(brand, id);
    final ds = '${s?['door_state'] ?? 'unknown'}'.toLowerCase();
    const map = {
      'open': 'Đang mở',
      'opening': 'Đang mở...',
      'closed': 'Đã đóng',
      'closing': 'Đang đóng...',
      'stopped': 'Đã dừng',
      'partial': 'Mở một phần',
    };
    final label = s == null ? 'Không rõ' : (map[ds] ?? 'Không rõ');
    await _saveSlot('c', name, label, _WidgetAction.doorToggle, brand, id);
  }

  static Future<void> _fillFeeder(String brand, String id, String name) async {
    final s = await DeviceApi.fetchStatus(brand, id);
    final online = s != null && '${s['status']}'.toUpperCase() != 'OFFLINE';
    final feeding = s != null && '${s['feed_state']}' == 'feeding';
    final label = s == null
        ? 'Không rõ'
        : (!online ? 'Mất kết nối' : (feeding ? 'Đang nhả hạt...' : 'Sẵn sàng'));
    await _saveSlot('f', name, label, _WidgetAction.feederFeed, brand, id);
  }

  static Future<void> _saveSlot(
    String slot,
    String name,
    String status,
    String type,
    String brand,
    String id,
  ) async {
    await HomeWidget.saveWidgetData<String>('${slot}_visible', '1');
    await HomeWidget.saveWidgetData<String>('${slot}_name', name);
    await HomeWidget.saveWidgetData<String>('${slot}_status', status);
    await HomeWidget.saveWidgetData<String>('${slot}_type', type);
    await HomeWidget.saveWidgetData<String>('${slot}_brand', brand);
    await HomeWidget.saveWidgetData<String>('${slot}_id', id);
  }

  static Future<void> _clearSlots() async {
    for (final slot in ['p', 'c', 'f']) {
      await HomeWidget.saveWidgetData<String>('${slot}_visible', '0');
    }
  }

  static Future<void> _update() async {
    await HomeWidget.updateWidget(qualifiedAndroidName: _androidWidgetProvider);
  }
}
