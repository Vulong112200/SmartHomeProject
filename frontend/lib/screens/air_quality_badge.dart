import 'package:flutter/material.dart';

import '../core/device_status.dart';
import '../theme/app_colors.dart';

/// Màu theo mức chất lượng không khí (1 rất tốt … 4 kém). Dùng nền nhạt + chữ
/// đậm cùng màu ⇒ đọc được ở cả giao diện sáng lẫn tối.
Color airQualityColor(int level) => switch (level) {
      1 => const Color(0xFF2E9E5B),
      2 => const Color(0xFF4CAF50),
      3 => const Color(0xFFF59E0B),
      _ => const Color(0xFFE53935),
    };

/// Huy hiệu "PM2.5 47 • Tốt" — Dashboard (thẻ máy lọc) + Sơ đồ (bảng điều khiển).
class AirQualityBadge extends StatelessWidget {
  final AirQuality air;
  const AirQualityBadge(this.air, {super.key});

  @override
  Widget build(BuildContext context) {
    final color = airQualityColor(air.level);
    final p = context.palette;
    return Semantics(
      label: 'Bụi mịn PM2.5 ${air.pm25} microgam mỗi mét khối, ${air.label}',
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
        decoration: BoxDecoration(
          color: color.withValues(alpha: 0.14),
          borderRadius: BorderRadius.circular(20),
          border: Border.all(color: color.withValues(alpha: 0.5)),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(Icons.air, size: 15, color: color),
            const SizedBox(width: 6),
            Text('PM2.5 ', style: TextStyle(color: p.textSub, fontSize: 12)),
            Text('${air.pm25}', style: TextStyle(color: color, fontSize: 14, fontWeight: FontWeight.w800)),
            Text(' µg/m³ • ', style: TextStyle(color: p.textSub, fontSize: 11)),
            Text(air.label, style: TextStyle(color: color, fontSize: 12, fontWeight: FontWeight.w700)),
          ],
        ),
      ),
    );
  }
}
