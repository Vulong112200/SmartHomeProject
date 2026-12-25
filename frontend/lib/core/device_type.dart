/// Phân loại thiết bị — nơi DUY NHẤT chứa logic phân loại.
/// Ưu tiên `category` chủ nhà đặt ở backend (cột devices.category); NULL thì
/// suy từ tên tiếng Việt như cũ. Trước đây logic này bị lặp ở dashboard_tab
/// và widget_service.
/// powerSwitch = công tắc bật/tắt đơn (vd. máy bơm tăng áp qua công tắc Tuya).
enum DeviceType { airPurifier, feeder, curtain, powerSwitch, unknown }

/// Giá trị `category` phía backend (models/device.py DEVICE_CATEGORIES).
/// Thêm loại mới thì phải sửa CẢ HAI nơi.
const Map<String, DeviceType> deviceCategories = {
  'purifier': DeviceType.airPurifier,
  'curtain': DeviceType.curtain,
  'feeder': DeviceType.feeder,
  'switch': DeviceType.powerSwitch,
};

/// Nhãn tiếng Việt cho từng category (dùng ở màn quản trị).
const Map<String, String> deviceCategoryLabels = {
  'purifier': 'Máy lọc không khí',
  'curtain': 'Cửa cuốn / rèm',
  'feeder': 'Máy cho ăn',
  'switch': 'Công tắc (máy bơm...)',
};

DeviceType deviceTypeOf(String name, {String? category}) {
  final byCategory = deviceCategories[category];
  if (byCategory != null) return byCategory;

  final n = name.toLowerCase();
  // Công tắc kiểm TRƯỚC máy cho ăn: "tăng áp" chứa chuỗi "ăn".
  if (n.contains('bơm') || n.contains('tăng áp') || n.contains('công tắc')) {
    return DeviceType.powerSwitch;
  }
  if (n.contains('lọc')) return DeviceType.airPurifier;
  if (n.contains('cửa')) return DeviceType.curtain;
  if (n.contains('mèo') || n.contains('ăn')) return DeviceType.feeder;
  return DeviceType.unknown;
}

/// Một hành động chọn được cho thiết bị (nhãn + giá trị gửi backend).
/// Dùng chung cho form lịch hẹn và form kịch bản. Khớp backend
/// services/device_actions.py (cửa chỉ mở/đóng/dừng, máy cho ăn chỉ nhả hạt).
class DeviceActionOption {
  final String label;
  final String actionType;   // on | off | mode
  final String? actionValue; // đi kèm khi actionType == mode
  const DeviceActionOption(this.label, this.actionType, [this.actionValue]);

  String get key => '$actionType:${actionValue ?? ''}';
}

/// Mức mở tùy chọn của cửa (chủ nhà đặt ở màn Hiệu chỉnh cửa).
/// `close` = preset ĐÓNG ("đóng chừa X%"): không biết vị trí thì backend mở hết
/// rồi đóng xuống; preset MỞ thì đóng hết rồi mở lên. Cả hai dừng ở `percent`.
class DoorPreset {
  final String name;
  final int percent; // % MỞ cuối, 1-99 (0 = đóng hết)
  final bool close;
  const DoorPreset(this.name, this.percent, {this.close = false});

  /// Giá trị mode gửi backend: "30" (mở tới) / "c30" (đóng chừa).
  String get modeValue => close ? 'c$percent' : '$percent';

  /// "mở 30%" / "chừa 30%" — gắn sau tên preset trên nút.
  String get shortLabel => close ? 'chừa $percent%' : 'mở $percent%';
}

/// % đích của mode cửa chạy theo %: "30" hoặc "c30" -> 30; khác -> null.
int? doorPercentOf(String? mode) {
  final m = RegExp(r'^c?([1-9]\d?)$').firstMatch(mode ?? '');
  return m == null ? null : int.parse(m.group(1)!);
}

