"""Build the optional no-console Windows wrapper for start.cmd."""
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parent


def icon(path):
    image = Image.new("RGBA", (512, 512))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((16, 16, 495, 495), radius=122, fill="#151b24",
                           outline="#344051", width=10)
    points = [(85, 270), (161, 270), (213, 130), (284, 374), (333, 241), (427, 241)]
    draw.line(points, fill="#59e5ba", width=35, joint="curve")
    for x, y in points:
        draw.ellipse((x-17, y-17, x+17, y+17), fill="#59e5ba")
    image.save(path, sizes=[(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)])


def build():
    framework = Path(os.environ["WINDIR"]) / "Microsoft.NET"
    compiler = framework / "Framework64/v4.0.30319/csc.exe"
    if not compiler.is_file():
        compiler = framework / "Framework/v4.0.30319/csc.exe"
    output = ROOT / "Token 悬浮窗.exe"
    with TemporaryDirectory() as temp:
        artwork = Path(temp) / "token.ico"
        icon(artwork)
        subprocess.run([compiler, "/nologo", "/target:winexe", "/optimize+", "/codepage:65001",
                        "/reference:System.Windows.Forms.dll", f"/win32icon:{artwork}",
                        f"/out:{output}", ROOT / "Launcher.cs"], check=True)
    print(output)


if __name__ == "__main__":
    build()
