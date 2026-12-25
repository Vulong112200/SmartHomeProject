import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../core/device_type.dart';
import '../core/scene_api.dart';
import '../theme/app_colors.dart';

/// Icon chọn được cho kịch bản (tên lưu ở backend -> IconData ở app).
const Map<String, IconData> sceneIcons = {
  'home': Icons.home_rounded,
  'logout': Icons.logout_rounded,
  'bedtime': Icons.bedtime_rounded,
  'wb_sunny': Icons.wb_sunny_rounded,
  'water_drop': Icons.water_drop_rounded,
  'pets': Icons.pets_rounded,
  'movie': Icons.movie_rounded,
  'shield': Icons.shield_rounded,
};

IconData sceneIconOf(Scene s) => sceneIcons[s.icon] ?? Icons.auto_awesome_rounded;

DeviceType _typeOf(Map device) =>
    deviceTypeOf('${device['name'] ?? ''}', category: device['category'] as String?);

Map? _findDevice(List<dynamic> devices, String? id) =>
    devices.cast<Map>().where((d) => '${d['id']}' == id).firstOrNull;

bool _isDoorOpen(SceneAction a, List<dynamic> devices) {
  final d = _findDevice(devices, a.deviceId);
  // Mở theo % ("1".."99") cũng là mở cửa.
  return d != null && _typeOf(d) == DeviceType.curtain && _opensDoorValue(a.actionValue);
}

// Chạy theo % (kể cả "đóng chừa" — về mốc có thể mở hết) cũng là mở cửa.
bool _opensDoorValue(String? v) => v == 'open' || doorPercentOf(v) != null;

/// Kịch bản có hành động MỞ CỬA không (ở CẢ hai nhánh) — chạy kịch bản kiểu này cần xác nhận.
bool sceneOpensDoor(Scene s, List<dynamic> devices) => s.allActions.any((a) => _isDoorOpen(a, devices));

/// Hành động hệ thống KHÔNG được tự chạy (khớp backend scene_automation.auto_unsafe_reason):
/// mở cửa cuốn, máy cho ăn. Trả lý do hoặc null.
String? autoUnsafeReason(SceneAction a, List<dynamic> devices) {
  final d = _findDevice(devices, a.deviceId);
  if (d == null) return null;
  final type = _typeOf(d);
  if (type == DeviceType.curtain && _opensDoorValue(a.actionValue)) {
    return '${d['name']}: kịch bản tự động không được MỞ cửa (chỉ đóng hoặc dừng).';
  }
  if (type == DeviceType.feeder) {
    return '${d['name']}: kịch bản tự động không được cho ăn (tránh cho ăn lặp nhiều lần).';
  }
  return null;
}

/// Tối đa điều kiện / kịch bản — khớp MAX_CONDITIONS của backend.
const int maxSceneConditions = 10;

/// Ngưỡng PM2.5 hợp lệ — khớp backend AIR_VALUE_MIN/MAX.
const int _airMin = 1, _airMax = 999;

String _hhmm(TimeOfDay t) => '${t.hour.toString().padLeft(2, '0')}:${t.minute.toString().padLeft(2, '0')}';

TimeOfDay? _parseHhmm(String? s) {
  final parts = (s ?? '').split(':');
  if (parts.length != 2) return null;
  final h = int.tryParse(parts[0]), m = int.tryParse(parts[1]);
  return (h == null || m == null) ? null : TimeOfDay(hour: h, minute: m);
}

