import 'dart:async';

import 'package:flutter/material.dart';

import '../core/device_api.dart';
import '../core/device_type.dart';
import '../core/household_api.dart';
import '../theme/app_colors.dart';

/// Hiệu chỉnh cửa cuốn (chủ nhà): đo thời gian mở/đóng hết hành trình + đặt các
/// mức mở theo %. Cửa hiện tại KHÔNG báo vị trí, nên backend chạy tới % bằng
/// thời gian: mở X% = chạy lệnh mở trong X% · thời gian mở hết rồi dừng.
/// Pop trả door_config đã lưu (Map) để card cập nhật ngay.
class DoorSetupScreen extends StatefulWidget {
  final Map<String, dynamic> device;
  const DoorSetupScreen({super.key, required this.device});

  @override
  State<DoorSetupScreen> createState() => _DoorSetupScreenState();
}

class _PresetRow {
  final TextEditingController name;
  double percent; // % MỞ cuối (với preset ĐÓNG = phần chừa lại)
  bool close; // true = "đóng chừa", false = "mở tới"
  _PresetRow(String n, this.percent, {this.close = false}) : name = TextEditingController(text: n);
}

class _DoorSetupScreenState extends State<DoorSetupScreen> {
  late final TextEditingController _openCtrl;
  late final TextEditingController _closeCtrl;
  final List<_PresetRow> _presets = [];
  String? _measuring; // 'open' | 'close' khi đang bấm giờ
  final Stopwatch _sw = Stopwatch();
  Timer? _tick;
  bool _busy = false;

  String get _brand => '${widget.device['brand']}'.toLowerCase();
  String get _id => '${widget.device['id']}';

  @override
  void initState() {
    super.initState();
    final cfg = doorConfigOf(widget.device);
    _openCtrl = TextEditingController(text: cfg?['open_s']?.toString() ?? '');
    _closeCtrl = TextEditingController(text: cfg?['close_s']?.toString() ?? '');
    final presets = doorPresetsOf(widget.device);
    if (cfg == null) {
      // Gợi ý ban đầu: mở nửa, hé khe ánh sáng, và đóng xuống chừa khe.
      _presets.addAll([
        _PresetRow('Mở nửa', 50),
        _PresetRow('Hé sáng', 10),
        _PresetRow('Đóng chừa', 20, close: true),
      ]);
    } else {
      _presets.addAll(presets.map((p) => _PresetRow(p.name, p.percent.toDouble(), close: p.close)));
    }
  }

  @override
  void dispose() {
    _tick?.cancel();
    _openCtrl.dispose();
    _closeCtrl.dispose();
    for (final p in _presets) {
      p.name.dispose();
    }
    super.dispose();
  }

