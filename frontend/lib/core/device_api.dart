import 'dart:convert';
import 'package:http/http.dart' as http;

import 'api_http.dart';
import 'auth_service.dart';
import 'config.dart';

/// Lớp helper dùng CHUNG cho việc gọi API điều khiển & đọc trạng thái thiết bị.
/// Được tái dùng bởi Dashboard (SmartDeviceCard) và Home Widget để tránh lặp code.
class DeviceApi {
  static const String baseUrl = AppConfig.baseUrl;
  static const Duration _timeout = AppConfig.apiTimeout;

  /// Header xác thực. Trả {} khi chưa đăng nhập để request vẫn đi — backend
  /// đang chạy xác thực TẮT thì vẫn phục vụ bình thường; nếu BẬT thì trả 401
  /// và `_check401` sẽ đưa người dùng về màn đăng nhập.
  static Future<Map<String, String>> _headers() async {
    try {
      return await AuthService.headers();
    } on NotAuthenticatedException {
      return const {};
    }
  }

  /// 401 = phiên chết -> đăng xuất. KHÔNG áp dụng cho 403: 403 là "chờ chủ nhà
  /// duyệt" hoặc "ngoài khu được cấp", đăng xuất ở đó là sai và gây khó chịu.
  static void _check401(http.Response res) {
    if (res.statusCode == 401) AuthService.handleUnauthorized();
  }

  /// Lấy trạng thái THẬT của thiết bị từ backend (query phần cứng).
  /// Trả về map data (vd {status, mode, speed} cho máy lọc; {door_state, position}
  /// cho cửa) hoặc null nếu lỗi.
  static Future<Map<String, dynamic>?> fetchStatus(String brand, String deviceId, {bool fresh = false}) async =>
      (await fetchStatusStamped(brand, deviceId, fresh: fresh))?.data;

  /// Như [fetchStatus], kèm `readAtMs` = giờ MÁY CHỦ lúc bắt đầu đọc (null với
  /// backend cũ). Dùng để so với sự kiện /ws: kết quả CŨ về muộn không được
  /// ghi đè trạng thái mới hơn đã nhận qua /ws.
  static Future<({Map<String, dynamic> data, int? readAtMs})?> fetchStatusStamped(
      String brand, String deviceId, {bool fresh = false}) async {
    try {
      // fresh=true -> bỏ qua cache backend (dùng sau lệnh điều khiển để bắt kịp
      // trạng thái mới nhất từ cloud, tránh đọc trúng bản cache cũ).
      final q = fresh ? '?fresh=1' : '';
      final res = await ApiHttp.client
          .get(Uri.parse('$baseUrl/api/devices/$brand/$deviceId/status$q'),
              headers: await _headers())
          .timeout(_timeout);
      _check401(res);
      if (res.statusCode == 200) {
        final body = json.decode(utf8.decode(res.bodyBytes));
        if (body['status'] == 'success') {
          final at = body['read_at_ms'];
          return (
            data: Map<String, dynamic>.from(body['data'] ?? {}),
            readAtMs: at is num ? at.toInt() : null,
          );
        }
      }
    } catch (_) {
      // Nuốt lỗi: caller tự xử lý null (offline / không hỗ trợ status).
    }
    return null;
  }

  /// Lấy danh sách thiết bị từ backend. Trả về list map hoặc null nếu lỗi.
  /// [timeout] dài hơn cho lần tải đầu lúc mở app (Render cold start 30-50s).
  static Future<List<Map<String, dynamic>>?> fetchDevices({Duration timeout = _timeout}) async {
    try {
      final res = await ApiHttp.client
          .get(Uri.parse('$baseUrl/api/devices'), headers: await _headers())
          .timeout(timeout);
      _check401(res);
      if (res.statusCode == 200) {
        final body = json.decode(utf8.decode(res.bodyBytes));
        if (body['status'] == 'success') {
          final list = (body['data'] as List?) ?? [];
          return list.map((e) => Map<String, dynamic>.from(e as Map)).toList();
        }
      }
    } catch (_) {
      // Nuốt lỗi: caller tự xử lý null.
    }
    return null;
  }

