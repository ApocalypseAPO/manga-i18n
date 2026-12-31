"""Build the desktop and plugin icon bundles from the vector mark."""
from pathlib import Path
from shutil import copyfile

from PIL import Image
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


ROOT = Path(__file__).resolve().parent
ICONS = ROOT / "resources/icons"
MARK = ICONS / "icon.svg"
DOCUMENT = ROOT / "resources/static/mi18n-file.svg"


def build_bundle(source, name):
    renderer = QSvgRenderer(str(source))
    if not renderer.isValid():
        raise ValueError(source)
    image = QImage(1024, 1024, QImage.Format_RGBA8888)
    image.fill(0)
    with QPainter(image) as painter:
        renderer.render(painter)
    icon = Image.frombytes("RGBA", (1024, 1024), image.constBits())
    icon.save(ICONS / f"{name}.icns")
    icon.save(ICONS / f"{name}.ico", sizes=[(n, n) for n in (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)])


if __name__ == "__main__":
    svg = MARK.read_text(encoding="utf-8")
    body = svg.split(">", 1)[1].rsplit("</svg>", 1)[0]
    DOCUMENT.write_text(f'''<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128" viewBox="0 0 128 128">
  <path fill="#faf8ff" stroke="#9570ea" stroke-width="5" d="M27 6H81L113 38V111Q113 122 102 122H27Q15 122 15 110V18Q15 6 27 6Z"/>
  <path fill="#b99afc" d="M79 6V29Q79 40 90 40H113Z"/>
  <g transform="translate(26 35) scale(.6)">{body}  </g>
</svg>
''', encoding="utf-8")
    build_bundle(MARK, "icon")
    build_bundle(DOCUMENT, "file_icon")
    copyfile(MARK, ROOT.parent / "dsh-plugin/icon.svg")