/// Mô tả 1 điều kiện bằng tiếng Việt, vd "Từ 22:00 đến 06:00 (qua đêm)", "Máy bơm đang tắt",
/// "PM2.5 Máy lọc trên 30".
String describeSceneCondition(SceneCondition c, List<dynamic> devices) {
  if (c.type == SceneCondition.timeRange) {
    return 'Từ ${c.start} đến ${c.end}${c.isOvernight ? ' (qua đêm)' : ''}';
  }
  if (c.type == SceneCondition.deviceState) {
    final d = _findDevice(devices, c.deviceId);
    if (d == null) return 'Thiết bị đã xóa hoặc ngoài quyền — sẽ không đạt';
    final label = conditionStateOptions(_typeOf(d)).where((o) => o.$1 == c.expectedState).firstOrNull?.$2;
    return '${d['name']} ${(label ?? c.expectedState ?? '?').toLowerCase()}';
  }
  if (c.type == SceneCondition.airQuality) {
    final d = _findDevice(devices, c.deviceId);
    if (d == null) return 'Thiết bị đã xóa hoặc ngoài quyền — sẽ không đạt';
    return 'PM2.5 ${d['name']} ${c.isAbove ? 'trên' : 'dưới'} ${c.value ?? '?'}';
  }
  return 'Điều kiện chưa hỗ trợ trên bản app này';
}

IconData _conditionIcon(SceneCondition c) => switch (c.type) {
      SceneCondition.timeRange => Icons.schedule,
      SceneCondition.airQuality => Icons.air,
      _ => Icons.sensors,
    };

/// Tóm tắt cả kịch bản 1 câu, vd "Mỗi 5 phút: nếu PM2.5 Máy lọc trên 30 → Lọc Cao, ngược lại → Lọc TB".
String describeSceneLogic({
  required List<SceneCondition> conditions,
  required String operator,
  required List<SceneAction> actions,
  required List<SceneAction> elseActions,
  required bool autoEnabled,
  required int interval,
  required List<dynamic> devices,
}) {
  String acts(List<SceneAction> list) => list.isEmpty
      ? 'không làm gì'
      : list.map((a) {
          final d = _findDevice(devices, a.deviceId);
          return d == null
              ? 'thiết bị đã xóa'
              : '${d['name']} ${deviceActionLabel(a.actionType, a.actionValue, _typeOf(d)).toLowerCase()}';
        }).join(', ');
  if (conditions.isEmpty) return 'Bấm (hoặc nói tên) là chạy: ${acts(actions)}.';
  final join = operator == 'OR' ? ' hoặc ' : ' và ';
  final cond = conditions.map((c) => describeSceneCondition(c, devices)).join(join);
  final head = autoEnabled ? 'Tự kiểm mỗi $interval phút: nếu' : 'Khi bấm: nếu';
  final tail = elseActions.isEmpty ? '' : ', ngược lại → ${acts(elseActions)}';
  return '$head $cond → ${acts(actions)}$tail.';
}

/// Tạo / sửa kịch bản. Trả `true` qua Navigator.pop khi có thay đổi (lưu/xóa).
///
/// Bố cục đọc như một câu:  NẾU [điều kiện]  THÌ [hành động]  NGƯỢC LẠI [hành động]
/// + TỰ ĐỘNG (hệ thống tự kiểm theo chu kỳ, chỉ khi có điều kiện).
class SceneEditorScreen extends StatefulWidget {
  final Scene? scene;          // null = tạo mới
  final List<dynamic> devices; // thiết bị người dùng thấy được (từ dashboard)

  const SceneEditorScreen({super.key, this.scene, required this.devices});

  @override
  State<SceneEditorScreen> createState() => _SceneEditorScreenState();
}

class _SceneEditorScreenState extends State<SceneEditorScreen> {
  late final TextEditingController _name = TextEditingController(text: widget.scene?.name ?? '');
  late String _icon = widget.scene?.icon ?? 'home';
  late final List<SceneAction> _actions = [...?widget.scene?.actions];
  late final List<SceneAction> _elseActions = [...?widget.scene?.elseActions];
  late String _operator = widget.scene?.conditions.operator ?? 'AND';
  late final List<SceneCondition> _conditions = [...?widget.scene?.conditions.items];
  late bool _auto = widget.scene?.autoEnabled ?? false;
  late int _interval = sceneAutoIntervals.contains(widget.scene?.autoIntervalMin)
      ? widget.scene!.autoIntervalMin!
      : sceneAutoDefaultInterval;
  bool _saving = false;

  @override
  void dispose() {
    _name.dispose();
    super.dispose();
  }

  Map? _device(String id) => _findDevice(widget.devices, id);

