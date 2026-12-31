from PySide6 import QtWidgets
from ..dayu_widgets.label import MLabel
from ..dayu_widgets.line_edit import MLineEdit
from ..dayu_widgets.text_edit import MTextEdit
from ..dayu_widgets.check_box import MCheckBox


class LlmsPage(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(MLabel(self.tr("Local translation")).h3())
        hint = MLabel(self.tr(
            "Start an OpenAI-compatible model on this computer. Enter its base URL and model name. "
            "Only loopback addresses are supported."
        ))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        form = QtWidgets.QFormLayout()
        self.api_url = MLineEdit()
        self.api_url.setPlaceholderText("http://127.0.0.1:1234/v1")
        self.model = MLineEdit()
        form.addRow(self.tr("Base URL"), self.api_url)
        form.addRow(self.tr("Model name"), self.model)
        layout.addLayout(form)
        layout.addWidget(MLabel(self.tr("Extra Context:")))
        self.extra_context = MTextEdit()
        self.extra_context.setMinimumHeight(160)
        layout.addWidget(self.extra_context)
        self.image_checkbox = MCheckBox(self.tr("Provide Image as Input to AI"))
        layout.addWidget(self.image_checkbox)
        layout.addStretch()
