"""Temporarily display a draft on the editor's actual canvas without editing its scene."""
from contextlib import ExitStack
import hashlib
from pathlib import Path
from zipfile import BadZipFile

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, QSignalBlocker
from PySide6.QtGui import QImage, QShortcut
from PySide6.QtWidgets import QApplication, QGraphicsView

from .review_canvas import ReviewCanvas

from app.projects import archive
from app.ui.list_view import PageListItemDelegate
from app.ui.list_view_image_loader import ImageLoadWorker, ListViewImageLoader


class DraftThumbnails(ImageLoadWorker):
    """Read only visible originals. The request's scratch files are already gone."""
    def __init__(self, draft):
        super().__init__()
        self.draft = draft

    def _load_and_resize_image(self, digest, size):
        try:
            payload = archive.entry(self.draft, "blobs/" + digest)
        except (OSError, BadZipFile, ValueError):
            return None  # The draft may have just been published or discarded.
        if payload and hashlib.sha256(payload).hexdigest() == digest:
            return QImage.fromData(payload).scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation)


class WorkspaceReview(QObject):
    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.panel = main.dsh_panel
        self.viewer = main.image_viewer
        self.scene = ReviewCanvas(self, main)
        self.drag = None
        self.custom_zoom = False
        main.view_toggle.toggled.connect(self._toggle)
        for key, button in main.layer_buttons.items():
            button.clicked.connect(lambda checked, layer=key: self._layer(layer, checked))
        self.panel.selection_changed.connect(self.scene.display)
        self.refit = QTimer(self)
        self.refit.setSingleShot(True)
        self.refit.timeout.connect(self.fit)
        self.panel.zoom.toggled.connect(self._reset_zoom)
        main.review_pages.setItemDelegate(PageListItemDelegate(main.review_pages))
        main.review_pages.setSpacing(main.page_list.spacing())
        main.review_pages.setUniformItemSizes(True)
        main.review_pages.setMouseTracking(True)
        main.review_pages.setFocusPolicy(Qt.NoFocus)
        main.review_pages.itemClicked.connect(self._select_page)
        self.loader = None
        QApplication.instance().aboutToQuit.connect(self._stop_thumbnails)
        self.entries = []
        self.page = None
        self.restore = None

    def _stop_thumbnails(self):
        if self.loader:
            self.loader.shutdown()
            self.loader.deleteLater()
            self.loader = None

    def _select_page(self, item):
        number = self.main.review_pages.row(item) + 1
        if number != self.page:
            self.panel.page_requested.emit(number)

    def restore_selection(self):
        if self.page is not None:
            self.main.review_pages.setCurrentRow(self.page - 1)
            self.panel.set_page(self.page, len(self.entries))

    def _toggle(self, editing):
        if self.restore:
            self.scene.display()

    def _layer(self, key, checked):
        if self.restore:
            self.main.set_layer_visible(key, checked)
            self.scene.display()

    def _restore_toolbar(self, checked, tip, hint, hint_tip, visible):
        m = self.main
        with QSignalBlocker(m.view_toggle):
            m.view_toggle.setChecked(checked)
        m.sync_view_toggle()
        m.view_toggle.setToolTip(tip)
        m.layer_hint.setText(hint)
        m.layer_hint.setToolTip(hint_tip)
        m.set_visible_layers(visible)

    def _toolbar(self, stack):
        m = self.main
        toggle = m.view_toggle
        layers = getattr(m, "layers", None)
        stack.callback(self._restore_toolbar, toggle.isChecked(), toggle.toolTip(),
                       m.layer_hint.text(), m.layer_hint.toolTip(), m.visible_layers)
        stack.callback(toggle.setEnabled, toggle.isEnabled())
        if layers:
            for widget in (layers.load_mask, layers.repair, layers.remove, layers.remove_all):
                stack.callback(widget.setVisible, not widget.isHidden())
                widget.hide()
        toggle.setEnabled(True)
        toggle.setToolTip("只读审阅 · 切换视图不会修改页面")
        self._toggle(toggle.isChecked())

    def enter(self):
        m, view = self.main, self.viewer
        with ExitStack() as stack:
            m.dsh_locked = True
            stack.callback(setattr, m, "dsh_locked", False)
            stack.callback(setattr, m, "_workspace_initialized", m._workspace_initialized)
            stack.callback(m.setWindowTitle, m.windowTitle())
            page = m._center_stack.currentWidget()
            if page is m.startup_home:
                stack.callback(m.show_home_screen)
            elif page is m.settings_page:
                stack.callback(m.show_settings_page)
            stack.callback(m.central_stack.setCurrentWidget, m.central_stack.currentWidget())
            stack.callback(m._set_document_tools_visible, not m.save_project_button.isHidden())

            # Leave the title bar's window controls and the review pane usable.
            tools = [m.edit_tools, m.text_inputs, m.page_list, m.search_panel,
                     m.title_bar.project_chip, m.title_bar.autosave_switch, m.undo_tool_group]
            tools.extend(m.locked_navigation_tools())
            tools.extend(m.workspace_header.itemAt(i).widget() for i in range(m.workspace_header.count()))
            for tool in [*tools, *m.findChildren(QShortcut)]:
                if tool is not None and tool is not m.view_toggle and tool.isEnabled():
                    stack.callback(tool.setEnabled, True)
                    tool.setEnabled(False)
            for widget in (m.page_list, m.search_panel, m.text_inputs):
                stack.callback(widget.setVisible, not widget.isHidden())
                widget.hide()

            # Preserve the live page, undo stack, zoom and scroll position on rejection.
            for scrollbar in (view.horizontalScrollBar(), view.verticalScrollBar()):
                stack.callback(scrollbar.setValue, scrollbar.value())
            stack.callback(view.setTransform, view.transform())
            stack.callback(view.setSceneRect, view.sceneRect())
            stack.callback(view.setScene, view.scene())
            stack.callback(view.setInteractive, view.isInteractive())
            stack.callback(view.viewport().setCursor, view.viewport().cursor())
            stack.callback(view.setDragMode, view.dragMode())
            view.setScene(self.scene)
            view.setInteractive(False)
            view.setDragMode(QGraphicsView.ScrollHandDrag)
            view.viewport().installEventFilter(self)
            stack.callback(view.viewport().removeEventFilter, self)
            for widget in (m.review_pages, m.review_text):
                widget.show()
                stack.callback(widget.hide)
            self.panel.prepare()
            m.central_stack.setCurrentWidget(view)
            m.show_main_page()
            self.restore = stack.pop_all()
            self._toolbar(self.restore)

    def leave(self, keep_pages=False):
        self.restore.close()
        self.restore = None
        self.refit.stop()
        self.scene.release()
        self.custom_zoom = False
        self.drag = None
        if not keep_pages:
            self.entries = []
            self.page = None
            self._stop_thumbnails()
            self.main.review_pages.clear()
        for field in self.main.review_fields:
            field.clear()
        self.panel.project_changed(self.main.project_file)

    def eventFilter(self, obj, event):
        # Bypass the viewer's drawing/selection tools, including active brush gestures.
        kind = event.type()
        if kind == QEvent.Resize:
            self.refit.start(0)
        elif kind == QEvent.MouseButtonPress:
            if event.button() in (Qt.LeftButton, Qt.MiddleButton):
                self.drag = (event.position(), self.viewer.horizontalScrollBar().value(),
                             self.viewer.verticalScrollBar().value())
                self.viewer.viewport().setCursor(Qt.ClosedHandCursor)
            return True
        elif kind == QEvent.MouseButtonRelease:
            if self.drag and event.button() == Qt.LeftButton:
                if (event.position()-self.drag[0]).manhattanLength() <= QApplication.startDragDistance():
                    self.scene.inspect(self.viewer.mapToScene(event.position().toPoint()))
            self.drag = None
            self.viewer.viewport().setCursor(Qt.OpenHandCursor)
            return True
        elif kind == QEvent.MouseMove:
            if self.drag:
                start, x, y = self.drag
                delta = event.position()-start
                self.viewer.horizontalScrollBar().setValue(x-round(delta.x()))
                self.viewer.verticalScrollBar().setValue(y-round(delta.y()))
            return True
        elif kind == QEvent.Wheel:
            delta = event.angleDelta().y() or event.pixelDelta().y()
            if delta:
                view = self.viewer
                self.custom_zoom = True
                with QSignalBlocker(self.panel.zoom):
                    self.panel.zoom.setChecked(False)
                cursor = event.position().toPoint()
                anchor = view.mapToScene(cursor)
                scale = view.transform().m11()
                factor = max(0.01, min(16, scale * 1.2**(delta/120))) / scale
                view.scale(factor, factor)
                view.centerOn(view.mapToScene(view.viewport().rect().center()) + anchor - view.mapToScene(cursor))
            return True
        elif kind in (QEvent.Gesture, QEvent.TouchBegin, QEvent.TouchUpdate, QEvent.TouchEnd,
                      QEvent.MouseButtonDblClick, QEvent.ContextMenu, QEvent.Drop, QEvent.DragEnter):
            return True
        return False

    def _reset_zoom(self):
        self.custom_zoom = False
        self.fit()

    def fit(self):
        if self.custom_zoom or not self.restore or not self.entries:
            return
        if self.panel.zoom.isChecked():
            self.viewer.resetTransform()
        else:
            QGraphicsView.fitInView(self.viewer, self.scene.sceneRect(), Qt.KeepAspectRatio)

    def display(self, info):
        self.main.setWindowTitle(f'{Path(info["path"]).name}[*]')
        self.panel.display(info)

    def show_page(self, info, entries, preview, draft):
        m = self.main
        pages = m.review_pages
        n = info["page"]
        if self.loader and self.loader.worker.draft != draft:
            self._stop_thumbnails()
            self.entries = []
        if self.loader is None:
            self.loader = ListViewImageLoader(pages, (35, 50), worker=DraftThumbnails(draft))
        if entries != self.entries:
            pages.clear()
            pages.addItems([name for name, _ in entries])
            self.loader.set_file_paths([digest for _, digest in entries])
            self.entries = entries
        changed = self.page != n or not self.scene.preview
        self.page = n
        self.restore_selection()
        self.scene.preview = preview
        self.scene.display()
        self.viewer.setSceneRect(self.scene.sceneRect())
        if changed:
            self._reset_zoom()
