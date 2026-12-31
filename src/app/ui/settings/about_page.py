from PySide6 import QtWidgets, QtGui
from app.branding import APP_NAME, MARK
from ..dayu_widgets.label import MLabel
from app.version import __version__

class AboutPage(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(20)

        heading = QtWidgets.QHBoxLayout()
        mark = QtWidgets.QLabel()
        mark.setPixmap(QtGui.QIcon(MARK).pixmap(36, 36))
        heading.addWidget(mark)
        heading.addWidget(MLabel(APP_NAME).h3())
        heading.addStretch()
        layout.addLayout(heading)
        
        # Version Info
        version_layout = QtWidgets.QHBoxLayout()
        version_title = MLabel(self.tr("Current Version:")).strong()
        self.version_value = MLabel(__version__)
        version_layout.addWidget(version_title)
        version_layout.addWidget(self.version_value)
        version_layout.addStretch()
        
        layout.addLayout(version_layout)
        
        layout.addStretch()
        
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Maximum)
