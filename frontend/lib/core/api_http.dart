import 'package:flutter/foundation.dart' show visibleForTesting;
import 'package:http/http.dart' as http;

/// Một `http.Client` dùng chung cho cả isolate (keep-alive).
///
/// `http.get(...)` top-level tạo client MỚI cho mỗi request ⇒ mỗi lần lại bắt
/// tay TCP + TLS với Render (~0,2s). Lúc mở app có 3-4 request liền nhau nên
/// mất gần 1s chỉ cho việc bắt tay. Client dùng chung giữ kết nối mở (idle 15s
/// mặc định của dart:io) và dùng lại cho request kế.
///
/// Mỗi isolate có bản riêng (biến static không chia sẻ giữa isolate) ⇒ isolate
/// nền của Home Widget/shortcut vẫn chạy bình thường.
class ApiHttp {
  ApiHttp._();

  static http.Client? _client;

  static http.Client get client => _client ??= http.Client();

  /// Test thay bằng `MockClient` — không bao giờ gọi máy chủ thật.
  @visibleForTesting
  static set client(http.Client c) => _client = c;
}