  bool get _hasDeviceCondition => _conditions.any((c) => SceneCondition.deviceTypes.contains(c.type));

  void _snack(String msg, {bool error = false}) {
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(
      content: Text(msg),
      backgroundColor: error ? Colors.redAccent : context.palette.primary,
    ));
  }

  // ---------------- Hành động ----------------
  Future<void> _addAction(List<SceneAction> target) async {
    final p = context.palette;
    // Bước 1: chọn thiết bị.
    final device = await showModalBottomSheet<Map>(
      context: context,
      backgroundColor: p.surface,
      builder: (ctx) => SafeArea(
        child: ListView(
          shrinkWrap: true,
          children: [
            const ListTile(title: Text('Chọn thiết bị', style: TextStyle(fontWeight: FontWeight.bold))),
            for (final d in widget.devices.cast<Map>())
              ListTile(
                leading: const Icon(Icons.devices_other),
                title: Text('${d['name']}'),
                subtitle: d['zone_name'] != null ? Text('${d['zone_name']}') : null,
                onTap: () => Navigator.pop(ctx, d),
              ),
          ],
        ),
      ),
    );
    if (device == null || !mounted) return;

    // Bước 2: chọn hành động hợp lệ với loại thiết bị.
    final options = deviceActionOptions(_typeOf(device), presets: doorPresetsOf(device));
    final opt = await showModalBottomSheet<DeviceActionOption>(
      context: context,
      backgroundColor: p.surface,
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.all(16),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text('${device['name']}', style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 16)),
              const SizedBox(height: 12),
              Wrap(
                spacing: 8,
                runSpacing: 8,
                children: [
                  for (final o in options) ActionChip(label: Text(o.label), onPressed: () => Navigator.pop(ctx, o)),
                ],
              ),
            ],
          ),
        ),
      ),
    );
    if (opt == null) return;
    setState(() => target.add(SceneAction('${device['id']}', opt.actionType, opt.actionValue)));
  }

  // ---------------- Điều kiện ----------------
  Future<void> _addCondition() async {
    final p = context.palette;
    final type = await showModalBottomSheet<String>(
      context: context,
      backgroundColor: p.surface,
      builder: (ctx) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            const ListTile(title: Text('Loại điều kiện', style: TextStyle(fontWeight: FontWeight.bold))),
            ListTile(
              leading: const Icon(Icons.schedule),
              title: const Text('Khung giờ'),
              subtitle: const Text('Đang trong khoảng giờ, vd 22:00 → 06:00'),
              onTap: () => Navigator.pop(ctx, SceneCondition.timeRange),
            ),
            ListTile(
              leading: const Icon(Icons.sensors),
              title: const Text('Trạng thái thiết bị'),
              subtitle: const Text('Vd cửa cuốn đang mở, máy bơm đang tắt'),
              onTap: () => Navigator.pop(ctx, SceneCondition.deviceState),
            ),
            ListTile(
              leading: const Icon(Icons.air),
              title: const Text('Chất lượng không khí (PM2.5)'),
              subtitle: const Text('Chỉ số PM2.5 của máy lọc trên / dưới ngưỡng'),
              onTap: () => Navigator.pop(ctx, SceneCondition.airQuality),
            ),
          ],
        ),
      ),
    );
    if (type == null || !mounted) return;
    final c = switch (type) {
      SceneCondition.timeRange => await _pickTimeRange(),
      SceneCondition.airQuality => await _pickAirQuality(),
      _ => await _pickDeviceState(),
    };
    if (c != null && mounted) setState(() => _conditions.add(c));
  }

  Future<void> _editCondition(int i) async {
    final old = _conditions[i];
    final c = switch (old.type) {
      SceneCondition.timeRange => await _pickTimeRange(old),
      SceneCondition.deviceState => await _pickDeviceState(old),
      SceneCondition.airQuality => await _pickAirQuality(old),
      _ => null,
    };
    if (c != null && mounted) setState(() => _conditions[i] = c);
  }

  Future<SceneCondition?> _pickTimeRange([SceneCondition? old]) async {
    final start = await showTimePicker(
      context: context,
      helpText: 'TỪ GIỜ',
      initialTime: _parseHhmm(old?.start) ?? const TimeOfDay(hour: 22, minute: 0),
    );
    if (start == null || !mounted) return null;
    final end = await showTimePicker(
      context: context,
      helpText: 'ĐẾN GIỜ (qua nửa đêm được)',
      initialTime: _parseHhmm(old?.end) ?? const TimeOfDay(hour: 6, minute: 0),
    );
    if (end == null) return null;
    // Trùng giờ là mơ hồ (0 phút hay cả ngày?) — backend cũng từ chối.
    if (start == end) {
      _snack('Giờ bắt đầu và giờ kết thúc phải khác nhau.', error: true);
      return null;
    }
    return SceneCondition.time(_hhmm(start), _hhmm(end));
  }

  Future<Map?> _pickDevice(String title, bool Function(Map) eligible, String emptyMsg) async {
    final candidates = widget.devices.cast<Map>().where(eligible).toList();
    if (candidates.isEmpty) {
      _snack(emptyMsg, error: true);
      return null;
    }
    if (candidates.length == 1) return candidates.first;
    return showModalBottomSheet<Map>(
      context: context,
      backgroundColor: context.palette.surface,
      builder: (ctx) => SafeArea(
        child: ListView(
          shrinkWrap: true,
          children: [
            ListTile(title: Text(title, style: const TextStyle(fontWeight: FontWeight.bold))),
            for (final d in candidates)
              ListTile(
                leading: const Icon(Icons.devices_other),
                title: Text('${d['name']}'),
                subtitle: d['zone_name'] != null ? Text('${d['zone_name']}') : null,
                onTap: () => Navigator.pop(ctx, d),
              ),
          ],
        ),
      ),
    );
  }

  Future<SceneCondition?> _pickDeviceState([SceneCondition? old]) async {
    final p = context.palette;
    // Sửa điều kiện có sẵn: giữ thiết bị, chỉ chọn lại trạng thái.
    Map? device = old?.deviceId == null ? null : _device(old!.deviceId!);
    device ??= await _pickDevice('Kiểm tra thiết bị nào?', (d) => conditionStateOptions(_typeOf(d)).isNotEmpty,
        'Không có thiết bị nào dùng làm điều kiện được.');
    if (device == null || !mounted) return null;
    final type = _typeOf(device);
    final picked = await showModalBottomSheet<String>(
      context: context,
      backgroundColor: p.surface,
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.all(16),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text('${device!['name']} phải...', style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 16)),
              const SizedBox(height: 12),
              Wrap(
                spacing: 8,
                runSpacing: 8,
                children: [
                  for (final (value, label) in conditionStateOptions(type))
                    ChoiceChip(
                      label: Text(label),
                      selected: old?.expectedState == value,
                      onSelected: (_) => Navigator.pop(ctx, value),
                    ),
                ],
              ),
              const SizedBox(height: 12),
              Text(
                type == DeviceType.curtain
                    ? 'Trạng thái cửa suy từ lệnh cuối lên cloud (app, công tắc tường) — bấm remote RF thì '
                        'hệ thống KHÔNG biết. Cửa đang chạy hoặc offline = chưa xác định.'
                    : 'Thiết bị offline hoặc không đọc được trạng thái = chưa xác định.',
                style: TextStyle(color: p.textSub, fontSize: 12),
              ),
            ],
          ),
        ),
      ),
    );
    if (picked == null) return null;
    return SceneCondition.device('${device['id']}', picked);
  }

  Future<SceneCondition?> _pickAirQuality([SceneCondition? old]) async {
    Map? device = old?.deviceId == null ? null : _device(old!.deviceId!);
    device ??= await _pickDevice('Đọc PM2.5 từ máy lọc nào?', (d) => _typeOf(d) == DeviceType.airPurifier,
        'Không có máy lọc không khí nào để đọc PM2.5.');
    if (device == null || !mounted) return null;
    final name = '${device['name']}';
    final result = await showDialog<SceneCondition>(
      context: context,
      builder: (ctx) => _AirQualityDialog(
        deviceId: '${device!['id']}',
        deviceName: name,
        above: old?.isAbove ?? true,
        value: old?.value ?? 30,
      ),
    );
    return result;
  }

  // ---------------- Tự động ----------------
  /// Lý do không bật tự động được, hoặc null.
  String? _autoProblem() {
    if (!_hasDeviceCondition) {
      return 'Kịch bản tự động cần ít nhất 1 điều kiện về thiết bị hoặc PM2.5 '
          '(chỉ có khung giờ thì dùng tab Hẹn giờ).';
    }
    for (final a in [..._actions, ..._elseActions]) {
      final r = autoUnsafeReason(a, widget.devices);
      if (r != null) return r;
    }
    return null;
  }

  bool get _closesDoor => [..._actions, ..._elseActions].any((a) {
        final d = _device(a.deviceId);
        return d != null && _typeOf(d) == DeviceType.curtain && a.actionValue == 'close';
      });

  Future<void> _toggleAuto(bool on) async {
    if (!on) return setState(() => _auto = false);
    final problem = _autoProblem();
    if (problem != null) return _snack(problem, error: true);
    if (_closesDoor) {
      final ok = await showDialog<bool>(
        context: context,
        builder: (ctx) => AlertDialog(
          title: const Text('Tự động ĐÓNG cửa cuốn?'),
          content: const Text(
            'Hệ thống sẽ tự đóng cửa khi điều kiện đạt, không có ai bấm.\n\n'
            '• Cửa có thể hạ xuống lúc có người hoặc xe đang ở dưới — hãy chắc cửa có cảm biến chống kẹt.\n'
            '• Cửa mở bằng remote RF thì hệ thống KHÔNG biết là đang mở, nên sẽ không tự đóng được.',
          ),
          actions: [
            TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Hủy')),
            TextButton(onPressed: () => Navigator.pop(ctx, true), child: const Text('Vẫn bật')),
          ],
        ),
      );
      if (ok != true || !mounted) return;
    }
    setState(() => _auto = true);
  }

  Future<void> _save() async {
    final name = _name.text.trim();
    if (name.isEmpty) return _snack('Đặt tên cho kịch bản.', error: true);
    if (_actions.isEmpty) return _snack('Thêm ít nhất 1 hành động ở mục THÌ.', error: true);
    // Không còn điều kiện thì không có "ngược lại" / "tự động" — bỏ luôn khi lưu.
    final hasConditions = _conditions.isNotEmpty;
    final auto = hasConditions && _auto;
    if (auto) {
      final problem = _autoProblem();
      if (problem != null) return _snack(problem, error: true);
    }
    setState(() => _saving = true);
    final err = await SceneApi.save(
      id: widget.scene?.id,
      name: name,
      icon: _icon,
      actions: _actions,
      conditions: SceneConditions(operator: _operator, items: _conditions),
      elseActions: hasConditions ? _elseActions : const [],
      autoEnabled: auto,
      autoIntervalMin: _interval,
    );
    if (!mounted) return;
    setState(() => _saving = false);
    if (err != null) return _snack(err, error: true);
    Navigator.pop(context, true);
  }

  Future<void> _delete() async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text('Xóa kịch bản "${widget.scene!.name}"?'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Hủy')),
          TextButton(
            onPressed: () => Navigator.pop(ctx, true),
            child: const Text('Xóa', style: TextStyle(color: Colors.redAccent)),
          ),
        ],
      ),
    );
    if (ok != true) return;
    final err = await SceneApi.delete(widget.scene!.id);
    if (!mounted) return;
    if (err != null) return _snack(err, error: true);
    Navigator.pop(context, true);
  }

  // ---------------- Giao diện ----------------
  /// Khung 1 khối logic: nhãn lớn (NẾU / THÌ / NGƯỢC LẠI / TỰ ĐỘNG) + giải thích + nội dung.
  Widget _block(AppPalette p, {required String label, required String hint, required List<Widget> children,
      Color? accent}) {
    final color = accent ?? p.primary;
    // Nền nằm ở Material (không phải DecoratedBox) để ListTile/Switch bên trong
    // vẽ được hiệu ứng chạm; vạch màu bên trái chỉ là viền, bo góc nhờ clip.
    return Padding(
      padding: const EdgeInsets.only(bottom: 14),
      child: Material(
        color: p.surface,
        borderRadius: BorderRadius.circular(14),
        clipBehavior: Clip.antiAlias,
        child: Container(
          padding: const EdgeInsets.fromLTRB(14, 12, 14, 12),
          decoration: BoxDecoration(border: Border(left: BorderSide(color: color, width: 4))),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(label, style: TextStyle(color: color, fontSize: 13, fontWeight: FontWeight.w800, letterSpacing: 1)),
              const SizedBox(height: 2),
              Text(hint, style: TextStyle(color: p.textSub, fontSize: 12)),
              const SizedBox(height: 8),
              ...children,
            ],
          ),
        ),
      ),
    );
  }

  Widget _conditionsBlock(AppPalette p) => _block(
        p,
        label: 'NẾU',
        hint: _conditions.isEmpty
            ? 'Không có điều kiện — bấm là chạy ngay (tùy chọn).'
            : 'Không đọc được thiết bị (offline, cửa đang chạy) = chưa xác định → không chạy nhánh nào.',
        children: [
          if (_conditions.length >= 2) ...[
            SegmentedButton<String>(
              segments: const [
                ButtonSegment(value: 'AND', label: Text('Tất cả đều đúng', style: TextStyle(fontSize: 12))),
                ButtonSegment(value: 'OR', label: Text('Chỉ cần 1 đúng', style: TextStyle(fontSize: 12))),
              ],
              selected: {_operator},
              showSelectedIcon: false,
              onSelectionChanged: (v) => setState(() => _operator = v.first),
              style: SegmentedButton.styleFrom(
                backgroundColor: p.card,
                foregroundColor: p.textMain,
                selectedBackgroundColor: p.primary,
                selectedForegroundColor: Colors.white,
                side: BorderSide(color: p.outline),
              ),
            ),
            const SizedBox(height: 8),
          ],
          for (var i = 0; i < _conditions.length; i++) ...[
            if (i > 0)
              Center(
                child: Text(_operator == 'OR' ? 'HOẶC' : 'VÀ',
                    style: TextStyle(color: p.textSub, fontSize: 11, fontWeight: FontWeight.w700)),
              ),
            Card(
              color: p.card,
              child: ListTile(
                leading: Icon(_conditionIcon(_conditions[i])),
                title: Text(describeSceneCondition(_conditions[i], widget.devices)),
                onTap: () => _editCondition(i),
                trailing: IconButton(
                  tooltip: 'Xóa điều kiện',
                  icon: const Icon(Icons.close),
                  onPressed: () => setState(() => _conditions.removeAt(i)),
                ),
              ),
            ),
          ],
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton.icon(
              onPressed: _conditions.length >= maxSceneConditions ? null : _addCondition,
              icon: const Icon(Icons.rule),
              label: const Text('Thêm điều kiện'),
            ),
          ),
        ],
      );

  Widget _actionsBlock(AppPalette p, {required String label, required String hint,
      required List<SceneAction> list, required String keyPrefix, Color? accent}) {
    return _block(
      p,
      label: label,
      hint: hint,
      accent: accent,
      children: [
        ReorderableListView(
          shrinkWrap: true,
          physics: const NeverScrollableScrollPhysics(),
          buildDefaultDragHandles: false,
          // onReorderItem: newIndex ĐÃ được điều chỉnh cho phần tử bị gỡ ở oldIndex.
          onReorderItem: (oldIndex, newIndex) => setState(() {
            list.insert(newIndex, list.removeAt(oldIndex));
          }),
          children: [
            for (var i = 0; i < list.length; i++)
              Card(
                key: ValueKey('$keyPrefix$i-${list[i].deviceId}-${list[i].actionType}-${list[i].actionValue}'),
                color: p.card,
                child: ListTile(
                  leading: ReorderableDragStartListener(index: i, child: const Icon(Icons.drag_indicator)),
                  title: Text('${_device(list[i].deviceId)?['name'] ?? 'Thiết bị đã xóa'}'),
                  subtitle: Text(_device(list[i].deviceId) == null
                      ? 'Sẽ được bỏ qua khi chạy'
                      : deviceActionLabel(list[i].actionType, list[i].actionValue, _typeOf(_device(list[i].deviceId)!))),
                  trailing: IconButton(
                    icon: const Icon(Icons.close),
                    onPressed: () => setState(() => list.removeAt(i)),
                  ),
                ),
              ),
          ],
        ),
        Align(
          alignment: Alignment.centerLeft,
          child: TextButton.icon(
            onPressed: widget.devices.isEmpty ? null : () => _addAction(list),
            icon: const Icon(Icons.add),
            label: const Text('Thêm hành động'),
          ),
        ),
      ],
    );
  }

  Widget _autoBlock(AppPalette p) {
    final problem = _hasDeviceCondition ? null : 'Cần ít nhất 1 điều kiện về thiết bị hoặc PM2.5.';
    return _block(
      p,
      label: 'TỰ ĐỘNG',
      accent: Colors.orange,
      hint: 'Bật: hệ thống tự kiểm điều kiện theo chu kỳ, không cần bấm. Chỉ chạy khi kết quả ĐỔI '
          '(không đạt → đạt chạy THÌ, đạt → không đạt chạy NGƯỢC LẠI) — ai chỉnh tay ở giữa thì giữ nguyên.',
      children: [
        SwitchListTile(
          contentPadding: EdgeInsets.zero,
          title: const Text('Tự chạy khi điều kiện thay đổi'),
          subtitle: problem == null ? null : Text(problem, style: const TextStyle(color: Colors.orange, fontSize: 12)),
          value: _auto && problem == null,
          onChanged: problem == null ? _toggleAuto : null,
        ),
        if (_auto && problem == null) ...[
          Text('Kiểm tra mỗi', style: TextStyle(color: p.textSub, fontSize: 12)),
          const SizedBox(height: 6),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              for (final m in sceneAutoIntervals)
                ChoiceChip(
                  label: Text('$m phút'),
                  selected: _interval == m,
                  onSelected: (_) => setState(() => _interval = m),
                ),
            ],
          ),
          if (widget.scene?.autoLastDetail != null) ...[
            const SizedBox(height: 10),
            Text('Lần kiểm gần nhất: ${widget.scene!.autoLastDetail}',
                style: TextStyle(color: p.textSub, fontSize: 12)),
          ],
        ],
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    final p = context.palette;
    final hasConditions = _conditions.isNotEmpty;
    return Scaffold(
      appBar: AppBar(
        title: Text(widget.scene == null ? 'Kịch bản mới' : 'Sửa kịch bản'),
        actions: [
          if (widget.scene != null)
            IconButton(tooltip: 'Xóa', icon: const Icon(Icons.delete_outline, color: Colors.redAccent), onPressed: _delete),
        ],
      ),
      floatingActionButton: FloatingActionButton.extended(
        onPressed: _saving ? null : _save,
        backgroundColor: p.primary,
        foregroundColor: Colors.white,
        icon: _saving
            ? const SizedBox(width: 18, height: 18, child: CircularProgressIndicator(color: Colors.white, strokeWidth: 2))
            : const Icon(Icons.check),
        label: const Text('Lưu'),
      ),
      body: ListView(
        padding: const EdgeInsets.fromLTRB(16, 12, 16, 100),
        children: [
          TextField(
            controller: _name,
            maxLength: 40,
            style: TextStyle(color: p.textMain),
            decoration: const InputDecoration(labelText: 'Tên kịch bản', hintText: 'Ra khỏi nhà, Đóng cửa ban đêm...'),
          ),
          const SizedBox(height: 8),
          Wrap(
            spacing: 10,
            runSpacing: 10,
            children: [
              for (final e in sceneIcons.entries)
                ChoiceChip(
                  label: Icon(e.value, size: 20, color: _icon == e.key ? Colors.white : p.textMain),
                  selected: _icon == e.key,
                  selectedColor: p.primary,
                  showCheckmark: false,
                  onSelected: (_) => setState(() => _icon = e.key),
                ),
            ],
          ),
          const SizedBox(height: 20),
          _conditionsBlock(p),
          _actionsBlock(
            p,
            label: hasConditions ? 'THÌ' : 'HÀNH ĐỘNG',
            hint: hasConditions
                ? 'Chạy khi điều kiện ĐẠT — lần lượt từ trên xuống.'
                : 'Chạy lần lượt từ trên xuống.',
            list: _actions,
            keyPrefix: 'a',
          ),
          if (hasConditions)
            _actionsBlock(
              p,
              label: 'NGƯỢC LẠI',
              hint: 'Tùy chọn — chạy khi điều kiện KHÔNG đạt. Để trống = không làm gì.',
              list: _elseActions,
              keyPrefix: 'e',
              accent: p.textSub,
            ),
          if (hasConditions) _autoBlock(p),
          Container(
            padding: const EdgeInsets.all(12),
            decoration: BoxDecoration(color: p.card, borderRadius: BorderRadius.circular(12)),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Icon(Icons.lightbulb_outline, size: 18, color: p.textSub),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    describeSceneLogic(
                      conditions: _conditions,
                      operator: _operator,
                      actions: _actions,
                      elseActions: _elseActions,
                      autoEnabled: _auto && _hasDeviceCondition,
                      interval: _interval,
                      devices: widget.devices,
                    ),
                    style: TextStyle(color: p.textMain, fontSize: 13),
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

/// Hộp chọn ngưỡng PM2.5: Trên/Dưới + số µg/m³.
class _AirQualityDialog extends StatefulWidget {
  final String deviceId;
  final String deviceName;
  final bool above;
  final int value;

  const _AirQualityDialog({required this.deviceId, required this.deviceName, required this.above, required this.value});

  @override
  State<_AirQualityDialog> createState() => _AirQualityDialogState();
}

class _AirQualityDialogState extends State<_AirQualityDialog> {
  late bool _above = widget.above;
  late final TextEditingController _value = TextEditingController(text: '${widget.value}');

  @override
  void dispose() {
    _value.dispose();
    super.dispose();
  }

  int? get _parsed {
    final v = int.tryParse(_value.text.trim());
    return (v == null || v < _airMin || v > _airMax) ? null : v;
  }

  @override
  Widget build(BuildContext context) {
    final p = context.palette;
    return AlertDialog(
      title: Text('PM2.5 – ${widget.deviceName}'),
      content: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          SegmentedButton<bool>(
            segments: const [
              ButtonSegment(value: true, label: Text('Trên (>)')),
              ButtonSegment(value: false, label: Text('Dưới (<)')),
            ],
            selected: {_above},
            showSelectedIcon: false,
            onSelectionChanged: (v) => setState(() => _above = v.first),
          ),
          const SizedBox(height: 12),
          TextField(
            controller: _value,
            keyboardType: TextInputType.number,
            inputFormatters: [FilteringTextInputFormatter.digitsOnly, LengthLimitingTextInputFormatter(3)],
            onChanged: (_) => setState(() {}),
            decoration: InputDecoration(
              labelText: 'Ngưỡng (µg/m³)',
              errorText: _parsed == null ? 'Nhập số $_airMin–$_airMax' : null,
            ),
          ),
          const SizedBox(height: 8),
          Text(
            'Tham khảo: dưới 12 rất tốt, 12–35 tốt/trung bình, trên 35 kém. '
            'Máy offline hoặc chưa báo PM2.5 = chưa xác định (không chạy).',
            style: TextStyle(color: p.textSub, fontSize: 12),
          ),
        ],
      ),
      actions: [
        TextButton(onPressed: () => Navigator.pop(context), child: const Text('Hủy')),
        TextButton(
          onPressed: _parsed == null
              ? null
              : () => Navigator.pop(context, SceneCondition.air(widget.deviceId, above: _above, value: _parsed!)),
          child: const Text('Xong'),
        ),
      ],
    );
  }
}
