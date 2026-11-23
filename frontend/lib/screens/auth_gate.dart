import 'dart:async';

import 'package:flutter/material.dart';
import 'package:supabase_flutter/supabase_flutter.dart';

import '../core/auth_service.dart';
import '../core/config.dart';
import '../core/startup_cache.dart';
import '../theme/app_colors.dart';
import 'login_screen.dart';
import 'pending_screen.dart';

/// Năm trạng thái, không phải hai.
///
/// `loading` tồn tại vì nếu không có nó, cold start sẽ **nháy màn đăng nhập**
/// trong lúc session đã lưu chưa kịp resolve — người dùng tưởng mình bị đăng
/// xuất. `offline` tồn tại vì rớt mạng KHÁC hết phiên: đăng xuất người ta chỉ
/// vì Render đang ngủ là bắt gõ lại mật khẩu vô cớ.
enum _GateState { loading, signedOut, pending, offline, ready }

/// Quyết định hiển thị màn nào: đăng nhập, chờ duyệt, mất mạng, hay app chính.
class AuthGate extends StatefulWidget {
  /// Dựng app chính khi đã sẵn sàng. Nhận hồ sơ để không phải fetch lại.
  final Widget Function(HouseholdProfile profile) builder;

  const AuthGate({super.key, required this.builder});

  @override
  State<AuthGate> createState() => _AuthGateState();
}

class _AuthGateState extends State<AuthGate> {
  _GateState _state = _GateState.loading;
  HouseholdProfile? _profile;

  /// ⚠️ Phải cancel trong dispose — subscription không hủy sẽ gọi setState trên
  /// widget đã chết sau khi AuthGate bị thay thế.
  StreamSubscription<AuthState>? _authSub;

  @override
  void initState() {
    super.initState();

    if (AppConfig.authEnabled) {
      // CHỈ sự kiện đổi NGƯỜI đăng nhập. Stream này phát lại (replay) mọi sự
      // kiện cũ cho người nghe mới: trước đây `initialSession` + `tokenRefreshed`
      // (mở app sau >1 giờ) làm mỗi lần mở app gọi /api/me 2-3 lần, mỗi lần
      // quay về màn loading và dựng lại cả MainScreen — kể cả lần tự refresh
      // token mỗi giờ khi app đang mở.
      _authSub = AuthService.onAuthChange.listen((state) {
        final e = state.event;
        if (e == AuthChangeEvent.signedIn || e == AuthChangeEvent.signedOut) {
          if (mounted) _bootstrap();
        }
      }, onError: (_) {}); // refresh lỗi mạng: không phải đăng xuất
      // 401 từ bất kỳ API nào -> quay về màn đăng nhập.
      AuthService.onUnauthorized = () {
        if (mounted) setState(() => _state = _GateState.signedOut);
      };
    }

    _bootstrap();
  }

  @override
  void dispose() {
    _authSub?.cancel();
    AuthService.onUnauthorized = null;
    super.dispose();
  }

  /// Đang chạy dở thì dùng chung — tránh 2 lần /api/me song song đua nhau
  /// ghi trạng thái (vd. initState + sự kiện đăng nhập cùng lúc).
  Future<void>? _inFlight;

  Future<void> _bootstrap() => _inFlight ??= _run().whenComplete(() => _inFlight = null);

  Future<void> _run() async {
    // Chưa cấu hình Supabase: app chạy y như trước khi có đăng nhập, khớp với
    // backend đang để xác thực TẮT. Không có nhánh này thì một bản build thiếu
    // khóa sẽ kẹt ở màn login vĩnh viễn — không ai vào được nhà mình.
    if (!AppConfig.authEnabled) {
      if (mounted) {
        setState(() {
          _profile = HouseholdProfile.openHouse;
          _state = _GateState.ready;
        });
      }
      return;
    }

    if (!AuthService.isLoggedIn && await AuthService.readAppToken() == null) {
      if (mounted) setState(() => _state = _GateState.signedOut);
      return;
    }
    if (!mounted) return;

    // Đang ở trong app (làm mới ngầm) hoặc vào NGAY bằng hồ sơ lần trước rồi
    // xác minh /api/me ở nền — không bắt người dùng nhìn màn loading chờ mạng.
    // Cache chỉ để hiển thị sớm: mọi lệnh vẫn qua backend kiểm quyền, và kết
    // quả /api/me ngay sau đó quyết định (401 → đăng xuất, hết active → chờ).
    var inApp = _state == _GateState.ready;
    if (!inApp) {
      final cached = await StartupCache.loadProfile(currentUserId: AuthService.user?.id);
      if (!mounted) return;
      if (cached != null) {
        inApp = true;
        setState(() {
          _profile = cached;
          _state = _GateState.ready;
        });
      } else {
        setState(() => _state = _GateState.loading);
      }
    }

    final me = await fetchMe();
    if (!mounted) return;

    switch (me.result) {
      case MeResult.ok:
        final profile = me.profile!;
        // Làm mới app-token mỗi lần vào app: Home Widget và shortcut đọc nó ở
        // isolate nền, nơi không có cách nào tự xin token.
        unawaited(AuthService.refreshAppToken());
        unawaited(StartupCache.saveProfile(profile));
        setState(() {
          _profile = profile;
          _state = profile.isActive ? _GateState.ready : _GateState.pending;
        });
      case MeResult.unauthorized:
        await AuthService.handleUnauthorized();
        if (mounted) setState(() => _state = _GateState.signedOut);
      case MeResult.offline:
      case MeResult.serverError:
        // Đã vào app bằng cache: ở lại — Dashboard tự hiện băng "Mất kết nối"
        // và chặn điều khiển. Chưa có gì để hiện thì ra màn mất mạng như cũ.
        if (!inApp) setState(() => _state = _GateState.offline);
    }
  }

  Future<void> _signOut() async {
    await AuthService.signOut();
    if (mounted) setState(() => _state = _GateState.signedOut);
  }

  @override
  Widget build(BuildContext context) {
    switch (_state) {
      case _GateState.loading:
        return const _LoadingScreen();
      case _GateState.signedOut:
        return LoginScreen(onSignedIn: _bootstrap);
      case _GateState.pending:
        return PendingScreen(
          profile: _profile!,
          onRetry: _bootstrap,
          onSignOut: _signOut,
        );
      case _GateState.offline:
        return OfflineScreen(onRetry: _bootstrap, onSignOut: _signOut);
      case _GateState.ready:
        return widget.builder(_profile!);
    }
  }
}

class _LoadingScreen extends StatelessWidget {
  const _LoadingScreen();

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: context.palette.background,
      body: Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(Icons.home_rounded, size: 56, color: context.palette.primary),
            const SizedBox(height: 20),
            const SizedBox(
              height: 24,
              width: 24,
              child: CircularProgressIndicator(strokeWidth: 2),
            ),
          ],
        ),
      ),
    );
  }
}
