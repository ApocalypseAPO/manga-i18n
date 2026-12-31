"""DSH controls in the rightmost workspace splitter pane."""
from pathlib import Path

from PySide6 import QtCore, QtWidgets
from PySide6.QtCore import Qt

from app.projects import archive
from app.ui.dayu_widgets.check_box import MCheckBox
from app.ui.dayu_widgets.divider import MDivider
from app.ui.dayu_widgets.label import MLabel
from app.ui.dayu_widgets.progress_bar import MProgressBar
from app.ui.dayu_widgets.push_button import MPushButton
from app.ui.dayu_widgets.text_edit import MTextEdit


_ACTIONS = {
    "begin": "开始批次", "end": "结束批次", "insert": "插入页面", "move": "移动页面", "remove": "删除页面", "visit":"查看页面",
    "select": "选择页面", "preprocess": "预处理", "detect": "检测", "ocr": "识别",
    "segment": "分割", "clean": "清除", "reset_clean": "恢复原图", "settings": "设置",
    "clear_boxes": "清空选框", "blocks": "编辑文本块", "brush": "掩膜画笔", "patch": "覆色补丁",
    "translations": "回填译稿", "replace": "替换", "render": "渲染", "export": "导出",
    "pages": "读取页面", "manuscript": "读取文稿", "preview": "预览",
    "status": "检查项目", "progress": "查询进度", "audit": "查询记录", "cancel": "取消",
}
_STATES = {
    "active": "操作中 · 已锁定", "review": "待审核 · 已锁定", "exported": "已导出",
    "publishing": "写入未完成，请重试",
    "approved": "已通过", "rejected": "已拒绝",
}


def _label():
    label = MLabel()
    label.setTextFormat(Qt.PlainText)
    label.set_elide_mode(Qt.ElideMiddle)
    label.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
    return label


class OperationCard(QtWidgets.QLabel):
    picked = QtCore.Signal(str)

    def __init__(self, number, step, active):
        super().__init__()
        self.uid = step["id"]
        self.number = number
        self.step = step
        self.active = active
        self.pickable = not active and not step["decision"]
        self.setTextFormat(Qt.PlainText)
        self.setWordWrap(True)
        self.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Minimum)
        if self.pickable:
            self.setCursor(Qt.PointingHandCursor)
            self.setFocusPolicy(Qt.StrongFocus)
            self.setToolTip("从最早未审项选到这里，再次点击末项取消选择")
        self.highlight(False)

    def mouseReleaseEvent(self, event):
        if self.pickable and event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.picked.emit(self.uid)
        else:
            super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if self.pickable and event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            if not event.isAutoRepeat():
                self.picked.emit(self.uid)
        else:
            super().keyPressEvent(event)

    def highlight(self, selected):
        color, status = {None: ("#aaaaaa", "待审核"), "accept": ("#53c481", "已接受"),
                         "reject": ("#ed7272", "已拒绝")}[self.step["decision"]]
        if self.active:
            status = "处理中"
        elif selected:
            status = "已选中"
        title = _ACTIONS.get(self.step["action"], self.step["action"])
        label = self.step["label"]
        self.setText(f"{self.number:02d}  {title}    {status}" + ("\n"+label if label else ""))
        border = "#ffce45" if selected else color
        self.setStyleSheet(f"QLabel {{background: #323232; color: {color}; padding: {6 if selected else 7}px;"
                           f"border: {2 if selected else 1}px solid {border}; border-radius: 4px;}}")


