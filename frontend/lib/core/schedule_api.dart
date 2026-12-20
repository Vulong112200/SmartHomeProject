import 'dart:convert';
import 'package:http/http.dart' as http;

import 'auth_service.dart';
import 'config.dart';

/// Một lịch hẹn giờ (khớp bảng `schedules` phía backend).
class Schedule {
  final int id;
  final String name;
  final String brand;
  final String deviceId;
  final String actionType;   // on | off | mode
  final String? actionValue; // 1/2/3/auto/sleep/open/close/stop; null với on/off
  final String time;         // "HH:MM" giờ VN
  final String days;         // CSV 0-6 (0=Thứ2); rỗng = mỗi ngày
  final bool enabled;
  final String? endTime;        // lịch KHOẢNG: giờ kết thúc; null = lịch đơn.
  final String? endActionType;  // endTime < time = khoảng qua đêm (end thuộc hôm sau)
  final String? endActionValue;
  final bool oneShot;           // chạy 1 lần rồi backend tự tắt

  const Schedule({
    required this.id,
    required this.name,
    required this.brand,
    required this.deviceId,
    required this.actionType,
    required this.actionValue,
    required this.time,
    required this.days,
    required this.enabled,
    this.endTime,
    this.endActionType,
    this.endActionValue,
    this.oneShot = false,
  });

  bool get isRange => endTime != null;

  factory Schedule.fromJson(Map<String, dynamic> j) => Schedule(
        id: j['id'] as int,
        name: '${j['name'] ?? ''}',
        brand: '${j['brand']}',
        deviceId: '${j['device_id']}',
        actionType: '${j['action_type']}',
        actionValue: j['action_value']?.toString(),
        time: '${j['time']}',
        days: '${j['days'] ?? ''}',
        enabled: j['enabled'] == true,
        endTime: j['end_time']?.toString(),
        endActionType: j['end_action_type']?.toString(),
        endActionValue: j['end_action_value']?.toString(),
        oneShot: j['one_shot'] == true,
      );
}

/// Helper gọi API Hẹn giờ (song song với DeviceApi).
class ScheduleApi {
  static const String _base = '${AppConfig.baseUrl}/api/schedules';

  /// Header xác thực; {} khi chưa đăng nhập (backend có thể đang chạy mở).
  static Future<Map<String, String>> _headers({bool jsonBody = false}) async {
    try {
      return await AuthService.headers(jsonBody: jsonBody);
    } on NotAuthenticatedException {
      return jsonBody ? const {'Content-Type': 'application/json'} : const {};
    }
  }

  static Future<List<Schedule>?> fetchSchedules() async {
    try {
      final res = await http
          .get(Uri.parse(_base), headers: await _headers())
          .timeout(AppConfig.apiTimeout);
      if (res.statusCode == 401) AuthService.handleUnauthorized();
      if (res.statusCode == 200) {
        final body = json.decode(utf8.decode(res.bodyBytes));
        if (body['status'] == 'success') {
          final list = (body['data'] as List?) ?? [];
          return list
              .map((e) => Schedule.fromJson(Map<String, dynamic>.from(e as Map)))
              .toList();
        }
      }
    } catch (_) {
      // Caller xử lý null (offline).
    }
    return null;
  }

  /// Tạo lịch mới. Trả về thông báo lỗi (tiếng Việt) hoặc null nếu thành công.
  static Future<String?> createSchedule({
    required String name,
    required String brand,
    required String deviceId,
    required String actionType,
    String? actionValue,
    required String time,
    required String days,
    bool enabled = true,
    String? endTime,
    String? endActionType,
    String? endActionValue,
    bool oneShot = false,
  }) async {
    final headers = await _headers(jsonBody: true);
    return _send(
      () => http.post(
        Uri.parse(_base),
        headers: headers,
        body: json.encode({
          'name': name,
          'brand': brand,
          'device_id': deviceId,
          'action_type': actionType,
          'action_value': actionValue,
          'time': time,
          'days': days,
          'enabled': enabled,
          'end_time': endTime,
          'end_action_type': endActionType,
          'end_action_value': endActionValue,
          'one_shot': oneShot,
        }),
      ),
    );
  }

  /// Sửa lịch (chỉ gửi các field cần đổi). Trả lỗi hoặc null nếu thành công.
  static Future<String?> updateSchedule(int id, Map<String, dynamic> fields) async {
    final headers = await _headers(jsonBody: true);
    return _send(
      () => http.patch(
        Uri.parse('$_base/$id'),
        headers: headers,
        body: json.encode(fields),
      ),
    );
  }

  static Future<String?> deleteSchedule(int id) async {
    final headers = await _headers();
    return _send(() => http.delete(Uri.parse('$_base/$id'), headers: headers));
  }

  /// Chạy NGAY hành động của lịch (test). Trả lỗi hoặc null nếu thành công.
  /// [end] = true: chạy hành động KẾT THÚC của lịch khoảng.
  static Future<String?> runNow(int id, {bool end = false}) async {
    final headers = await _headers();
    return _send(
        () => http.post(Uri.parse('$_base/$id/run${end ? '?part=end' : ''}'),
            headers: headers),
        timeout: const Duration(seconds: 20)); // lệnh IoT thật có thể chậm hơn API thường
  }

  /// Gửi request rồi đọc {status, message}: null nếu success, message nếu lỗi.
  static Future<String?> _send(Future<http.Response> Function() request,
      {Duration? timeout}) async {
    try {
      final res = await request().timeout(timeout ?? AppConfig.apiTimeout);
      if (res.statusCode == 401) {
        AuthService.handleUnauthorized();
        return 'Phiên đăng nhập đã hết hạn. Hãy đăng nhập lại.';
      }
      final body = json.decode(utf8.decode(res.bodyBytes));
      // 403 KHÁC 401: chờ duyệt / ngoài khu được cấp -> hiện thông báo, KHÔNG
      // đăng xuất. FastAPI trả lỗi trong field `detail`.
      if (res.statusCode == 403) {
        return '${body['detail'] ?? 'Bạn không có quyền làm việc này.'}';
      }
      if (res.statusCode == 200 && body['status'] == 'success') return null;
      return '${body['message'] ?? 'Lỗi máy chủ (HTTP ${res.statusCode})'}';
    } catch (_) {
      return 'Mất kết nối máy chủ. Thử lại sau.';
    }
  }
}
