"""A read-only scene, independent of the live editor and its undo stacks."""
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPen
from PySide6.QtWidgets import QGraphicsScene

from app.ui.canvas.save_renderer import ImageSaveRenderer

ACCEPTED = "#53c481"
SELECTED = "#ffce45"
GUIDE = "#21b8da"


class ReviewCanvas(QGraphicsScene):
    def __init__(self, parent, main):
        super().__init__(parent)
        self.main = main
        self.preview = None
        self.hits = []
        self.focus = None

    def release(self):
        self.clear()
        self.hits = []
        self.focus = self.preview = None

    def outline(self, rect, color, width=1, dashed=False):
        pen = QPen(QColor(color))
        pen.setWidthF(width)
        pen.setCosmetic(True)
        if dashed:
            pen.setStyle(Qt.DashLine)
        item = self.addRect(rect, pen, QBrush(Qt.NoBrush))
        item.setZValue(3)
        return item

    def display(self):
        if not self.preview:
            return
        m = self.main
        frame, selected = self.preview.select(m.dsh_panel.selected_ids)
        editing = m.view_toggle.isChecked()
        visible = m.visible_layers if editing else ("original", "patches", "text")
        hits = {key: [] for key in visible}
        self.clear()
        self.hits.clear()
        self.focus = None
        self.blocks = frame.state["blk_list"]
        self.show_words()
        images = self.preview.images
        renderer = ImageSaveRenderer(images[frame.original if editing else frame.base])
        self.setSceneRect(renderer.scene.sceneRect())
        renderer.pixmap_item.setTransformationMode(Qt.SmoothTransformation)
        if "patches" in visible:
            renderer.apply_patches([dict(bbox=p["bbox"], image=images[p["png_hash"]]) for p in frame.patches])
        self.addItem(renderer.pixmap_item)
        if "original" not in visible:
            # Patches normally inherit the base pixmap's visibility.
            for patch in renderer.pixmap_item.childItems():
                patch.setParentItem(None)
            renderer.pixmap_item.hide()
        if "text" in visible:
            renderer.add_state_to_image(frame.state["viewer_state"])
            for item in renderer.scene.items(Qt.AscendingOrder):
                if item.parentItem() is not None:
                    continue
                self.addItem(item)
                # Keep every glyph and its outline above the review guides.
                item.setZValue(10)
                item.setTextInteractionFlags(Qt.NoTextInteraction)
                item.setAcceptedMouseButtons(Qt.NoButton)
                if editing:
                    rect = item.sceneBoundingRect()
                    self.outline(rect, GUIDE, dashed=True)
                    hits["text"].append((rect, f"译文 · {item.toPlainText()} · {item.rotation():.1f}°", None))
        if "boxes" in visible:
            for i, block in enumerate(self.blocks):
                x, y, w, h = map(float, block.xywh)
                item = self.outline(QRectF(0, 0, w, h), GUIDE, 1.5)
                item.setPos(x, y)
                if block.tr_origin_point:
                    item.setTransformOriginPoint(*block.tr_origin_point)
                item.setRotation(block.angle)
                hits["boxes"].append((item.sceneBoundingRect(), f"文本框 {i+1} · {block.angle:.1f}°", i))
        if "mask" in visible:
            strokes = frame.state["brush_strokes"] or frame.state.get("last_clean_strokes", [])
            for i, stroke in enumerate(reversed(strokes), 1):
                pen = QPen(QColor(stroke["pen"]), stroke["width"], Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
                brush = QBrush(QColor(stroke["brush"])) if stroke["brush"] == "#80ff0000" else QBrush(Qt.NoBrush)
                item = self.addPath(stroke["path"], pen, brush)
                hits["mask"].append((item.sceneBoundingRect(), f'掩膜 {i} · 笔宽 {stroke["width"]} px', None))
        if editing and "patches" in visible:
            for i, patch in enumerate(frame.patches, 1):
                rect = QRectF(*patch["bbox"])
                self.outline(rect, GUIDE)
                hits["patches"].append((rect, f"修复补丁 {i}", None))

        for regions, color, margin in ((self.preview.accepted, ACCEPTED, 6), (selected, SELECTED, 2)):
            # Separate coincident borders without filling the underlying pixels.
            boundary = self.sceneRect().adjusted(margin, margin, -margin, -margin)
            for area in regions:
                rect = (QRectF(*area).adjusted(-margin, -margin, margin, margin).intersected(boundary)
                        if area is not None else boundary)
                if not rect.isEmpty():
                    self.outline(rect, color, 2.5)
        # Inspect the most recently enabled overlay first when regions overlap.
        self.hits = [hit for key in visible for hit in hits[key]]
        label = "、".join(m.layer_buttons[key].text() for key in visible) or "未显示图层"
        detail = f"{len(self.hits)} 项 · 点击查看属性" if self.hits else "无可查看对象"
        self.hint = f"只读 · {label} · {detail}    绿色为已接受，黄色为本次选择"
        self.set_hint(self.hint)

    def set_hint(self, text):
        self.main.layer_hint.setText(text)
        self.main.layer_hint.setToolTip(text)

    def show_words(self, index=None):
        for field, key in zip(self.main.review_fields, ("text", "translation")):
            field.setPlainText("\n\n".join(f'{i+1}. {getattr(b, key) or ""}'
                                          for i, b in enumerate(self.blocks) if index in (None, i)))

    def inspect(self, pos):
        if not self.preview or not self.main.view_toggle.isChecked():
            return
        if self.focus:
            self.removeItem(self.focus)
            self.focus = None
        for rect, title, index in reversed(self.hits):
            if rect.contains(pos):
                self.focus = self.outline(rect.adjusted(-1, -1, 1, 1), GUIDE, 2, True)
                self.set_hint(f"只读 · {title} · 位置 ({rect.x():.0f}, {rect.y():.0f}) · "
                              f"{rect.width():.0f} × {rect.height():.0f} px")
                self.show_words(index)
                return
        self.show_words()
        self.set_hint(self.hint)