  /// null = lệnh thành công; ngược lại là lý do lỗi để hiện cho người dùng.
  /// Backend trả HTTP 200 kèm {status:"success"|"error", message} — lệnh thất
  /// bại (vd "Tuya 28841004: ..." khi gói Tuya Cloud hết hạn) vẫn là 200 nên
  /// phải đọc body.
  static String? _error(http.Response res) {
    try {
      final body = json.decode(utf8.decode(res.bodyBytes));
      if (res.statusCode == 200 && body['status'] == 'success') return null;
      return '${body['message'] ?? body['detail'] ?? 'Lỗi máy chủ (${res.statusCode})'}';
    } catch (_) {
      return 'Lỗi máy chủ (${res.statusCode})';
    }
  }

  static Future<String?> _control(String path) async {
    try {
      final res = await ApiHttp.client
          .get(Uri.parse('$baseUrl$path'), headers: await _headers())
          .timeout(_timeout);
      _check401(res);
      return _error(res);
    } catch (_) {
      return 'Không kết nối được máy chủ';
    }
  }

  /// Gửi lệnh bật/tắt (action = 'on' | 'off'). null = OK, khác null = lý do lỗi.
  /// `via` = nơi bấm ('app' | 'widget') — backend ghi vào Lịch sử.
  static Future<String?> sendAction(String brand, String deviceId, String action, {String via = 'app'}) =>
      _control('/api/test-control/$brand/$deviceId?action=$action&via=$via');

  /// Gửi lệnh đổi chế độ (mode = '1'|'2'|'3'|'auto'|'sleep' cho lọc; 'open'|'close'|'stop'
  /// hoặc '1'..'99' (% mở) cho cửa; số phần cho máy cho ăn). null = OK.
  static Future<String?> sendMode(String brand, String deviceId, String mode, {String via = 'app'}) =>
      _control('/api/test-control/$brand/$deviceId/mode?mode=$mode&via=$via');
}

/// Một bước trong vòng xoay chế độ của máy lọc không khí.
class PurifierStep {
  final String key; // định danh trạng thái (dùng để suy icon)
  final String label; // hiển thị cho người dùng
  final String kind; // 'off' | 'on' | 'mode'
  final String? mode; // mode gửi khi kind == 'mode'
  const PurifierStep(this.key, this.label, this.kind, [this.mode]);
}

/// Logic vòng xoay chế độ máy lọc (dùng chung cho card & shortcut).
/// Thứ tự: Tắt → Bật → Lọc thấp → Lọc TB → Lọc cao → Auto → Ngủ → (quay lại Tắt).
class PurifierCycle {
  static const List<PurifierStep> steps = [
    PurifierStep('off', 'Tắt', 'off'),
    PurifierStep('on', 'Bật (Mở)', 'on'),
    PurifierStep('low', 'Lọc Thấp', 'mode', '1'),
    PurifierStep('med', 'Lọc TB', 'mode', '2'),
    PurifierStep('high', 'Lọc Cao', 'mode', '3'),
    PurifierStep('auto', 'Lọc Auto', 'mode', 'auto'),
    PurifierStep('sleep', 'Lọc Ngủ', 'mode', 'sleep'),
  ];

  /// Suy ra chỉ số bước hiện tại từ trạng thái backend trả về.
  /// status: 'ON'/'OFF'; mode: 'auto'/'sleep'/'manual'; speed/fan_level: 1..3.
  static int indexFromStatus(Map<String, dynamic>? status) {
    if (status == null) return 0;
    final on = '${status['status']}'.toUpperCase() == 'ON';
    if (!on) return 0; // Tắt
    final mode = '${status['mode']}'.toLowerCase();
    if (mode == 'auto') return 5;
    if (mode == 'sleep') return 6;
    final speed = '${status['speed'] ?? status['fan_level']}';
    if (speed == '1') return 2;
    if (speed == '2') return 3;
    if (speed == '3') return 4;
    return 1; // đang bật nhưng chưa rõ tốc độ
  }

  static PurifierStep next(int currentIndex) {
    final nextIndex = (currentIndex + 1) % steps.length;
    return steps[nextIndex];
  }

  /// Thực thi 1 bước lên backend. null = OK.
  static Future<String?> apply(String brand, String deviceId, PurifierStep step, {String via = 'app'}) {
    switch (step.kind) {
      case 'off':
        return DeviceApi.sendAction(brand, deviceId, 'off', via: via);
      case 'on':
        return DeviceApi.sendAction(brand, deviceId, 'on', via: via);
      case 'mode':
        return DeviceApi.sendMode(brand, deviceId, step.mode!, via: via);
      default:
        return Future.value('Bước không hợp lệ');
    }
  }
}
