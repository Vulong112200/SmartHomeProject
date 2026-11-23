import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:frontend/core/api_http.dart';
import 'package:frontend/core/auth_service.dart';
import 'package:frontend/core/startup_cache.dart';
import 'package:frontend/screens/dashboard_tab.dart';
import 'package:frontend/theme/app_theme.dart';

/// Cache khởi động: hiện Dashboard NGAY bằng dữ liệu lần trước rồi làm mới.
/// Trọng tâm là AN TOÀN: không bao giờ hiện dữ liệu của người khác, không vào
/// app bằng hồ sơ chưa duyệt, và dữ liệu mạng luôn thắng bản cache.
const _owner = HouseholdProfile(
  userId: 'u1',
  email: 'a@x.test',
  displayName: 'An',
  avatarColor: '#112233',
  role: 'owner',
  status: 'active',
  canAdmin: true,
  canSchedule: true,
  zoneIds: [3],
  zones: [
    {'id': 3, 'name': 'Phòng khách'}
  ],
  sortOrder: ['d2', 'd1'],
);

Map<String, dynamic> _switch(String id, String name) => {
      'id': id,
      'name': name,
      'brand': 'tuya',
      'is_active': false,
      'zone_id': null,
      'zone_name': null,
      'category': 'switch',
    };

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() => SharedPreferences.setMockInitialValues({}));

  group('hồ sơ', () {
    test('lưu rồi đọc lại đủ trường', () async {
      await StartupCache.saveProfile(_owner);
      final p = await StartupCache.loadProfile(currentUserId: 'u1');
      expect(p, isNotNull);
      expect(p!.toJson(), _owner.toJson());
    });

    test('người đăng nhập KHÁC thì không dùng', () async {
      await StartupCache.saveProfile(_owner);
      expect(await StartupCache.loadProfile(currentUserId: 'u2'), isNull);
    });

    test('không biết người hiện tại (chỉ còn app-token) thì vẫn dùng', () async {
      await StartupCache.saveProfile(_owner);
      expect(await StartupCache.loadProfile(), isNotNull);
    });

    test('chưa duyệt / bị chặn thì không cho vào app bằng cache', () async {
      for (final status in ['pending', 'blocked']) {
        await StartupCache.saveProfile(HouseholdProfile.fromJson({..._owner.toJson(), 'status': status}));
        expect(await StartupCache.loadProfile(currentUserId: 'u1'), isNull, reason: status);
      }
    });

    test('dữ liệu hỏng thì bỏ qua, không ném lỗi', () async {
      SharedPreferences.setMockInitialValues({StartupCache.profileKey: '{không phải json'});
      expect(await StartupCache.loadProfile(currentUserId: 'u1'), isNull);
    });
  });

  group('thiết bị & kịch bản', () {
    test('theo đúng người', () async {
      await StartupCache.saveDevices('u1', [_switch('d1', 'Bơm')]);
      await StartupCache.saveScenes('u1', [
        {'id': 1, 'name': 'Đi ngủ', 'actions': []}
      ]);
      expect((await StartupCache.loadDevices('u1'))!.single['id'], 'd1');
      expect((await StartupCache.loadScenes('u1'))!.single['name'], 'Đi ngủ');
      expect(await StartupCache.loadDevices('u2'), isNull);
      expect(await StartupCache.loadScenes('u2'), isNull);
    });

    test('phiên chết (401) xóa sạch cache — máy dùng chung không lộ dữ liệu', () async {
      SharedPreferences.setMockInitialValues({'app_token_v1': 'tok'});
      await StartupCache.saveProfile(_owner);
      await StartupCache.saveDevices('u1', [_switch('d1', 'Bơm')]);
      await StartupCache.saveScenes('u1', []);

      await AuthService.handleUnauthorized();

      expect(await StartupCache.loadProfile(), isNull);
      expect(await StartupCache.loadDevices('u1'), isNull);
      expect(await StartupCache.loadScenes('u1'), isNull);
      expect(await AuthService.readAppToken(), isNull);
    });
  });

  group('Dashboard', () {
    Future<void> pumpDashboard(WidgetTester tester) async {
      await tester.pumpWidget(MaterialApp(
        theme: AppTheme.darkTheme,
        home: const Scaffold(body: DashboardTab(profile: _owner)),
      ));
      for (var i = 0; i < 5; i++) {
        await tester.pump(const Duration(milliseconds: 50));
      }
    }

    Future<void> dispose(WidgetTester tester) async {
      await tester.pumpWidget(const SizedBox());
      await tester.pump(const Duration(seconds: 1));
    }

    http.Response ok(Object data) => http.Response.bytes(
          utf8.encode(json.encode({'status': 'success', 'data': data})),
          200,
          headers: {'content-type': 'application/json; charset=utf-8'},
        );

    testWidgets('mất mạng: vẫn hiện danh sách lần trước + băng mất kết nối', (tester) async {
      await StartupCache.saveDevices('u1', [_switch('d1', 'Máy bơm tăng áp')]);
      ApiHttp.client = MockClient((_) async => http.Response('down', 503));

      await pumpDashboard(tester);

      expect(find.text('Máy bơm tăng áp'), findsOneWidget);
      expect(find.text('Mất kết nối máy chủ. Đang thử lại...'), findsOneWidget);
      await dispose(tester);
    });

    testWidgets('dữ liệu mạng thay bản cache và được lưu cho lần sau', (tester) async {
      await StartupCache.saveDevices('u1', [_switch('old', 'Thiết bị cũ')]);
      ApiHttp.client = MockClient((req) async {
        if (req.url.path == '/api/devices') return ok([_switch('d1', 'Máy bơm tăng áp')]);
        if (req.url.path == '/api/scenes') return ok([]);
        return http.Response('{}', 404);
      });

      await pumpDashboard(tester);

      expect(find.text('Máy bơm tăng áp'), findsOneWidget);
      expect(find.text('Thiết bị cũ'), findsNothing);
      expect((await StartupCache.loadDevices('u1'))!.single['id'], 'd1');
      await dispose(tester);
    });

    testWidgets('không có cache: tải từ mạng như cũ', (tester) async {
      ApiHttp.client = MockClient((req) async {
        if (req.url.path == '/api/devices') return ok([_switch('d1', 'Máy bơm tăng áp')]);
        if (req.url.path == '/api/scenes') return ok([]);
        return http.Response('{}', 404);
      });

      await pumpDashboard(tester);

      expect(find.text('Máy bơm tăng áp'), findsOneWidget);
      await dispose(tester);
    });
  });
}
