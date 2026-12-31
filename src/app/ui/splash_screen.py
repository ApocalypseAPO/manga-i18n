from app.branding import APP_NAME, ICONS, MARK
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QWidget, QPushButton, QHBoxLayout


class SplashScreen(QWidget):
    cancelled = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(APP_NAME)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(480, 264)
        self.cover = QSvgRenderer(str(ICONS / "splash.svg"), self)
        self.mark = QSvgRenderer(MARK, self)
        self._drag_pos = None

        bar = QHBoxLayout(self)
        bar.setContentsMargins(0, 10, 10, 0)
        bar.setSpacing(4)
        bar.addStretch()
        self.minimize_btn = QPushButton("−")
        self.minimize_btn.setToolTip(self.tr("Minimize"))
        self.minimize_btn.clicked.connect(self.showMinimized)
        self.cancel_btn = QPushButton("×")
        self.cancel_btn.setToolTip(self.tr("Cancel and exit"))
        self.cancel_btn.setObjectName("cancelBtn")
        self.cancel_btn.clicked.connect(self._on_cancel)
        for button in (self.minimize_btn, self.cancel_btn):
            button.setFixedSize(26, 26)
            button.setAccessibleName(button.toolTip())
            bar.addWidget(button, 0, Qt.AlignTop)
        self.setStyleSheet("""
            QPushButton { background: rgba(23, 12, 47, 185); color: white;
                          border: none; border-radius: 13px; font-size: 18px; }
            QPushButton:hover { background: #693ad3; }
            #cancelBtn:hover { background: #ce395d; }
        """)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            outline = QPainterPath()
            outline.addRoundedRect(QRectF(self.rect()), 14, 14)
            painter.setClipPath(outline)
            self.cover.render(painter, QRectF(self.rect()))
            # Screen-tone dots dissolve towards the centre of the cover.
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(215, 192, 255, 75))
            for y in range(0, 266, 7):
                for x in range(0, 140, 7):
                    radius = 1.65 - (x + 264 - y) / 100
                    if radius < .3:
                        break
                    painter.drawEllipse(QPointF(x + y % 2 * 3.5, y), radius, radius)
            self.mark.render(painter, QRectF(34, 58, 74, 74))
            title = QFont(self.font())
            title.setPixelSize(35)
            title.setWeight(QFont.Bold)
            title.setLetterSpacing(QFont.AbsoluteSpacing, -1)
            painter.setFont(title)
            painter.setPen(QColor("#faf7ff"))
            painter.drawText(36, 173, self.windowTitle())

    def _on_cancel(self):
        """Handle cancel button click."""
        self.cancelled.emit()
        self.close()
        
    def finish(self, main_window):
        """Close the splash screen and show the main window."""
        if main_window:
            main_window.show()
        self.close()
        
    def mousePressEvent(self, event):
        """Enable dragging the splash screen."""
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            
    def mouseMoveEvent(self, event):
        """Handle dragging the splash screen."""
        if event.buttons() == Qt.MouseButton.LeftButton and self._drag_pos is not None:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            
    def mouseReleaseEvent(self, event):
        """Stop dragging."""
        self._drag_pos = None

