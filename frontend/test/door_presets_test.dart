import 'package:flutter_test/flutter_test.dart';
import 'package:frontend/core/device_type.dart';

void main() {
  test('preset % của cửa thành hành động cho Hẹn giờ / Kịch bản', () {
    final door = {
      'door_config': {
        'open_s': 24,
        'close_s': 16,
        'presets': [
          {'name': 'Mở nửa', 'percent': 50}, // dữ liệu cũ không có dir = mở
          {'name': 'Đóng chừa', 'percent': 20, 'dir': 'close'},
        ],
      },
    };
    final opts = deviceActionOptions(DeviceType.curtain, presets: doorPresetsOf(door));
    expect(opts[opts.length - 2].key, 'mode:50');
    expect(opts.last.key, 'mode:c20');
    expect(opts.last.label, 'Đóng chừa (chừa 20%)');
    expect(deviceActionLabel('mode', '30', DeviceType.curtain), 'Mở tới 30%');
    expect(deviceActionLabel('mode', 'c30', DeviceType.curtain), 'Đóng chừa 30%');
    expect(doorPresetsOf({'door_config': null}), isEmpty);
  });

  test('doorPercentOf chỉ nhận 1-99, có/không tiền tố c', () {
    expect(doorPercentOf('30'), 30);
    expect(doorPercentOf('c5'), 5);
    for (final bad in [null, 'open', 'c0', '0', '100', 'c100', 'cc5', 'c']) {
      expect(doorPercentOf(bad), isNull, reason: '$bad');
    }
  });
}
