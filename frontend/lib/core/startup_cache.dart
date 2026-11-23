import 'dart:convert';

import 'package:shared_preferences/shared_preferences.dart';

import 'auth_service.dart';

/// Dữ liệu lần mở app trước — để Dashboard hiện NGAY rồi làm mới ở nền,
/// thay vì bắt người dùng chờ chuỗi /api/me → /api/devices → /api/scenes.
///
/// CHỈ cache thứ "tĩnh": hồ sơ, danh sách thiết bị, kịch bản. **Không** cache
/// trạng thái sống (bật/tắt, cửa, PM2.5): thẻ thiết bị luôn tự đọc thật — hiện
/// "cửa đóng" từ dữ liệu cũ là sai nguy hiểm.
///
/// Mỗi bản lưu kèm `user_id`; đọc mà khác người hiện tại thì bỏ. Đăng xuất /
/// phiên chết ⇒ [clear] (AuthService gọi) để máy dùng chung không lộ dữ liệu
/// của người trước. Cache chỉ là để HIỂN THỊ sớm — mọi lệnh vẫn qua backend
/// kiểm quyền, và /api/me làm mới ngay sau đó.
class StartupCache {
  StartupCache._();

  static const String profileKey = 'me_cache_v1';
  static const String devicesKey = 'devices_cache_v1';
  static const String scenesKey = 'scenes_cache_v1';

  // -------------------------------------------------------
  // Hồ sơ (/api/me)
  // -------------------------------------------------------
  static Future<void> saveProfile(HouseholdProfile profile) =>
      _write(profileKey, profile.userId, profile.toJson());

  /// Hồ sơ đã lưu, dùng được để vào app ngay. Null nếu: chưa có, hỏng, của
  /// người khác ([currentUserId] khác — null = không biết, ví dụ chỉ còn
  /// app-token; cache vốn bị xóa khi đăng xuất nên vẫn là của người này), hoặc
  /// không còn `active` (pending/blocked phải chờ /api/me thật).
  static Future<HouseholdProfile?> loadProfile({String? currentUserId}) async {
    final entry = await _read(profileKey);
    if (entry == null || entry.data is! Map) return null;
    if (currentUserId != null && currentUserId.isNotEmpty && entry.userId != currentUserId) {
      return null;
    }
    try {
      final p = HouseholdProfile.fromJson(Map<String, dynamic>.from(entry.data as Map));
      if (p.userId != entry.userId || !p.isActive) return null;
      return p;
    } catch (_) {
      return null;
    }
  }

  // -------------------------------------------------------
  // Danh sách thiết bị (/api/devices) & kịch bản (/api/scenes) — JSON thô
  // -------------------------------------------------------
  static Future<void> saveDevices(String userId, List<Map<String, dynamic>> devices) =>
      _write(devicesKey, userId, devices);

  static Future<List<Map<String, dynamic>>?> loadDevices(String userId) =>
      _loadList(devicesKey, userId);

  static Future<void> saveScenes(String userId, List<Map<String, dynamic>> scenes) =>
      _write(scenesKey, userId, scenes);

  static Future<List<Map<String, dynamic>>?> loadScenes(String userId) =>
      _loadList(scenesKey, userId);

  /// Xóa toàn bộ (đăng xuất / 401). Không bao giờ ném lỗi.
  static Future<void> clear() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.remove(profileKey);
      await prefs.remove(devicesKey);
      await prefs.remove(scenesKey);
    } catch (_) {}
  }

  // -------------------------------------------------------
  static Future<List<Map<String, dynamic>>?> _loadList(String key, String userId) async {
    final entry = await _read(key);
    if (entry == null || entry.userId != userId || entry.data is! List) return null;
    try {
      return (entry.data as List).map((e) => Map<String, dynamic>.from(e as Map)).toList();
    } catch (_) {
      return null;
    }
  }

  /// Ghi lỗi (SharedPreferences hỏng, dữ liệu không encode được) chỉ bỏ qua —
  /// cache không bao giờ được làm hỏng luồng chính.
  static Future<void> _write(String key, String userId, Object data) async {
    try {
      // Encode NGAY (trước await): chụp dữ liệu lúc gọi, không phải lúc ghi —
      // Dashboard có thể sửa map thiết bị (is_active) ngay sau đó.
      final raw = json.encode({'user_id': userId, 'data': data});
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(key, raw);
    } catch (_) {}
  }

  static Future<({String userId, Object? data})?> _read(String key) async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final raw = prefs.getString(key);
      if (raw == null || raw.isEmpty) return null;
      final decoded = json.decode(raw);
      if (decoded is! Map) return null;
      return (userId: '${decoded['user_id'] ?? ''}', data: decoded['data']);
    } catch (_) {
      return null;
    }
  }
}
