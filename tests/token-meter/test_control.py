"""Exercise display controls without touching the installed window or user settings."""
import json
import os
import runpy
import tempfile
import time
from pathlib import Path
import subprocess
import sys
import unittest
from uuid import uuid4

import control
from meter import Event
from labels import Label


class TestControl(unittest.TestCase):
    def test_preferences_are_constant_size_and_only_stale_own_file_is_removed(self):
        script = Path(control.__file__).with_name('token_window.pyw')
        preferences = runpy.run_path(str(script))['Preferences']
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            path = directory / 'token-meter.json'
            path.write_text('{}', encoding='utf-8')
            tmp = path.with_suffix('.tmp')
            other = directory / 'another-plugin.tmp'
            for p in [tmp, other]:
                p.write_text('do not touch', encoding='utf-8')
            prefs = preferences(directory)
            prefs.cleanup()
            self.assertTrue(tmp.exists())
            stale = time.time() - 7200
            for p in [tmp, other]:
                os.utime(p, (stale, stale))
            prefs.cleanup()
            self.assertFalse(tmp.exists())
            self.assertTrue(other.exists())
            for i in range(200):
                prefs.update(seconds=30, group='session', private=True,
                             cache=False, position=[i, i])
            self.assertLess(path.stat().st_size, 256)
            self.assertEqual(set(directory.iterdir()), {path, other})

    def test_groups_and_privacy(self):
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'
        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest
        from overlay import MeterWindow

        app = QApplication.instance() or QApplication([])
        w = MeterWindow({})
        w.show()
        events = [Event(100, 'a', 'm1', 15, 8, 3), Event(95, 'a', 'm2', 30, 5, 4),
                  Event(99, 'b', 'm1', 60, 8, 1)]
        labels = {t: Label('PRIVATE_PROJECT', 'PRIVATE_TITLE', 'PRIVATE_AGENT') for t in 'ab'}
        w.refresh(events, labels, 103)
        w.expand()
        app.processEvents()
        QTest.mouseClick(w.details, Qt.LeftButton, Qt.NoModifier, QPoint(110, 158))
        self.assertEqual(w.group, 'project')
        row, = w.view.rows
        self.assertEqual((row.amount, row.models, row.sessions, row.age), (105, 2, 2, 3))
        QTest.mouseClick(w.details, Qt.LeftButton, Qt.NoModifier, QPoint(170, 158))
        self.assertEqual(w.group, 'model')
        self.assertEqual([(r.model, r.amount, r.sessions) for r in w.view.rows],
                         [('m1', 75, 2), ('m2', 30, 1)])
        result = control.dispatch(w, {'action': 'configure', 'group': 'session',
                                      'private': True, 'cache': False})
        self.assertTrue(result['private'])
        self.assertFalse(result['include_cache'])
        self.assertEqual(w.view.total, 84)
        for row in w.view.rows:
            self.assertNotIn('PRIVATE', repr(w.details.row_text(row)))
        self.assertNotIn('PRIVATE', repr(w.settings))
        self.assertTrue(w.maintenance.isActive())
        self.assertEqual(w.maintenance.interval(), 60_000)
        w.refresh([], {}, 300)
        w.maintenance.timeout.emit()
        self.assertNotIn('PRIVATE', repr(w.aliases))
        self.assertFalse(w.next_alias)
        self.assertTrue(control.dispatch(w, {'action': 'other'}).get('error'))
        w.details.hide()
        w.hide()
        w.details.deleteLater()
        w.deleteLater()

    def test_local_commands(self):
        # A unique per-test pipe, with no real data reader, no disk writes and no desktop.
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', USERNAME=uuid4().hex)
        root = Path(control.__file__).parent
        server = """from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
from overlay import MeterWindow
from control import listen
app=QApplication([])
app.setQuitOnLastWindowClosed(False)
window=MeterWindow({})
server=listen(app, window)
QTimer.singleShot(25000, app.quit)
app.exec()
"""
        proc = subprocess.Popen([sys.executable, '-B', '-c', server], cwd=root, env=env)
        try:
            def send(*options):
                raw = subprocess.check_output([sys.executable, '-B', 'control.py', *options],
                                              cwd=root, env=env, timeout=10)
                return json.loads(raw)
            for _ in range(10):
                if send('status')['running']:
                    break
            else:
                self.fail('No test server')
            result = send('configure', '--seconds', '30', '--private', '--no-cache', '--group', 'model')
            self.assertEqual(result['seconds'], 30)
            self.assertTrue(result['private'])
            self.assertEqual(result, send('status'))
            self.assertTrue(send('close')['closing'])
            self.assertEqual(proc.wait(5), 0)
            self.assertFalse(send('status')['running'])
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(5)


if __name__ == '__main__':
    unittest.main()
