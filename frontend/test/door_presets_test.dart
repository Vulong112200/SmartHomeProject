import 'package:flutter_test/flutter_test.dart';
import 'package:frontend/core/device_type.dart';

void main() {
  test('preset % của cửa thành hành động cho Hẹn giờ / Kịch bản', () {
    final door = {
      'door_config': {
        'open_s': 24,
        'close_s': 16,
        'presets': [
          {'name': 'Mở nửa', 'percent': 50},
        ],
      },
    };
    final opts = deviceActionOptions(DeviceType.curtain, presets: doorPresetsOf(door));
    expect(opts.last.key, 'mode:50');
    expect(deviceActionLabel('mode', '30', DeviceType.curtain), 'Mở 30%');
    expect(doorPresetsOf({'door_config': null}), isEmpty);
  });
}
