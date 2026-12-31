"""Desktop-only commands. Read-only usage queries are handled by snapshot.py."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def socket_name():
    return 'CodexTokenMeter-' + os.getenv('USERNAME', 'local')


def dispatch(window, request):
    """Only local display options may be changed, never files or arbitrary commands."""
    action = request.get('action') if isinstance(request, dict) else None
    if action not in ('open', 'status', 'close', 'configure', 'reset'):
        return {'error': 'invalid action'}
    if action == 'close':
        return {'closing': True}
    if action in ('open', 'reset'):
        if action == 'reset':
            window.home()
            window.remember()
        window.show()
        window.raise_()
    if action in ('open', 'configure'):
        options = {k: request[k] for k in ('seconds', 'group', 'cache', 'private') if k in request}
        if options:
            window.configure(**options)
    return {'running': True, 'seconds': window.seconds, 'group': window.group,
            'include_cache': window.include_cache, 'private': window.private,
            'ready': window.ready, 'warning': window.warning}


def listen(app, window):
    from PySide6.QtCore import QTimer
    from PySide6.QtNetwork import QLocalServer

    server = QLocalServer(app)
    server.setSocketOptions(QLocalServer.UserAccessOption)

    def attach(peer):
        peer.setReadBufferSize(2049)
        timer = QTimer(peer)
        timer.setSingleShot(True)
        timer.timeout.connect(peer.abort)
        timer.start(3000)

        def receive():
            if not peer.canReadLine():
                return
            try:
                reply = dispatch(window, json.loads(bytes(peer.readLine())))
            except (ValueError, TypeError, RecursionError):
                reply = {'error': 'invalid request'}
            peer.write(json.dumps(reply).encode('ascii') + b'\n')
            peer.disconnectFromServer()
            if reply.get('closing'):
                QTimer.singleShot(80, app.quit)

        peer.disconnected.connect(peer.deleteLater)
        peer.readyRead.connect(receive)
        receive()

    def accept():
        while server.hasPendingConnections():
            attach(server.nextPendingConnection())

    server.newConnection.connect(accept)
    if not server.listen(socket_name()):
        window.control_warning = '本机窗口控制暂不可用'
    return server


def exchange(request):
    from PySide6.QtNetwork import QLocalSocket

    sock = QLocalSocket()
    sock.connectToServer(socket_name())
    if not sock.waitForConnected(200):
        if sock.error() == QLocalSocket.LocalSocketError.SocketAccessError:
            return {'error': '无法访问当前用户的桌面通信管道，请在本机交互桌面运行'}
        return None
    sock.write(json.dumps(request).encode('ascii') + b'\n')
    sock.flush()
    while not sock.canReadLine():
        if not sock.waitForReadyRead(1500) and not sock.canReadLine():
            return {'error': '窗口未响应，请从右键菜单退出旧版后重试'}
    return json.loads(bytes(sock.readLine()))


def run(message):
    response = exchange(message)
    if response is not None:
        return response
    if message['action'] != 'open':
        if message['action'] in ('configure', 'reset'):
            return {'running': False, 'error': '请先打开悬浮窗'}
        return {'running': False}
    if os.name != 'nt':
        return {'error': '桌面悬浮窗需要 Windows'}
    python = Path(sys.executable).with_name('pythonw.exe')
    script = Path(__file__).with_name('token_window.pyw')
    env = dict(os.environ)
    env['PATH'] = os.pathsep.join([str(python.parent), str(python.parent / 'Library/bin'),
                                   env.get('PATH', '')])
    child = subprocess.Popen([str(python), '-E', '-B', str(script)], cwd=script.parent,
                             env=env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        time.sleep(.15)
        response = exchange(message)
        if response is not None:
            return response
        if child.poll() is not None:
            break
    return {'error': '未能连接悬浮窗，请检查桌面环境和 Python 依赖'}


def main():
    parser = argparse.ArgumentParser(description='控制本机 Token 悬浮窗')
    commands = parser.add_subparsers(dest='action', required=True)
    for name in ('close', 'status', 'reset'):
        commands.add_parser(name)
    for name in ('open', 'configure'):
        p = commands.add_parser(name, argument_default=argparse.SUPPRESS)
        p.add_argument('--seconds', type=int, choices=(10, 30, 60))
        p.add_argument('--group', choices=('session', 'project', 'model'))
        p.add_argument('--cache', action=argparse.BooleanOptionalAction)
        p.add_argument('--private', action=argparse.BooleanOptionalAction)
    request = vars(parser.parse_args())
    try:
        from PySide6.QtCore import QCoreApplication
        app = QCoreApplication(sys.argv)
        reply = run(request)
    except ImportError:
        reply = {'error': '缺少桌面依赖，请用当前 Python 安装同目录 requirements.txt'}
    except (OSError, ValueError) as err:
        reply = {'error': type(err).__name__}
    print(json.dumps(reply))
    return 1 if 'error' in reply else 0


if __name__ == '__main__':
    sys.exit(main())