  void _snack(String msg, {bool error = false}) {
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(content: Text(msg), backgroundColor: error ? Colors.redAccent : null),
    );
  }

  Future<void> _send(String mode) async {
    setState(() => _busy = true);
    final err = await DeviceApi.sendMode(_brand, _id, mode);
    if (!mounted) return;
    setState(() => _busy = false);
    if (err != null) _snack(err, error: true);
  }

  /// Bắt đầu đo: gửi lệnh, chạy đồng hồ; người dùng bấm lại khi cửa chạm đầu mút.
  Future<void> _startMeasure(String dir) async {
    setState(() => _busy = true);
    final err = await DeviceApi.sendMode(_brand, _id, dir);
    if (!mounted) return;
    setState(() => _busy = false);
    if (err != null) {
      _snack(err, error: true);
      return;
    }
    _sw
      ..reset()
      ..start();
    _tick = Timer.periodic(const Duration(milliseconds: 100), (_) => setState(() {}));
    setState(() => _measuring = dir);
  }

  void _stopMeasure() {
    _sw.stop();
    _tick?.cancel();
    final secs = (_sw.elapsedMilliseconds / 100).round() / 10;
    setState(() {
      (_measuring == 'open' ? _openCtrl : _closeCtrl).text = '$secs';
      _measuring = null;
    });
  }

  Future<void> _save() async {
    final open = double.tryParse(_openCtrl.text.replaceAll(',', '.'));
    final close = double.tryParse(_closeCtrl.text.replaceAll(',', '.'));
    if (open == null || close == null || open < 3 || close < 3 || open > 120 || close > 120) {
      _snack('Thời gian mở/đóng phải từ 3 đến 120 giây', error: true);
      return;
    }
    final presets = [
      for (final p in _presets)
        if (p.name.text.trim().isNotEmpty)
          {'name': p.name.text.trim(), 'percent': p.percent.round(), 'dir': p.close ? 'close' : 'open'},
    ];
    final cfg = {'open_s': open, 'close_s': close, 'presets': presets};
    setState(() => _busy = true);
    final err = await HouseholdApi.updateDevice(_id, doorConfig: cfg);
    if (!mounted) return;
    setState(() => _busy = false);
    if (err != null) {
      _snack(err, error: true);
      return;
    }
    Navigator.pop(context, cfg);
  }

  Widget _measureTile(String dir, String title, TextEditingController ctrl) {
    final p = context.palette;
    final active = _measuring == dir;
    return Row(children: [
      Expanded(
        child: TextField(
          controller: ctrl,
          keyboardType: const TextInputType.numberWithOptions(decimal: true),
          style: TextStyle(color: p.textMain),
          decoration: InputDecoration(labelText: title, suffixText: 'giây'),
        ),
      ),
      const SizedBox(width: 12),
      active
          ? FilledButton.icon(
              style: FilledButton.styleFrom(backgroundColor: Colors.redAccent),
              icon: const Icon(Icons.flag),
              label: Text('Đã ${dir == 'open' ? 'mở' : 'đóng'} hết • ${(_sw.elapsedMilliseconds / 1000).toStringAsFixed(1)}s'),
              onPressed: _stopMeasure,
            )
          : OutlinedButton.icon(
              icon: const Icon(Icons.timer_outlined),
              label: Text('Đo ${dir == 'open' ? 'MỞ' : 'ĐÓNG'}'),
              onPressed: (_busy || _measuring != null) ? null : () => _startMeasure(dir),
            ),
    ]);
  }

  @override
  Widget build(BuildContext context) {
    final p = context.palette;
    final hint = TextStyle(color: p.textSub, height: 1.35);
    return Scaffold(
      appBar: AppBar(title: Text('Cài đặt ${widget.device['name']}')),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          Text('1. Đo thời gian chạy hết hành trình', style: TextStyle(color: p.textMain, fontWeight: FontWeight.bold)),
          const SizedBox(height: 6),
          Text(
            'Đóng hết cửa trước. Bấm "Đo MỞ" rồi bấm lại đúng lúc cửa mở hết. '
            'Tương tự với "Đo ĐÓNG" khi cửa đang mở hết. Sửa tay con số nếu cần.',
            style: hint,
          ),
          const SizedBox(height: 8),
          Wrap(spacing: 8, children: [
            OutlinedButton(onPressed: _busy || _measuring != null ? null : () => _send('close'), child: const Text('Đóng hết')),
            OutlinedButton(onPressed: _busy || _measuring != null ? null : () => _send('open'), child: const Text('Mở hết')),
            OutlinedButton(onPressed: _busy ? null : () => _send('stop'), child: const Text('Dừng')),
          ]),
          const SizedBox(height: 8),
          _measureTile('open', 'Thời gian MỞ hết', _openCtrl),
          const SizedBox(height: 8),
          _measureTile('close', 'Thời gian ĐÓNG hết', _closeCtrl),
          const SizedBox(height: 24),
          Text('2. Các mức mở / đóng (% MỞ: 0 = đóng hết, 100 = mở hết)',
              style: TextStyle(color: p.textMain, fontWeight: FontWeight.bold)),
          const SizedBox(height: 6),
          Text(
            'MỞ tới X%: cửa chạy lên rồi dừng (vd "Mở nửa" 50%). ĐÓNG chừa X%: cửa chạy xuống, chừa lại X% '
            '(vd "Đóng chừa" 20%). Khi không biết cửa đang ở đâu, mức MỞ sẽ đóng hết trước rồi mở lên; '
            'mức ĐÓNG sẽ mở hết trước rồi đóng xuống. Vị trí là ước lượng theo thời gian (cửa không có '
            'cảm biến) — lệch thì chỉnh % hoặc đo lại.',
            style: hint,
          ),
          for (final (i, row) in _presets.indexed)
            Card(
              color: p.card,
              margin: const EdgeInsets.only(top: 8),
              child: Padding(
                padding: const EdgeInsets.fromLTRB(12, 4, 4, 4),
                child: Column(children: [
                  Row(children: [
                    Expanded(
                      child: TextField(
                        controller: row.name,
                        maxLength: 30,
                        style: TextStyle(color: p.textMain),
                        decoration: const InputDecoration(labelText: 'Tên', counterText: ''),
                      ),
                    ),
                    IconButton(
                      icon: const Icon(Icons.delete_outline),
                      onPressed: () => setState(() => _presets.removeAt(i).name.dispose()),
                    ),
                  ]),
                  Row(children: [
                    SegmentedButton<bool>(
                      segments: const [
                        ButtonSegment(value: false, icon: Icon(Icons.arrow_upward, size: 16), label: Text('Mở')),
                        ButtonSegment(value: true, icon: Icon(Icons.arrow_downward, size: 16), label: Text('Đóng')),
                      ],
                      selected: {row.close},
                      showSelectedIcon: false,
                      onSelectionChanged: (s) => setState(() => row.close = s.first),
                    ),
                    const SizedBox(width: 12),
                    Expanded(
                      child: Text(
                        row.close
                            ? 'Chừa ${row.percent.round()}% (đóng ${100 - row.percent.round()}%)'
                            : 'Mở tới ${row.percent.round()}%',
                        style: TextStyle(color: p.primary, fontWeight: FontWeight.bold),
                      ),
                    ),
                  ]),
                  Slider(
                    value: row.percent,
                    min: 1,
                    max: 99,
                    divisions: 98,
                    label: '${row.percent.round()}%',
                    onChanged: (v) => setState(() => row.percent = v),
                  ),
                ]),
              ),
            ),
          if (_presets.length < 8)
            Align(
              alignment: Alignment.centerLeft,
              child: TextButton.icon(
                icon: const Icon(Icons.add),
                label: const Text('Thêm mức'),
                onPressed: () => setState(() => _presets.add(_PresetRow('Mức mới', 30))),
              ),
            ),
          const SizedBox(height: 16),
          FilledButton(onPressed: _busy || _measuring != null ? null : _save, child: const Text('Lưu')),
        ],
      ),
    );
  }
}