/// door_config của thiết bị (từ /api/devices); null = cửa chưa hiệu chỉnh.
Map<String, dynamic>? doorConfigOf(Map device) {
  final c = device['door_config'];
  return c is Map ? Map<String, dynamic>.from(c) : null;
}

/// Preset của cửa; rỗng nếu chưa hiệu chỉnh (không chạy tới % được).
List<DoorPreset> doorPresetsOf(Map device) {
  final presets = doorConfigOf(device)?['presets'];
  if (presets is! List) return const [];
  return [
    for (final p in presets)
      if (p is Map) DoorPreset('${p['name']}', (p['percent'] as num).toInt(), close: p['dir'] == 'close'),
  ];
}

/// Danh sách hành động khả dụng theo loại thiết bị. Cửa có thêm các preset %.
List<DeviceActionOption> deviceActionOptions(DeviceType type, {List<DoorPreset> presets = const []}) {
  switch (type) {
    case DeviceType.airPurifier:
      return const [
        DeviceActionOption('Bật', 'on'),
        DeviceActionOption('Tắt', 'off'),
        DeviceActionOption('Lọc Thấp', 'mode', '1'),
        DeviceActionOption('Lọc TB', 'mode', '2'),
        DeviceActionOption('Lọc Cao', 'mode', '3'),
        DeviceActionOption('Lọc Auto', 'mode', 'auto'),
        DeviceActionOption('Lọc Ngủ', 'mode', 'sleep'),
      ];
    case DeviceType.curtain:
      return [
        const DeviceActionOption('Mở cửa', 'mode', 'open'),
        const DeviceActionOption('Đóng cửa', 'mode', 'close'),
        const DeviceActionOption('Dừng cửa', 'mode', 'stop'),
        for (final p in presets) DeviceActionOption('${p.name} (${p.shortLabel})', 'mode', p.modeValue),
      ];
    case DeviceType.feeder:
      return const [
        DeviceActionOption('Nhả 1 phần', 'mode', '1'),
        DeviceActionOption('Nhả 2 phần', 'mode', '2'),
        DeviceActionOption('Nhả 3 phần', 'mode', '3'),
      ];
    case DeviceType.powerSwitch:
    case DeviceType.unknown:
      return const [
        DeviceActionOption('Bật', 'on'),
        DeviceActionOption('Tắt', 'off'),
      ];
  }
}

/// Trạng thái chọn được làm ĐIỀU KIỆN kịch bản theo loại thiết bị:
/// (giá trị gửi backend, nhãn). Khớp `EXPECTED_STATES` của backend
/// services/scene_condition_engine.py. Máy cho ăn: rỗng — "ON" của nó chỉ
/// nghĩa là đang online, không phải đang bật.
List<(String, String)> conditionStateOptions(DeviceType type) {
  switch (type) {
    case DeviceType.curtain:
      return const [('closed', 'Đang đóng'), ('open', 'Đang mở')];
    case DeviceType.feeder:
      return const [];
    case DeviceType.airPurifier:
    case DeviceType.powerSwitch:
    case DeviceType.unknown:
      return const [('on', 'Đang bật'), ('off', 'Đang tắt')];
  }
}

/// Nhãn tiếng Việt cho 1 hành động (dùng cho cả hành động bắt đầu lẫn kết thúc).
String deviceActionLabel(String actionType, String? actionValue, DeviceType type) {
  for (final opt in deviceActionOptions(type)) {
    if (opt.actionType == actionType && opt.actionValue == actionValue) {
      return opt.label;
    }
  }
  // Cửa chạy tới % (preset đã đổi tên/xóa vẫn hiện được).
  final pct = type == DeviceType.curtain ? doorPercentOf(actionValue) : null;
  if (pct != null) return actionValue!.startsWith('c') ? 'Đóng chừa $pct%' : 'Mở tới $pct%';
  // Fallback khi loại thiết bị không xác định được từ tên.
  if (actionType == 'on') return 'Bật';
  if (actionType == 'off') return 'Tắt';
  return 'Chế độ ${actionValue ?? '?'}';
}
