"""Launch the local Windows overlay with pythonw or the supplied launcher."""
import json
import os
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QLockFile, QThread, Signal, QStandardPaths
from PySide6.QtWidgets import QApplication

from control import exchange, listen
from labels import Labels
from meter import Meter
from overlay import MeterWindow

BASE = Path(__file__).resolve().parent


class Preferences(dict):
    def __init__(self, directory=None):
        if directory is None:
            directory = Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))
        self.path = directory / 'token-meter.json'
        self.cleanup()
        source = self.path if self.path.exists() else BASE / 'token-meter.json'
        try:
            contents = json.loads(source.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            contents = {}
        allowed = ('seconds', 'cache', 'group', 'private', 'position')
        super().__init__({k: contents[k] for k in allowed if isinstance(contents, dict) and k in contents})

    def cleanup(self):
        """Only remove this application's abandoned settings write, never scan logs."""
        tmp = self.path.with_suffix('.tmp')
        try:
            if not tmp.is_symlink() and tmp.is_file() and time.time() - tmp.stat().st_mtime >= 3600:
                tmp.unlink()
        except OSError:
            pass

    def update(self, **values):
        if all(k in self and self[k] == v for k, v in values.items()):
            return
        super().update(**values)
        tmp = self.path.with_suffix('.tmp')
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if tmp.is_symlink():
                return
            tmp.write_text(json.dumps(self), encoding='utf-8')
            tmp.replace(self.path)
        except OSError:
            pass  # A read-only installation can still be used.


class Reader(QThread):
    sampled = Signal(object, object, float, str)

    def __init__(self, home):
        super().__init__()
        self.home = home
        self.stop = threading.Event()

    def run(self):
        meter = labels = None
        while not self.stop.is_set():
            start = time.monotonic()
            now = time.time()
            try:
                if meter is None:
                    meter = Meter(self.home)
                events, meta, warning = meter.poll(now)
                try:
                    if labels is None:
                        labels = Labels(self.home)
                    names = labels.resolve({e.thread for e in events if e.at > now - 60}, meta)
                except Exception:
                    names = {}
                    warning = warning or '暂时无法读取会话名称'
                self.sampled.emit(list(events), names, now, warning)
            except Exception as error:
                self.sampled.emit([], {}, now, f'用量读取失败，稍后重试 · {type(error).__name__}')
                meter = None
            self.stop.wait(max(.1, 1 - (time.monotonic() - start)))


def main():
    app = QApplication(sys.argv)
    app.setApplicationName('Token 悬浮窗')
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet('QToolTip {background: #202936; color: #f1f5fc; border: 1px solid #475668; padding: 6px;}')

    lock = QLockFile(str(Path(QStandardPaths.writableLocation(QStandardPaths.TempLocation))
                         / 'codex-token-meter.lock'))
    if not lock.tryLock(150):
        exchange({'action': 'reset'})
        return 0
    window = MeterWindow(Preferences())
    window.maintenance.timeout.connect(window.settings.cleanup)
    server = listen(app, window)
    home = Path(os.getenv('CODEX_HOME') or Path.home() / '.codex').expanduser()
    reader = Reader(home)
    reader.sampled.connect(window.refresh)
    window.show()
    reader.start()
    try:
        return app.exec()
    finally:
        reader.stop.set()
        reader.wait()
        server.close()
        lock.unlock()


if __name__ == '__main__':
    sys.exit(main())
