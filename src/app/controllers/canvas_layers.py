"""Page-local editing on the native canvas. View changes never run the pipeline."""
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from app.ui.canvas.rectangle import MoveableRectItem
from app.ui.canvas.text_item import TextBlockItem
from app.ui.commands.inpaint import PatchInsertCommand, RemovePatchesCommand, SetPatchesCommand
from app.projects.patches import paint, sample_color
from app.ui.dayu_widgets.message import MMessage
from app.ui.dayu_widgets.push_button import MPushButton


class LoadMaskCommand(QtGui.QUndoCommand):
    def __init__(self, viewer, strokes):
        super().__init__("载入上次掩膜")
        self.viewer = viewer
        self.strokes = strokes

    def redo(self):
        self.viewer.load_brush_strokes(self.strokes)

    def undo(self):
        self.viewer.clear_brush_strokes(page_switch=True)


class CanvasLayers(QtCore.QObject):
    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.viewer = main.image_viewer
        self.viewer.layers = self
        self.stroke = []
        self.set_color(QtGui.QColor("#ffffff"))
        main.paint_color.clicked.connect(self.choose_color)
        self.viewer.viewport().installEventFilter(self)
        self.selected_patch = None
        self.mask_preview = []
        self.buttons = main.layer_buttons
        self.hint = main.layer_hint
        for key, button in self.buttons.items():
            button.clicked.connect(lambda checked, k=key: self.set_visible(k, checked))
        self.load_mask = MPushButton("载入上次掩膜").small()
        self.load_mask.clicked.connect(self.restore_mask)
        self.repair = MPushButton("按掩膜重做本页").small()
        self.repair.setToolTip("从底图重新去字，替换本页全部补丁。保留文本框和译文，可撤销。")
        self.repair.clicked.connect(self.repair_page)
        self.remove = MPushButton("移除选中补丁").small()
        self.remove.clicked.connect(lambda: self.remove_patches(False))
        self.remove_all = MPushButton("移除本页补丁").small()
        self.remove_all.clicked.connect(lambda: self.remove_patches(True))
        for button in (self.load_mask, self.repair, self.remove, self.remove_all):
            main.layer_actions.addWidget(button)

        main.view_toggle.toggled.connect(self.toggle)
        main.undo_group.indexChanged.connect(self.refresh)

    @property
    def file(self):
        m = self.main
        return m.image_files[m.curr_img_idx] if 0 <= m.curr_img_idx < len(m.image_files) else None

    @property
    def active(self):
        return (self.main.view_toggle.isChecked()
                and not getattr(self.main, "dsh_locked", False))

    @property
    def layer(self):
        return self.main.active_layer

    @property
    def patches(self):
        return self.main.image_patches.get(self.file, [])

    def reset(self):
        self.stroke = []
        self.mask_preview = []
        self.selected_patch = None
        self.main.set_visible_layers(("original", "boxes"))
        self.main.view_toggle.setChecked(False)
        self.main.view_toggle.setEnabled(False)

    def page_loaded(self):
        m = self.main
        self.stroke = []
        self.selected_patch = None
        self.mask_preview = []
        m.view_toggle.setEnabled(bool(self.file))
        m.view_toggle.setToolTip("在编辑视图与渲染视图间切换")
        if not self.file:
            m.view_toggle.setChecked(False)
            return
        self.prepare_layers()
        self.refresh()

    def prepare_layers(self):
        if not self.active:
            return
        if "boxes" in self.main.visible_layers:
            self.show_boxes()
        if "mask" in self.main.visible_layers:
            self.preview_last_mask()

    def toggle(self, editing):
        if getattr(self.main, "dsh_locked", False):
            return
        size = self.viewer.mapFromScene(self.viewer.photo.boundingRect()).boundingRect().size()
        viewport = self.viewer.viewport().size()
        fitted = self.viewer.hasPhoto() and (
            abs(size.width() - viewport.width()) <= 2 or abs(size.height() - viewport.height()) <= 2)
        if self.file:
            self.apply_selection()
            if fitted:
                self.main.main_content_widget.layout().activate()
                self.viewer.fitInView()

    def set_color(self, color):
        if color.isValid():
            self.color = color
            button = self.main.paint_color
            button.setText(color.name().upper())
            ink = "#111" if color.lightness() > 140 else "#fff"
            button.setStyleSheet(f"background:{color.name()};color:{ink};padding:4px;border-radius:3px")

    def choose_color(self):
        self.set_color(QtWidgets.QColorDialog.getColor(self.color, self.main, "修复补丁颜色",
                       QtWidgets.QColorDialog.DontUseNativeDialog))

    def follow_tool(self, tool):
        self.stroke = []
        if (tool or "").startswith("patch_"):
            self.open_layer("patches", preserve_tool=True)
            self.viewer.viewport().setCursor(Qt.CrossCursor)
            return
        if tool in ("box", "brush", "eraser"):
            layer = "boxes" if tool == "box" else "mask"
            if not self.active or self.layer != layer:
                self.open_layer(layer, preserve_tool=True)

    def open_layer(self, layer, preserve_tool=False):
        m = self.main
        if not m.view_toggle.isEnabled() or not self.file or getattr(m, "dsh_locked", False):
            return
        if not self.active:
            with QtCore.QSignalBlocker(m.view_toggle):
                m.view_toggle.setChecked(True)
            m.sync_view_toggle()
        m.set_layer_visible(layer, True)
        self.apply_selection(preserve_tool)

    def set_visible(self, key, checked):
        if not self.active or not self.file:
            return
        self.main.set_layer_visible(key, checked)
        self.apply_selection()

    def apply_selection(self, preserve_tool=False):
        m = self.main
        m.text_ctrl._commit_pending_text_command()
        self.viewer.deselect_all()
        m.text_ctrl.clear_text_edits()
        self.selected_patch = None
        self.mask_preview = []
        self.prepare_layers()
        if not preserve_tool:
            tool = {"boxes": "box", "mask": "brush", "original": "pan"}.get(self.layer)
            m.set_tool(tool if self.active else None)
        self.refresh()

    def preview_last_mask(self):
        if not self.viewer.has_drawn_elements():
            self.mask_preview = self.main.image_states[self.file].get("last_clean_strokes", [])

    def show_boxes(self):
        # Rendered pages retain their logical TextBlocks independently of scene rectangles.
        if any(isinstance(item, MoveableRectItem) for item in self.viewer._scene.items()):
            return
        for block in self.main.blk_list:
            x, y, r, b = map(float, block.xyxy)
            origin = QtCore.QPointF(*block.tr_origin_point) if block.tr_origin_point else None
            self.viewer.add_rectangle(QtCore.QRectF(0, 0, r-x, b-y), QtCore.QPointF(x, y),
                                      block.angle, origin)

    def refresh(self, *_):
        if not self.file or getattr(self.main, "dsh_locked", False):
            return
        layer = self.layer
        visible = self.main.visible_layers if self.active else ("original", "patches", "text")
        self.viewer.photo.setVisible("original" in visible)
        strokes = 0
        boxes = 0
        texts = 0
        for item in self.viewer._scene.items():
            if isinstance(item, MoveableRectItem):
                item.setVisible("boxes" in visible)
                item.setZValue(2 if self.active and layer == "boxes" else 1)
                boxes += 1
            elif isinstance(item, QtWidgets.QGraphicsPathItem):
                item.setVisible("mask" in visible)
                item.setZValue(0.8)
                strokes += 1
            elif isinstance(item, TextBlockItem):
                item.setVisible("text" in visible)
                item.setZValue(2 if self.active and layer == "text" else 1)
                texts += 1
            elif isinstance(item, QtWidgets.QGraphicsPixmapItem) and item.data(0) is not None:
                item.setVisible("patches" in visible)
        self.viewer.viewport().update()
        if not self.active:
            return
        patches = self.patches
        if self.selected_patch is not None and self.selected_patch >= len(patches):
            self.selected_patch = None
        saved = self.main.image_states.get(self.file, {}).get("last_clean_strokes")
        self.load_mask.setVisible(layer == "mask" and not strokes and bool(saved))
        self.repair.setVisible(layer == "mask" and bool(strokes))
        self.remove.setVisible(layer == "patches")
        self.remove.setEnabled(self.selected_patch is not None)
        self.remove_all.setVisible(layer == "patches")
        self.remove_all.setEnabled(bool(patches))
        mask_hint = f"{strokes} 条笔迹 · 画笔添加，橡皮擦除。重做将替换本页全部补丁，可撤销"
        if strokes:
            self.mask_preview = []
        elif self.mask_preview:
            mask_hint = "上次去字掩膜 · 在画布上涂改会载入这些笔迹"
        else:
            mask_hint = "暂无掩膜 · 用画笔涂抹，或点击上方「分割」"
        hint = {
            "original": "原始底图 · 拖动画布查看细节",
            "boxes": f"{boxes} 个文本框 · 拖动调整范围，在右侧编辑原文与译文",
            "mask": mask_hint,
            "patches": f"{len(patches)} 个修复补丁 · 点击区域选择，移除可撤销",
            "text": f"{texts} 个译文对象 · 双击改字，拖动排版",
        }[layer]
        if layer == "patches":
            hint = {
                "patch_pick": "吸管 · 点击干净的底色取样",
                "patch_paint": "覆色画笔 · 拖动盖住残字，松开生成补丁",
                "patch_rect": "矩形填充 · 拖动对角点覆盖纯色区域",
                "patch_erase": "擦除覆色 · 只擦手绘部分，保留自动修复",
            }.get(self.viewer.current_tool, hint)
        if not visible:
            hint = "未显示图层 · 点击左侧按钮显示内容"
        elif len(visible) > 1:
            hint = f"当前编辑：{self.buttons[layer].text()} · {hint}"
        self.hint.setText(hint)
        self.hint.setToolTip(hint)

    def restore_mask(self):
        if not self.active or self.layer != "mask" or self.viewer.has_drawn_elements():
            return
        strokes = self.main.image_states[self.file]["last_clean_strokes"]
        self.main.push_command(LoadMaskCommand(self.viewer, strokes))

    def repair_page(self):
        m = self.main
        if (not self.active or self.layer != "mask" or getattr(m, "dsh_locked", False)
                or m.task_runner_ctrl.is_processing_queue):
            return
        strokes = self.viewer.save_brush_strokes()
        if not strokes:
            return
        key = self.file
        stack = m.undo_group.activeStack()
        revision = m._dirty_revision
        image = self.viewer.get_image_array(include_patches=False)
        blocks = [b.deep_copy() for b in m.blk_list]
        self.repair.setEnabled(False)
        m.loading.show()

        def apply(patches):
            if not patches:
                MMessage.warning("掩膜为空，已保留原修复结果", parent=m)
                return
            if (self.file != key or m._dirty_revision != revision
                    or getattr(m, "dsh_locked", False)
                    or m.undo_group.activeStack() is not stack):
                MMessage.warning("页面或内容已改变，本次修复未写入", parent=m)
                return
            # Materialize replacements before changing any existing layer.
            insert = PatchInsertCommand(m, patches, key, strokes=strokes)
            stack.beginMacro("按掩膜重做本页")
            try:
                if self.patches:
                    stack.push(RemovePatchesCommand(m, key, None))
                stack.push(insert)
                self.viewer.clear_brush_strokes()
            finally:
                stack.endMacro()
            if self.active and self.layer == "mask":
                self.open_layer("patches")

        def finish():
            self.repair.setEnabled(True)
            m.loading.hide()

        m.run_threaded(m.pipeline.inpainting.inpaint_page_from_saved_strokes, apply,
                       m.default_error_handler, finish, image, strokes, blocks)

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind not in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseMove,
                        QtCore.QEvent.MouseButtonRelease, QtCore.QEvent.MouseButtonDblClick):
            return False
        tool = self.viewer.current_tool or ""
        if not tool.startswith("patch_") or not self.active or not self.file:
            return False
        mode = tool[6:]
        if kind == QtCore.QEvent.MouseMove:
            if not self.stroke:
                return False
        elif event.button() != Qt.LeftButton:
            return False
        pos = self.viewer.mapToScene(event.position().toPoint())
        size = self.viewer.photo.pixmap().size()
        if kind == QtCore.QEvent.MouseButtonPress:
            self.stroke = []
            if not self.viewer.photo.contains(pos):
                return True
        point = (max(0, min(size.width()-1, int(pos.x()))), max(0, min(size.height()-1, int(pos.y()))))
        if mode == "pick":
            if kind == QtCore.QEvent.MouseButtonPress:
                image = self.viewer.get_image_array(include_patches=False)
                self.set_color(QtGui.QColor(*sample_color(image, self.patches, *point)))
            return True
        if kind == QtCore.QEvent.MouseButtonPress:
            self.stroke = [point]
        elif self.stroke and self.stroke[-1] != point:
            self.stroke.append(point)
        if kind == QtCore.QEvent.MouseButtonRelease and self.stroke:
            points, self.stroke = self.stroke, []
            if mode == "rect":
                points = [points[0], points[-1]]
            try:
                updated = paint(self.patches, self.main.temp_dir, (size.width(), size.height()),
                                mode, points, self.main.paint_width.value(), self.color.getRgb()[:3])
                if updated != self.patches:
                    self.selected_patch = None
                    self.main.push_command(SetPatchesCommand(self.main, self.file, updated,
                                           "擦除覆色" if mode == "erase" else "覆色补丁"))
            except (OSError, ValueError) as exc:
                MMessage.warning(str(exc), parent=self.main)
        self.viewer.viewport().update()
        return True

    def mouse_press(self, event):
        if (self.active and self.layer == "mask" and self.mask_preview and event.button() == Qt.LeftButton
                and self.viewer.current_tool in ("brush", "eraser")):
            self.restore_mask()
        if not self.active or self.layer != "patches" or event.button() != Qt.LeftButton:
            return False
        if self.viewer.current_tool == "pan":
            return False
        pos = self.viewer.mapToScene(event.position().toPoint())
        hits = [i for i, p in enumerate(self.patches) if QtCore.QRectF(*p["bbox"]).contains(pos)]
        if self.selected_patch in hits:
            self.selected_patch = hits[hits.index(self.selected_patch) - 1]
        else:
            self.selected_patch = hits[-1] if hits else None
        self.refresh()
        return True

    def draw_overlays(self, painter):
        if self.active and self.stroke:
            painter.save()
            if self.viewer.current_tool == "patch_rect":
                rect = QtCore.QRect(QtCore.QPoint(*self.stroke[0]), QtCore.QPoint(*self.stroke[-1]))
                painter.fillRect(rect.normalized(), self.color)
            else:
                color = QtGui.QColor(80, 180, 255, 140) if self.viewer.current_tool == "patch_erase" else self.color
                painter.setPen(QtGui.QPen(color, self.main.paint_width.value(), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                painter.drawPolyline(QtGui.QPolygonF([QtCore.QPointF(*pt) for pt in self.stroke]))
            painter.restore()
        if self.active and "mask" in self.main.visible_layers and self.mask_preview:
            painter.save()
            for stroke in self.mask_preview:
                pen = QtGui.QPen(QtGui.QColor(stroke["pen"]), stroke["width"], Qt.SolidLine,
                                 Qt.RoundCap, Qt.RoundJoin)
                painter.setPen(pen)
                painter.setBrush(QtGui.QColor(stroke["brush"]) if stroke["brush"] == "#80ff0000" else Qt.NoBrush)
                painter.drawPath(stroke["path"])
            painter.restore()
        if not self.active or "patches" not in self.main.visible_layers:
            return
        painter.save()
        for i, patch in enumerate(self.patches):
            rect = QtCore.QRectF(*patch["bbox"])
            selected = i == self.selected_patch
            pen = QtGui.QPen(QtGui.QColor("#ffb720" if selected else "#00b9d4"), 3 if selected else 1)
            pen.setCosmetic(True)
            painter.setPen(pen)
            if selected:
                painter.fillRect(rect, QtGui.QColor(255, 183, 32, 65))
            painter.drawRect(rect)
        painter.restore()

    def remove_patches(self, all_patches):
        if not self.active or self.layer != "patches" or not self.patches:
            return
        if not all_patches and self.selected_patch is None:
            return
        index = None if all_patches else self.selected_patch
        self.selected_patch = None
        self.main.push_command(RemovePatchesCommand(self.main, self.file, index))
