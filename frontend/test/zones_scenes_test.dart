import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:frontend/core/device_type.dart';
import 'package:frontend/core/scene_api.dart';
import 'package:frontend/core/zone_groups.dart';
import 'package:frontend/screens/scene_editor_screen.dart';

final _devices = [
  {'id': 'door', 'name': 'Cửa cuốn', 'zone_id': 3, 'zone_name': 'Toàn nhà', 'zone_shared': true, 'is_active': true},
  {'id': 'air', 'name': 'Lọc không khí', 'zone_id': 1, 'zone_name': 'Phòng khách', 'is_active': false},
  {'id': 'pump', 'name': 'Máy bơm', 'category': 'switch', 'zone_id': 3, 'zone_name': 'Toàn nhà', 'zone_shared': true, 'is_active': false},
  {'id': 'new', 'name': 'Ổ cắm mới', 'zone_id': null, 'is_active': true},
];

void main() {
  test('gom theo khu, đúng thứ tự backend, "Chưa phân khu" ở cuối', () {
    final groups = zoneGroupsOf(_devices, ['1', '3', 'none']);
    expect(groups.map((g) => g.name), ['Phòng khách', 'Toàn nhà', 'Chưa phân khu']);
    final home = groups[1];
    expect((home.total, home.on, home.shared), (2, 1, true));
  });

  test('khu không có trong thứ tự backend vẫn hiện, xếp sau', () {
    final groups = zoneGroupsOf(_devices, ['3']);
    expect(groups.map((g) => g.key), ['3', '1', 'none']);
  });

  test('lọc theo khu giữ nguyên thứ tự người dùng đã sắp', () {
    expect(devicesInZone(_devices, '3').map((d) => d['id']), ['door', 'pump']);
    expect(devicesInZone(_devices, allZonesKey).length, 4);
    expect(devicesInZone(_devices, unassignedKey).map((d) => d['id']), ['new']);
  });

  test('kịch bản có MỞ CỬA thì cần xác nhận, đóng cửa thì không', () {
    const open = Scene(id: 1, name: 'Về nhà', actions: [SceneAction('door', 'mode', 'open')]);
    const close = Scene(id: 2, name: 'Ra khỏi nhà', actions: [
      SceneAction('door', 'mode', 'close'),
      SceneAction('pump', 'off'),
    ]);
    expect(sceneOpensDoor(open, _devices), isTrue);
    expect(sceneOpensDoor(close, _devices), isFalse);
  });

  test('parse kịch bản và tóm tắt kết quả chạy', () {
    final s = Scene.fromJson({
      'id': 5, 'name': 'Đi ngủ', 'icon': 'bedtime',
      'actions': [{'device_id': 'air', 'action_type': 'mode', 'action_value': 'sleep'}],
    });
    expect((s.id, s.name, s.actions.single.actionValue), (5, 'Đi ngủ', 'sleep'));
    expect(const SceneRunResult(2, 0, 1).summary, '2 xong • 1 bỏ qua (ngoài khu)');
    expect(const SceneRunResult(0, 0, 0).summary, 'Không có hành động nào');
  });

  group('điều kiện kịch bản', () {
    test('kịch bản cũ (backend chưa trả conditions) = không điều kiện', () {
      final s = Scene.fromJson({'id': 1, 'name': 'Cũ', 'actions': []});
      expect(s.conditions.isEmpty, isTrue);
      expect(s.conditions.operator, 'AND');
    });

    test('parse + gửi lại nguyên vẹn, kể cả loại app chưa biết', () {
      final raw = {
        'operator': 'or',
        'items': [
          {'type': 'time_range', 'start': '22:00', 'end': '06:00', 'timezone': 'Asia/Ho_Chi_Minh'},
          {'type': 'device_state', 'device_id': 'pump', 'expected_state': 'off'},
          {'type': 'weather', 'rain': true},
        ],
      };
      final c = SceneConditions.fromJson(raw);
      expect(c.operator, 'OR');
      expect(c.items.first.isOvernight, isTrue);
      expect(c.toJson()['items'], raw['items']);
    });

    test('mô tả tiếng Việt', () {
      expect(describeSceneCondition(SceneCondition.time('22:00', '06:00'), _devices), 'Từ 22:00 đến 06:00 (qua đêm)');
      expect(describeSceneCondition(SceneCondition.time('08:00', '17:00'), _devices), 'Từ 08:00 đến 17:00');
      expect(describeSceneCondition(SceneCondition.device('pump', 'off'), _devices), 'Máy bơm đang tắt');
      expect(describeSceneCondition(SceneCondition.device('door', 'closed'), _devices), 'Cửa cuốn đang đóng');
      expect(describeSceneCondition(SceneCondition.device('ghost', 'off'), _devices), contains('đã xóa'));
    });

    test('trạng thái chọn được theo loại — máy cho ăn không làm điều kiện', () {
      expect(conditionStateOptions(DeviceType.curtain).map((o) => o.$1), ['closed', 'open']);
      expect(conditionStateOptions(DeviceType.powerSwitch).map((o) => o.$1), ['on', 'off']);
      expect(conditionStateOptions(DeviceType.feeder), isEmpty);
    });

    test('kết quả chạy: bỏ qua vì điều kiện', () {
      final r = SceneRunResult.fromResponse({
        'status': 'skipped',
        'message': 'Kịch bản đã bỏ qua: Không thỏa mãn điều kiện thực thi.',
        'data': {'executed': false, 'results': [], 'skipped': 0,
                 'conditions': {'result': 'failed', 'reason': 'Máy bơm đang bật (cần đang tắt)'}},
      });
      expect(r.conditionsBlocked, isTrue);
      expect(r.summary, 'Kịch bản đã bỏ qua: Không thỏa mãn điều kiện thực thi.\nMáy bơm đang bật (cần đang tắt)');
    });

    testWidgets('form hiện điều kiện có sẵn + cách kết hợp, xóa được', (tester) async {
      final scene = Scene(
        id: 7,
        name: 'Đi ngủ',
        actions: const [SceneAction('air', 'mode', 'sleep')],
        conditions: SceneConditions(operator: 'AND', items: [
          SceneCondition.time('22:00', '06:00'),
          SceneCondition.device('pump', 'off'),
        ]),
      );
      await tester.pumpWidget(MaterialApp(home: SceneEditorScreen(scene: scene, devices: _devices)));
      expect(find.text('Từ 22:00 đến 06:00 (qua đêm)'), findsOneWidget);
      expect(find.text('Máy bơm đang tắt'), findsOneWidget);
      expect(find.text('Tất cả đều đúng'), findsOneWidget);
      expect(find.text('VÀ'), findsOneWidget);

      await tester.tap(find.text('Chỉ cần 1 đúng'));
      await tester.pump();
      expect(find.text('HOẶC'), findsOneWidget);

      await tester.tap(find.byTooltip('Xóa điều kiện').first);
      await tester.pump();
      expect(find.text('Từ 22:00 đến 06:00 (qua đêm)'), findsNothing);
      expect(find.text('Chỉ cần 1 đúng'), findsNothing); // 1 điều kiện thì khỏi chọn cách kết hợp
    });

    test('kết quả chạy: thành công như cũ', () {
      final r = SceneRunResult.fromResponse({
        'status': 'success',
        'data': {'results': [{'success': true}, {'success': false}], 'skipped': 1},
      });
      expect((r.ok, r.failed, r.skipped, r.conditionsBlocked), (1, 1, 1, false));
    });
  });

  group('PM2.5, NGƯỢC LẠI, TỰ ĐỘNG', () {
    test('điều kiện PM2.5: tạo, mô tả, gửi đúng shape backend', () {
      final c = SceneCondition.air('air', above: true, value: 30);
      expect(c.toJson(), {'type': 'air_quality', 'device_id': 'air', 'comparison': 'above', 'value': 30});
      expect(describeSceneCondition(c, _devices), 'PM2.5 Lọc không khí trên 30');
      expect(describeSceneCondition(SceneCondition.air('air', above: false, value: 15), _devices),
          'PM2.5 Lọc không khí dưới 15');
      final parsed = SceneCondition.fromJson(c.toJson());
      expect((parsed.type, parsed.isAbove, parsed.value), ('air_quality', true, 30));
    });

    test('chỉ khung giờ thì không có điều kiện thiết bị', () {
      expect(SceneConditions(items: [SceneCondition.time('22:00', '06:00')]).hasDeviceCondition, isFalse);
      expect(SceneConditions(items: [SceneCondition.air('air', above: true, value: 30)]).hasDeviceCondition, isTrue);
    });

    test('parse trường mới; backend cũ = mặc định', () {
      final s = Scene.fromJson({
        'id': 9, 'name': 'Lọc theo PM2.5',
        'actions': [{'device_id': 'air', 'action_type': 'mode', 'action_value': '3'}],
        'else_actions': [{'device_id': 'air', 'action_type': 'mode', 'action_value': '2'}],
        'auto_enabled': true, 'auto_interval_min': 5, 'auto_state': 'passed',
        'auto_last_run_ms': 1700000000000, 'auto_last_detail': '10:00 PM2.5 = 47',
      });
      expect((s.autoEnabled, s.autoIntervalMin, s.autoState), (true, 5, 'passed'));
      expect(s.elseActions.single.actionValue, '2');
      expect(s.allActions.length, 2);
      final old = Scene.fromJson({'id': 1, 'name': 'Cũ', 'actions': []});
      expect(old.autoEnabled, isFalse);
      expect(old.elseActions, isEmpty);
      expect(old.autoIntervalMin, isNull);
    });

    test('mở cửa ở nhánh NGƯỢC LẠI cũng cần xác nhận', () {
      const s = Scene(id: 1, name: 'x', actions: [SceneAction('pump', 'off')],
          elseActions: [SceneAction('door', 'mode', 'open')]);
      expect(sceneOpensDoor(s, _devices), isTrue);
    });

    test('tự động không được mở cửa / cho ăn', () {
      final devices = [..._devices, {'id': 'feed', 'name': 'Máy cho mèo ăn', 'category': 'feeder'}];
      expect(autoUnsafeReason(const SceneAction('door', 'mode', 'open'), devices), contains('MỞ cửa'));
      expect(autoUnsafeReason(const SceneAction('door', 'mode', 'close'), devices), isNull);
      expect(autoUnsafeReason(const SceneAction('feed', 'mode', '1'), devices), contains('cho ăn'));
      expect(autoUnsafeReason(const SceneAction('air', 'mode', '3'), devices), isNull);
    });

    test('kết quả chạy nhánh NGƯỢC LẠI', () {
      final r = SceneRunResult.fromResponse({
        'status': 'success',
        'data': {'results': [{'success': true}], 'skipped': 0, 'branch': 'else'},
      });
      expect(r.summary, 'Điều kiện không đạt → chạy “Ngược lại” • 1 xong');
    });

    test('tóm tắt kịch bản 1 câu', () {
      final text = describeSceneLogic(
        conditions: [SceneCondition.air('air', above: true, value: 30)],
        operator: 'AND',
        actions: const [SceneAction('air', 'mode', '3')],
        elseActions: const [SceneAction('air', 'mode', '2')],
        autoEnabled: true,
        interval: 5,
        devices: _devices,
      );
      expect(text, 'Tự kiểm mỗi 5 phút: nếu PM2.5 Lọc không khí trên 30 → Lọc không khí lọc cao, '
          'ngược lại → Lọc không khí lọc tb.');
    });

    testWidgets('form: NẾU/THÌ/NGƯỢC LẠI/TỰ ĐỘNG chỉ hiện khi có điều kiện', (tester) async {
      await tester.pumpWidget(MaterialApp(home: SceneEditorScreen(devices: _devices)));
      expect(find.text('NẾU'), findsOneWidget);
      expect(find.text('HÀNH ĐỘNG'), findsOneWidget);
      expect(find.text('NGƯỢC LẠI'), findsNothing);
      expect(find.text('TỰ ĐỘNG'), findsNothing);

      final scene = Scene(
        id: 3, name: 'Lọc theo PM2.5',
        actions: const [SceneAction('air', 'mode', '3')],
        elseActions: const [SceneAction('air', 'mode', '2')],
        conditions: SceneConditions(items: [SceneCondition.air('air', above: true, value: 30)]),
        autoEnabled: true, autoIntervalMin: 5,
      );
      // Key mới: không thì State của form trước được dùng lại (late field đã khởi tạo).
      await tester.pumpWidget(MaterialApp(home: SceneEditorScreen(key: UniqueKey(), scene: scene, devices: _devices)));
      await tester.pumpAndSettle();
      expect(find.text('THÌ'), findsOneWidget);
      expect(find.text('PM2.5 Lọc không khí trên 30'), findsOneWidget);
      // ListView chỉ dựng phần đang hiện — cuộn tới rồi mới kiểm.
      await tester.scrollUntilVisible(find.text('NGƯỢC LẠI'), 200, scrollable: find.byType(Scrollable).first);
      expect(find.text('NGƯỢC LẠI'), findsOneWidget);
      await tester.scrollUntilVisible(find.text('5 phút'), 200, scrollable: find.byType(Scrollable).first);
      expect(find.text('TỰ ĐỘNG'), findsOneWidget);
      expect(tester.widget<ChoiceChip>(find.widgetWithText(ChoiceChip, '5 phút')).selected, isTrue);
    });

    testWidgets('chỉ có khung giờ thì không bật được tự động', (tester) async {
      final scene = Scene(
        id: 4, name: 'Đêm',
        actions: const [SceneAction('pump', 'off')],
        conditions: SceneConditions(items: [SceneCondition.time('22:00', '06:00')]),
      );
      await tester.pumpWidget(MaterialApp(home: SceneEditorScreen(scene: scene, devices: _devices)));
      await tester.scrollUntilVisible(find.text('Tự chạy khi điều kiện thay đổi'), 200,
          scrollable: find.byType(Scrollable).first);
      final sw = tester.widget<SwitchListTile>(find.byType(SwitchListTile));
      expect(sw.onChanged, isNull);
      expect(find.textContaining('Cần ít nhất 1 điều kiện'), findsOneWidget);
    });
  });
}
