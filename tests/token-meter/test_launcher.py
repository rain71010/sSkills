"""Exercise the Windows startup script without starting the actual overlay."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import venv
import control


@unittest.skipUnless(sys.platform == "win32", "Windows launcher")
class StartupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="悬浮窗 & ! ")
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        shutil.copyfile(Path(control.__file__).with_name("start.cmd"), self.folder / "start.cmd")
        (self.folder / "token_window.pyw").write_text("""
import sys
from pathlib import Path
from PySide6.QtWidgets import QApplication, QWidget
app = QApplication([])
widget = QWidget()
assert app.platformName() == 'offscreen'
Path('started').write_text(sys.executable, encoding='utf-8')
""", encoding="utf-8")

    def start(self):
        env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "VIRTUAL_ENV": "",
               "CONDA_PREFIX": str(Path(sys.executable).parent)}
        if Path(sys.executable).parent.name.lower() == "scripts":
            env["VIRTUAL_ENV"] = sys.prefix
        return subprocess.run(
            [os.environ["COMSPEC"], "/d", "/c", "start.cmd", "--quiet"],
            env=env, cwd=self.folder, capture_output=True, timeout=20,
        )

    def test_active_environment(self):
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        marker = self.folder / "started"
        for _ in range(100):
            if marker.exists() and marker.stat().st_size:
                break
            time.sleep(.1)
        self.assertEqual(Path(marker.read_text(encoding="utf-8")),
                         Path(sys.executable).with_name("pythonw.exe"))

    def test_local_environment_missing_dependencies(self):
        venv.EnvBuilder(with_pip=False).create(self.folder / ".venv")
        result = self.start()
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"-m pip install -r requirements.txt", result.stdout)
        self.assertFalse((self.folder / "started").exists())
