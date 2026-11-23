import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:frontend/core/device_status.dart';
import 'package:frontend/screens/air_quality_badge.dart';

void main() {
  test('đọc PM2.5 + mức do máy xếp', () {
    final a = airQualityOf({'status': 'ON', 'pm25': 47, 'air_quality': 2});
    expect((a!.pm25, a.level, a.label), (47, 2, 'Tốt'));
  });

  test('máy không báo mức thì tự xếp theo ngưỡng', () {
    expect(airQualityOf({'status': 'ON', 'pm25': 8})!.label, 'Rất tốt');
    expect(airQualityOf({'status': 'ON', 'pm25': 30})!.label, 'Tốt');
    expect(airQualityOf({'status': 'ON', 'pm25': 50})!.label, 'Trung bình');
    expect(airQualityOf({'status': 'ON', 'pm25': 120, 'air_quality': 9})!.label, 'Kém');
  });

  test('máy tắt vẫn có PM2.5; offline / backend cũ thì không', () {
    expect(airQualityOf({'status': 'OFF', 'pm25': 12}), isNotNull);
    expect(airQualityOf({'status': 'offline', 'pm25': 12}), isNull);
    expect(airQualityOf({'status': 'ON', 'mode': 'auto'}), isNull);
    expect(airQualityOf(null), isNull);
  });

  testWidgets('huy hiệu hiện số và nhãn', (tester) async {
    await tester.pumpWidget(const MaterialApp(home: Scaffold(body: AirQualityBadge(AirQuality(47, 2)))));
    expect(find.text('47'), findsOneWidget);
    expect(find.text('Tốt'), findsOneWidget);
  });
}