class DshPanel(QtWidgets.QWidget):
    selection_changed = QtCore.Signal(object)
    restore_deleted = QtCore.Signal(str)
    decision = QtCore.Signal(str)
    page_requested = QtCore.Signal(int)
    cancel = QtCore.Signal()

    def __init__(self):
        super().__init__()
        self.batch_id = None
        self.page_id = None
        self.checkpoints = {}
        self.log = []
        self.resets = {}
        self.path = None
        self.setMinimumWidth(230)
        self.token = None
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(MDivider("DSH"))
        self.status = _label().strong()
        self.project = _label()
        self.actor = _label()
        self.batch = _label()
        for label in (self.status, self.project, self.actor, self.batch):
            layout.addWidget(label)
        self.progress = MProgressBar()
        layout.addWidget(self.progress)

        self.navigation = QtWidgets.QWidget()
        nav = QtWidgets.QHBoxLayout(self.navigation)
        nav.setContentsMargins(0, 0, 0, 0)
        self.number = QtWidgets.QSpinBox()
        self.number.setMinimum(1)
        self.number.setKeyboardTracking(False)
        self.number.valueChanged.connect(self.page_requested)
        self.total = MLabel()
        self.zoom = MCheckBox("原始大小")
        nav.addWidget(self.number)
        nav.addWidget(self.total)
        nav.addStretch()
        nav.addWidget(self.zoom)
        layout.addWidget(self.navigation)

        self.note = MTextEdit()
        self.note.setReadOnly(True)
        self.note.setFixedHeight(82)
        layout.addWidget(self.note)
        self.all_button = MPushButton("接受所有").small()
        self.all_button.setToolTip("接受本批次所有页面尚未拒绝的操作")
        self.all_button.clicked.connect(lambda: self.decision.emit("approve_all"))
        layout.addWidget(self.all_button)
        layout.addSpacing(6)
        layout.addWidget(MDivider("操作记录"))
        self.summary = _label()
        layout.addWidget(self.summary)
        self.details = MTextEdit()
        self.details.setReadOnly(True)
        self.details.setMinimumHeight(54)
        self.details.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Expanding)
        layout.addWidget(self.details, 1)
        self.cards = QtWidgets.QScrollArea()
        self.cards.setWidgetResizable(True)
        self.cards.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.cards.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        layout.addWidget(self.cards, 1)
        self.rest = MPushButton("接受本页其他").small()
        self.rest.clicked.connect(lambda: self.decision.emit("page_rest"))
        layout.addWidget(self.rest)
        self.undo_page = MPushButton("撤回本页").small()
        self.undo_batch = MPushButton("撤回整批").small()
        self.undo_batch.setToolTip("撤回本页最近批次在所有相关页上的修改，需要二次确认")
        self.undo_batch.clicked.connect(lambda: self.decision.emit("undo_batch"))
        self.save_page = MPushButton("保存本页").small()
        self.save_page.clicked.connect(lambda: self.decision.emit("save_page"))
        layout.addWidget(self.save_page)
        self.redo_page = MPushButton("重做本页").small()
        self.undo_page.clicked.connect(lambda: self.decision.emit("undo"))
        self.redo_page.clicked.connect(lambda: self.decision.emit("reset"))
        self.deleted = QtWidgets.QComboBox()
        self.deleted.activated.connect(self._restore_deleted)
        layout.addWidget(self.deleted)
        undo_row = QtWidgets.QHBoxLayout()
        undo_row.addWidget(self.undo_page)
        undo_row.addWidget(self.undo_batch)
        layout.addLayout(undo_row)
        layout.addWidget(self.redo_page)
        self.abort = MPushButton("停止当前请求").small()
        self.decline = MPushButton().small()
        self.accept_button = MPushButton().small().primary()
        self.abort.clicked.connect(self.cancel)
        self.decline.clicked.connect(lambda: self.decision.emit("interrupt" if self.active else "reject"))
        self.accept_button.clicked.connect(lambda: self.decision.emit("approve"))
        for button in (self.abort, self.accept_button, self.decline):
            layout.addWidget(button)
        self._mode()
        self.hide()

    def sizeHint(self):
        return QtCore.QSize(220, 460)

    def _mode(self, state=None):
        self.active = state == "active"
        reviewing = state == "review"
        self.navigation.setVisible(bool(state))
        self.progress.hide()
        self.abort.setVisible(self.active)
        self.abort.setEnabled(False)
        self.decline.setVisible(self.active or reviewing)
        self.decline.setText("中断会话并送审" if self.active else "拒绝")
        self.decline.setEnabled(self.active)
        self.accept_button.setText("接受")
        self.rest.setVisible(reviewing)
        self.all_button.setVisible(reviewing)
        self.accept_button.setVisible(reviewing)
        self.accept_button.setEnabled(False)
        self.deleted.hide()
        self.save_page.setVisible(state == "free")
        self.undo_page.setVisible(not state or state == "free")
        self.undo_batch.setVisible(not state or state == "free")
        self.redo_page.setVisible(not state or state == "free")
        self.cards.setVisible(reviewing or self.active)
        self.details.setVisible(not state or state == "free")
        self.note.hide()
        self.token = None
        self.selected_ids = ()
        self.pending_cards = []
        self.show()

    def operations(self, steps):
        box = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(box)
        layout.setContentsMargins(1, 2, 1, 2)
        self.pending_cards = []
        for i, step in enumerate(steps, 1):
            card = OperationCard(i, step, self.active)
            if card.pickable:
                card.picked.connect(self.pick)
                self.pending_cards.append(card)
            layout.addWidget(card)
        layout.addStretch()
        self.cards.setWidget(box)
        if self.pending_cards:
            current = self.pending_cards[0]
            layout.activate()
            QtCore.QTimer.singleShot(0, current, lambda: self.cards.ensureWidgetVisible(current, 0, 6))

    def pick(self, uid):
        if not self.token or self.active:
            return
        ids = [card.uid for card in self.pending_cards]
        if uid not in ids:
            return
        self.selected_ids = (() if self.selected_ids and self.selected_ids[-1] == uid
                             else tuple(ids[:ids.index(uid)+1]))
        for i, card in enumerate(self.pending_cards):
            card.highlight(i < len(self.selected_ids))
        self.accept_button.setEnabled(bool(self.selected_ids))
        self.decline.setEnabled(bool(self.selected_ids))
        self._show_selection()
        self.selection_changed.emit(self.selected_ids)

    def _show_selection(self):
        if self.selected_ids:
            first = self.pending_cards[0].number
            last = self.pending_cards[len(self.selected_ids)-1].number
            self.summary.setText(f"已选 {first:02d} – {last:02d} · 共 {len(self.selected_ids)} 项")
        elif self.pending_cards:
            self.summary.setText("完整预览 · 点击待审项选择范围")

    def _identity(self, path, actor=None, batch=None):
        self.project.setText(Path(path).name if path else "")
        self.project.setToolTip(str(path or ""))
        for label, title, value in ((self.actor, "会话", actor), (self.batch, "批次", batch)):
            label.setVisible(bool(value))
            label.setText(f"{title}  {value or ''}")

    def _report(self, counts, exports=()):
        lines = []
        if exports:
            lines.extend(["导出路径", *exports, ""])
        for row in counts:
            key = row["action"].split("/")[-1]
            status = row["status"]
            error = f"  (HTTP {status})" if status and status >= 400 else ""
            lines.append(f'{_ACTIONS.get(key, key)}  × {row["count"]}{error}')
        report = "\n".join(lines)
        if self.details.toPlainText() != report:
            bar = self.details.verticalScrollBar()
            position = bar.value()
            self.details.setPlainText(report)
            bar.setValue(position)

    def _restore_deleted(self, i):
        pid = self.deleted.itemData(i)
        self.deleted.setCurrentIndex(0)
        if pid:
            self.restore_deleted.emit(pid)

    def page_changed(self, pid):
        self.page_id = pid
        if self.batch_id:
            return
        self.undo_page.setEnabled(pid in self.checkpoints)
        self.undo_batch.setEnabled(pid in self.checkpoints)
        self.undo_page.setToolTip("恢复到该页上一批修改前，之后的手动编辑也会被替换。")
        self.redo_page.setEnabled(bool(pid))
        record = next((r for r in reversed(self.log) if pid in r["decisions"]), None)
        if record and self.resets.get(pid, "") > record["updated"]:
            record = None
        self.cards.setVisible(bool(record))
        self.details.setVisible(not record)
        if record:
            self._identity(self.path, record["actor"], record["id"])
            decisions = record["decisions"][pid]
            count = sum(step["decision"] == "accept" for step in decisions)
            self.summary.setText(f"本页最近批次 · 接受 {count} · 拒绝 {len(decisions)-count}")
            self.note.setPlainText(record["summary"])
            self.note.show()
            self.operations(decisions)
        elif pid:
            self._identity(self.path)
            self.note.hide()
            self.summary.setText("本页已恢复原稿" if pid in self.resets else "本页暂无操作")
            self.details.clear()
            self.details.setPlaceholderText("本页的操作记录将在这里显示。")

    def project_changed(self, path):
        self.batch_id = None
        if not archive.native(path):
            self.hide()
            return
        self.path = path
        self._mode()
        self._identity(path)
        self.status.setText("等待 DSH 请求")
        self.summary.setText("暂无批次")
        self.details.setPlainText("")
        self.details.setPlaceholderText("本项目的批次记录将在这里显示。")
        try:
            data = archive.ledger(path)
            self.log = data["batches"]
            self.resets = {r["page_id"]: r["at"] for r in data["reviews"] if r["decision"] == "reset"}
            from app.projects.pages import unpack
            history = archive.entry(path, archive.UNDO)
            self.checkpoints = unpack(history)["pages"] if history else {}
            self.deleted.clear()
            self.deleted.addItem("回退已删除的页…")
            for pid, item in self.checkpoints.items():
                row = item["row"]
                if row and item.get("removed"):
                    name = row["images"][str(row["image_file_ref"])]["name"]
                    self.deleted.addItem(f"{name} · {pid[:6]}", pid)
            self.deleted.setVisible(self.deleted.count() > 1)
            self.page_changed(self.page_id)
            if not self.log or self.page_id:
                return
            last = data["batches"][-1]
            self._identity(path, last["actor"], last["id"])
            counts = archive.operation_counts(data["operations"], last["id"])
            state = _STATES.get(last["state"], last["state"])
            total = sum(row["count"] for row in counts)
            self.summary.setText(f"最近批次 · {state} · {total} 次请求")
            self._report(counts)
            self.note.setPlainText(last["summary"])
            self.note.setVisible(bool(last["summary"]))
        except (ValueError, KeyError, TypeError, OSError):
            self.summary.setText("无法读取批次记录")

    def prepare(self):
        self.batch_id = None
        self._mode("active")
        self._identity(None)
        self.status.setText("正在准备草稿…")
        self.summary.setText("")
        self.details.clear()
        self.details.setPlaceholderText("")
        self.navigation.setEnabled(False)
        self.zoom.setChecked(False)
        self.decline.setEnabled(False)

    def display(self, info):
        state = info["state"]
        self.batch_id = info["batch_id"]
        self._mode(state)
        self.status.setText(_STATES[state])
        self._identity(info["path"], info["actor"], info["batch_id"])
        self.note.setPlainText(info["summary"])
        self.note.setVisible(bool(info["summary"]))
        steps = info.get("steps", [])
        self.operations(steps)
        current = next((step for step in steps if not step["decision"]), None)
        if current:
            self.token = (self.batch_id, info["focus"], current["id"])
        self.remaining = info.get("remaining", 0)
        self.outputs = info["exports"]
        self.show_counts(self.batch_id, info.get("counts", []))

    def show_counts(self, batch, counts):
        if batch != self.batch_id:
            return
        total = sum(row["count"] for row in counts)
        self.summary.setText(f"本批次 · {total} 次请求" if total else "按序审核本页操作")
        self.summary.setToolTip(self.summary.text())
        self._report(counts, self.outputs)
        if not self.active:
            self.status.setText(f"待审核 · 剩余 {self.remaining} 页")
            self._show_selection()

    def show_progress(self, step):
        self.abort.setEnabled(True)
        self.status.setText(_ACTIONS.get(step["step"], step["step"]) + "中 · 已锁定")
        self.progress.setRange(0, step["total"])
        self.progress.setValue(step["index"])
        self.progress.setFormat("%v / %m")
        self.progress.show()

    def set_page(self, number, count):
        self.navigation.setEnabled(True)
        with QtCore.QSignalBlocker(self.number):
            self.number.setMaximum(count)
            self.number.setValue(number)
        self.total.setText(f"/ {count} 页")
