from PySide6 import QtCore, QtWidgets
from PySide6.QtCore import QSettings
from PySide6.QtGui import QIntValidator

from app.ui.dayu_widgets import dayu_theme
from app.ui.dayu_widgets.browser import MDragFileButton
from app.ui.dayu_widgets.button_group import MPushButtonGroup, MToolButtonGroup
from app.ui.dayu_widgets.check_box import MCheckBox
from app.ui.dayu_widgets.combo_box import MComboBox, MFontComboBox
from app.ui.dayu_widgets.divider import MDivider
from app.ui.dayu_widgets.label import MLabel
from app.ui.dayu_widgets.line_edit import MLineEdit
from app.ui.dayu_widgets.loading import MLoading
from app.ui.dayu_widgets.push_button import MPushButton
from app.ui.dayu_widgets.slider import MSlider
from app.ui.dayu_widgets.text_edit import MTextEdit
from app.ui.dayu_widgets.tool_button import MToolButton
from app.ui.search_replace_panel import SearchReplacePanel
from app.ui.main_window.constants import supported_source_languages, supported_target_languages
from app.ui.main_window.dsh_panel import DshPanel


class WorkspaceHeader(QtWidgets.QWidget):
    """Center the view switch independently of the translated tool labels."""

    def __init__(self, tools, toggle):
        super().__init__()
        self.tools = tools
        self.toggle = toggle
        layout = QtWidgets.QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(0)
        layout.setColumnStretch(0, 1)
        layout.setColumnStretch(2, 1)
        self.compact = None
        self.arrange()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.arrange()

    def arrange(self):
        layout = self.layout()
        side = self.tools.sizeHint().width() + layout.horizontalSpacing()
        compact = self.width() < 2 * side + self.toggle.sizeHint().width()
        if compact == self.compact:
            return
        self.compact = compact
        # Below the minimum width for one row, keep both rows legible.
        layout.addWidget(self.tools, 0, 0, 1, 3 if compact else 1)
        layout.addWidget(self.toggle, int(compact), 0 if compact else 1,
                         1, 3 if compact else 1, QtCore.Qt.AlignCenter)


class WorkspaceMixin:
    def sync_view_toggle(self):
        editing = self.view_toggle.isChecked()
        self.view_toggle.setText("视图：编辑" if editing else "视图：渲染")
        self.layer_bar.setVisible(editing)

    def set_visible_layers(self, keys):
        # Keep activation order for hit testing when editable layers overlap.
        self.visible_layers = tuple(keys)
        for key, button in self.layer_buttons.items():
            button.setChecked(key in self.visible_layers)
            button.set_dayu_type(button.PrimaryType if button.isChecked() else button.DefaultType)

    def set_layer_visible(self, key, visible):
        keys = [k for k in self.visible_layers if k != key]
        if visible:
            keys.append(key)
        self.set_visible_layers(keys)

    @property
    def active_layer(self):
        return next((k for k in reversed(self.visible_layers) if k != "original"), "original")

    def _create_main_content(self):
        content_widget = QtWidgets.QWidget()

        self.undo_tool_group = MToolButtonGroup(orientation=QtCore.Qt.Horizontal, exclusive=True)
        undo_tools = [
            {"svg": "undo.svg", "checkable": False, "tooltip": self.tr("Undo")},
            {"svg": "redo.svg", "checkable": False, "tooltip": self.tr("Redo")},
        ]
        self.undo_tool_group.set_button_list(undo_tools)

        button_config_list = [
            {"text": self.tr("Detect"), "dayu_type": MPushButton.DefaultType},
            {"text": self.tr("Recognize"), "dayu_type": MPushButton.DefaultType},
            {"text": self.tr("Translate"), "dayu_type": MPushButton.DefaultType},
            {"text": self.tr("Segment"), "dayu_type": MPushButton.DefaultType},
            {"text": self.tr("Clean"), "dayu_type": MPushButton.DefaultType},
            {"text": self.tr("Render"), "dayu_type": MPushButton.DefaultType},
        ]

        self.hbutton_group = MPushButtonGroup()
        self.hbutton_group.set_dayu_size(dayu_theme.small)
        self.hbutton_group.set_button_list(button_config_list)
        self.hbutton_group.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        for button in self.hbutton_group.get_button_group().buttons():
            button.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)


        self.loading = MLoading().small()
        # Reserve its space so starting a job cannot move the view button.
        policy = self.loading.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.loading.setSizePolicy(policy)
        self.loading.setVisible(False)

        tools = QtWidgets.QWidget()
        left = QtWidgets.QHBoxLayout(tools)
        left.setContentsMargins(0, 0, 8, 0)
        left.addWidget(self.hbutton_group)
        left.addWidget(self.loading)
        left.addStretch()
        self.view_toggle = MPushButton("视图：渲染").small()
        self.view_toggle.setCheckable(True)
        self.view_toggle.setEnabled(False)
        header = WorkspaceHeader(tools, self.view_toggle)
        self.workspace_header = header.layout()

        self.search_panel = SearchReplacePanel(self)
        self.search_panel.setVisible(False)

        left_layout = QtWidgets.QVBoxLayout()
        left_layout.addWidget(MDivider())

        self.image_card_layout = QtWidgets.QVBoxLayout()
        self.image_card_layout.addStretch(1)

        self.page_list.setLayout(self.image_card_layout)
        left_layout.addWidget(self.page_list)
        left_layout.addWidget(self.search_panel)
        self.review_pages = QtWidgets.QListWidget()
        self.review_pages.hide()
        left_layout.addWidget(self.review_pages)
        left_widget = QtWidgets.QWidget()
        left_widget.setLayout(left_layout)

        self.central_stack = QtWidgets.QStackedWidget()

        self.drag_browser = MDragFileButton(text=self.tr("Click or drag files here"), multiple=True)
        self.drag_browser.set_dayu_svg("attachment_line.svg")
        self.drag_browser.set_dayu_filters(
            [
                ".png",
                ".jpg",
                ".jpeg",
                ".webp",
                ".bmp",
                ".avif",
                ".zip",
                ".cbz",
                ".cbr",
                ".cb7",
                ".cbt",
                ".pdf",
                ".epub",
                ".mi18n",
                ".psd",
            ]
        )
        self.drag_browser.setToolTip(
            self.tr("Import Images, PDFs, Epubs or Comic Book Archive Files(cbr, cbz, etc)")
        )
        self.central_stack.addWidget(self.drag_browser)
        self.central_stack.addWidget(self.image_viewer)

        central_widget = QtWidgets.QWidget()
        central_layout = QtWidgets.QVBoxLayout(central_widget)
        central_layout.addWidget(self.central_stack)
        central_layout.setContentsMargins(10, 10, 10, 10)

        right_layout = QtWidgets.QVBoxLayout()
        right_layout.addWidget(MDivider())

        input_layout = QtWidgets.QHBoxLayout()

        s_combo_text_layout = QtWidgets.QVBoxLayout()
        self.s_combo = MComboBox().medium()
        self.s_combo.addItems([self.tr(lang) for lang in supported_source_languages])
        self.s_combo.setToolTip(self.tr("Source Language"))
        s_combo_text_layout.addWidget(MDivider("原文 · 识别与校对"))
        s_combo_text_layout.addWidget(self.s_combo)
        self.s_text_edit = MTextEdit()
        self.s_text_edit.setFixedHeight(120)
        s_combo_text_layout.addWidget(self.s_text_edit)
        input_layout.addLayout(s_combo_text_layout)

        t_combo_text_layout = QtWidgets.QVBoxLayout()
        self.t_combo = MComboBox().medium()
        self.t_combo.addItems([self.tr(lang) for lang in supported_target_languages])
        self.t_combo.setToolTip(self.tr("Target Language"))
        t_combo_text_layout.addWidget(MDivider("译文 · 编辑与排版"))
        t_combo_text_layout.addWidget(self.t_combo)
        self.t_text_edit = MTextEdit()
        self.t_text_edit.setFixedHeight(120)
        t_combo_text_layout.addWidget(self.t_text_edit)
        input_layout.addLayout(t_combo_text_layout)

        text_render_layout = QtWidgets.QVBoxLayout()
        font_settings_layout = QtWidgets.QHBoxLayout()

        self.font_dropdown = MFontComboBox().small()
        self.font_dropdown.setToolTip(self.tr("Font"))
        self.font_size_dropdown = MComboBox().small()
        self.font_size_dropdown.setToolTip(self.tr("Font Size"))
        self.font_size_dropdown.addItems(
            ["4", "6", "8", "9", "10", "11", "12", "14", "16", "18", "20", "22", "24", "28", "32", "36", "48", "72"]
        )
        self.font_size_dropdown.setCurrentText("12")
        self.font_size_dropdown.setFixedWidth(60)
        self.font_size_dropdown.set_editable(True)

        self.line_spacing_dropdown = MComboBox().small()
        self.line_spacing_dropdown.setToolTip(self.tr("Line Spacing"))
        self.line_spacing_dropdown.addItems(["1.0", "1.1", "1.2", "1.3", "1.4", "1.5"])
        self.line_spacing_dropdown.setFixedWidth(60)
        self.line_spacing_dropdown.set_editable(True)

        font_settings_layout.addWidget(self.font_dropdown)
        font_settings_layout.addWidget(self.font_size_dropdown)
        font_settings_layout.addWidget(self.line_spacing_dropdown)
        font_settings_layout.addStretch()

        main_text_settings_layout = QtWidgets.QHBoxLayout()

        settings = QSettings("MangaI18n", "MangaI18n")
        settings.beginGroup("text_rendering")
        dflt_clr = settings.value("color", "#000000")
        dflt_outline_check = settings.value("outline", True, type=bool)
        settings.endGroup()

        self.block_font_color_button = QtWidgets.QPushButton()
        self.block_font_color_button.setToolTip(self.tr("Font Color"))
        self.block_font_color_button.setFixedSize(30, 30)
        self.block_font_color_button.setStyleSheet(f"background-color: {dflt_clr}; border: none; border-radius: 5px;")
        self.block_font_color_button.setProperty("selected_color", dflt_clr)

        self.alignment_tool_group = MToolButtonGroup(orientation=QtCore.Qt.Horizontal, exclusive=True)
        alignment_tools = [
            {"svg": "tabler--align-left.svg", "checkable": True, "tooltip": "Align Left"},
            {"svg": "tabler--align-center.svg", "checkable": True, "tooltip": "Align Center"},
            {"svg": "tabler--align-right.svg", "checkable": True, "tooltip": "Align Right"},
        ]
        self.alignment_tool_group.set_button_list(alignment_tools)
        self.alignment_tool_group.set_dayu_checked(1)

        self.bold_button = self.create_tool_button(svg="bold.svg", checkable=True)
        self.bold_button.setToolTip(self.tr("Bold"))
        self.italic_button = self.create_tool_button(svg="italic.svg", checkable=True)
        self.italic_button.setToolTip(self.tr("Italic"))
        self.underline_button = self.create_tool_button(svg="underline.svg", checkable=True)
        self.underline_button.setToolTip(self.tr("Underline"))

        main_text_settings_layout.addWidget(self.block_font_color_button)
        main_text_settings_layout.addWidget(self.alignment_tool_group)
        main_text_settings_layout.addWidget(self.bold_button)
        main_text_settings_layout.addWidget(self.italic_button)
        main_text_settings_layout.addWidget(self.underline_button)
        main_text_settings_layout.addStretch()

        outline_settings_layout = QtWidgets.QHBoxLayout()

        self.outline_checkbox = MCheckBox(self.tr("Outline"))
        self.outline_checkbox.setChecked(dflt_outline_check)

        self.outline_font_color_button = QtWidgets.QPushButton()
        self.outline_font_color_button.setToolTip(self.tr("Outline Color"))
        self.outline_font_color_button.setFixedSize(30, 30)
        self.outline_font_color_button.setStyleSheet("background-color: white; border: none; border-radius: 5px;")
        self.outline_font_color_button.setProperty("selected_color", "#ffffff")

        self.outline_width_dropdown = MComboBox().small()
        self.outline_width_dropdown.setFixedWidth(60)
        self.outline_width_dropdown.setToolTip(self.tr("Outline Width"))
        self.outline_width_dropdown.addItems(["1.0", "1.15", "1.3", "1.4", "1.5"])
        self.outline_width_dropdown.set_editable(True)

        outline_settings_layout.addWidget(self.outline_checkbox)
        outline_settings_layout.addWidget(self.outline_font_color_button)
        outline_settings_layout.addWidget(self.outline_width_dropdown)
        outline_settings_layout.addStretch()

        rendering_divider_top = MDivider("译文字体与描边")
        rendering_divider_bottom = MDivider()
        text_render_layout.addWidget(rendering_divider_top)
        text_render_layout.addLayout(font_settings_layout)
        text_render_layout.addLayout(main_text_settings_layout)
        text_render_layout.addLayout(outline_settings_layout)
        text_render_layout.addWidget(rendering_divider_bottom)

        tools_widget = QtWidgets.QWidget()
        tools_layout = QtWidgets.QVBoxLayout()

        misc_lay = QtWidgets.QHBoxLayout()

        self.pan_button = self.create_tool_button(svg="pan_tool.svg", checkable=True)
        self.pan_button.setToolTip(self.tr("Pan Image"))
        self.pan_button.clicked.connect(self.toggle_pan_tool)
        self.tool_buttons["pan"] = self.pan_button

        self.set_all_button = MPushButton(self.tr("Set for all"))
        self.set_all_button.setToolTip(
            self.tr("Sets the Source and Target Language on the current page for all pages")
        )

        misc_lay.addWidget(self.pan_button)
        misc_lay.addWidget(self.set_all_button)
        misc_lay.addStretch()

        box_tools_lay = QtWidgets.QHBoxLayout()

        self.box_button = self.create_tool_button(svg="select.svg", checkable=True)
        self.box_button.setToolTip(self.tr("Draw or Select Text Boxes"))
        self.box_button.clicked.connect(self.toggle_box_tool)
        self.tool_buttons["box"] = self.box_button

        self.delete_button = self.create_tool_button(svg="trash_line.svg", checkable=False)
        self.delete_button.setToolTip(self.tr("Delete Selected Box"))

        self.clear_rectangles_button = self.create_tool_button(svg="clear-outlined.svg")
        self.clear_rectangles_button.setToolTip(self.tr("Remove all the Boxes on the Image"))

        self.draw_blklist_blks = self.create_tool_button(svg="gridicons--create.svg")
        self.draw_blklist_blks.setToolTip(
            self.tr(
                "Draws all the Text Blocks in the existing Text Block List\n"
                "back on the Image (for further editing)"
            )
        )

        box_tools_lay.addWidget(self.box_button)
        box_tools_lay.addWidget(self.delete_button)
        box_tools_lay.addWidget(self.clear_rectangles_button)
        box_tools_lay.addWidget(self.draw_blklist_blks)

        self.change_all_blocks_size_dec = self.create_tool_button(svg="minus_line.svg")
        self.change_all_blocks_size_dec.setToolTip(self.tr("Reduce the size of all blocks"))

        self.change_all_blocks_size_diff = MLineEdit()
        self.change_all_blocks_size_diff.setFixedWidth(30)
        self.change_all_blocks_size_diff.setText("3")

        int_validator = QIntValidator()
        self.change_all_blocks_size_diff.setValidator(int_validator)
        self.change_all_blocks_size_diff.setAlignment(QtCore.Qt.AlignCenter)

        self.change_all_blocks_size_inc = self.create_tool_button(svg="add_line.svg")
        self.change_all_blocks_size_inc.setToolTip(self.tr("Increase the size of all blocks"))

        box_tools_lay.addStretch()
        box_tools_lay.addWidget(self.change_all_blocks_size_dec)
        box_tools_lay.addWidget(self.change_all_blocks_size_diff)
        box_tools_lay.addWidget(self.change_all_blocks_size_inc)
        box_tools_lay.addStretch()

        inp_tools_lay = QtWidgets.QHBoxLayout()

        self.brush_button = self.create_tool_button(svg="brush-fill.svg", checkable=True)
        self.brush_button.setToolTip(self.tr("Draw Brush Strokes for Cleaning Image"))
        self.brush_button.clicked.connect(self.toggle_brush_tool)
        self.tool_buttons["brush"] = self.brush_button

        self.eraser_button = self.create_tool_button(svg="eraser_fill.svg", checkable=True)
        self.eraser_button.setToolTip(self.tr("Erase Brush Strokes"))
        self.eraser_button.clicked.connect(self.toggle_eraser_tool)
        self.tool_buttons["eraser"] = self.eraser_button

        self.clear_brush_strokes_button = self.create_tool_button(svg="clear-outlined.svg")
        self.clear_brush_strokes_button.setToolTip(self.tr("Remove all the brush strokes on the Image"))

        inp_tools_lay.addWidget(self.brush_button)
        inp_tools_lay.addWidget(self.eraser_button)
        inp_tools_lay.addWidget(self.clear_brush_strokes_button)
        inp_tools_lay.addStretch()

        self.brush_eraser_slider = MSlider()
        self.brush_eraser_slider.setMinimum(1)
        self.brush_eraser_slider.setMaximum(100)
        self.brush_eraser_slider.setValue(10)
        self.brush_eraser_slider.setToolTip(self.tr("Brush/Eraser Size Slider"))
        self.brush_eraser_slider.valueChanged.connect(self.set_brush_eraser_size)

        tools_layout.addWidget(MDivider("平移画布与统一语言"))
        tools_layout.addLayout(misc_lay)
        box_div = MDivider("文本框 · 检测与调整")
        tools_layout.addWidget(box_div)
        tools_layout.addLayout(box_tools_lay)

        inp_div = MDivider("掩膜 · 标记待清除区域")
        tools_layout.addWidget(inp_div)
        tools_layout.addLayout(inp_tools_lay)
        tools_layout.addWidget(self.brush_eraser_slider)
        tools_layout.addWidget(MDivider("修复补丁 · 直接覆色"))
        paint_options = QtWidgets.QHBoxLayout()
        self.paint_color = QtWidgets.QPushButton("#FFFFFF")
        self.paint_color.setToolTip("选择覆盖颜色，支持输入 HEX")
        paint_options.addWidget(self.paint_color)
        paint_options.addWidget(QtWidgets.QLabel("笔宽"))
        self.paint_width = QtWidgets.QSpinBox()
        self.paint_width.setRange(1, 1024)
        self.paint_width.setValue(12)
        self.paint_width.setSuffix(" px")
        paint_options.addWidget(self.paint_width)
        paint_options.addStretch()
        tools_layout.addLayout(paint_options)
        paint_tools = QtWidgets.QHBoxLayout()
        for key, svg, title, tip in (
            ("pick", "eyedropper.svg", "吸管", "从底图及修复补丁取色，忽略译文与标记"),
            ("paint", "brush-fill.svg", "覆色画笔", "直接覆盖残字，无需再点清除"),
            ("rect", "rectangle-fill.svg", "矩形填充", "拖动两个对角点填充纯色"),
            ("erase", "eraser_fill.svg", "擦除覆色", "只擦除手动覆色，保留模型修复和原图"),
        ):
            button = self.create_tool_button(svg=svg, checkable=True)
            button.setAccessibleName(title)
            button.setToolTip(f"{title} · {tip}")
            name = "patch_" + key
            self.tool_buttons[name] = button
            button.clicked.connect(lambda checked, tool=name: self.set_tool(tool if checked else None))
            paint_tools.addWidget(button)
        paint_tools.addStretch()
        tools_layout.addLayout(paint_tools)
        tools_layout.addStretch()
        tools_widget.setLayout(tools_layout)

        tools_scroll = QtWidgets.QScrollArea()
        tools_scroll.setWidgetResizable(True)
        tools_scroll.setWidget(tools_widget)
        tools_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        tools_scroll.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        tools_scroll.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)

        self.text_inputs = QtWidgets.QWidget()
        input_layout.setContentsMargins(0, 0, 0, 0)
        self.text_inputs.setLayout(input_layout)
        right_layout.addWidget(self.text_inputs)

        self.review_text = QtWidgets.QWidget()
        review_layout = QtWidgets.QHBoxLayout(self.review_text)
        review_layout.setContentsMargins(0, 0, 0, 0)
        self.review_fields = []
        for title in ("原文", "译文"):
            column = QtWidgets.QVBoxLayout()
            column.addWidget(MDivider(title))
            field = MTextEdit()
            field.setFixedHeight(120)
            field.setReadOnly(True)
            column.addWidget(field)
            review_layout.addLayout(column)
            self.review_fields.append(field)
        self.review_text.hide()
        right_layout.addWidget(self.review_text)

        self.edit_tools = QtWidgets.QWidget()
        tools = QtWidgets.QVBoxLayout(self.edit_tools)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.addLayout(text_render_layout)
        tools.addWidget(tools_scroll, 1)
        right_layout.addWidget(self.edit_tools, 1)

        right_widget = QtWidgets.QWidget()
        right_widget.setLayout(right_layout)

        self.workspace_splitter = splitter = QtWidgets.QSplitter()
        splitter.addWidget(left_widget)
        splitter.addWidget(central_widget)
        splitter.addWidget(right_widget)
        self.dsh_panel = DshPanel()
        splitter.addWidget(self.dsh_panel)
        splitter.setCollapsible(3, False)
        splitter.setStretchFactor(3, 0)
        self.dsh_panel.hide()

        right_widget.setMinimumWidth(240)

        # Keep the canvas dominant even with the fixed initial width of the DSH pane.
        splitter.setStretchFactor(0, 24)
        splitter.setStretchFactor(1, 80)
        splitter.setStretchFactor(2, 14)

        content_layout = QtWidgets.QVBoxLayout()
        content_layout.addWidget(header)
        self.layer_bar = QtWidgets.QWidget()
        layers = QtWidgets.QHBoxLayout(self.layer_bar)
        layers.setContentsMargins(0, 0, 0, 0)
        # Equal side columns keep the five toggles aligned with the view switch.
        self.layer_hint = MLabel()
        self.layer_hint.setTextFormat(QtCore.Qt.PlainText)
        self.layer_hint.set_elide_mode(QtCore.Qt.ElideRight)
        self.layer_hint.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        layers.addWidget(self.layer_hint, 1)
        self.layer_buttons = {}
        for key, title in (("original", "原图"), ("boxes", "文本框"), ("mask", "掩膜"),
                           ("patches", "修复补丁"), ("text", "译文")):
            button = MPushButton(title).small()
            button.setCheckable(True)
            button.setToolTip(f"显示或隐藏{title}，可多选")
            self.layer_buttons[key] = button
            layers.addWidget(button)
        actions = QtWidgets.QWidget()
        self.layer_actions = QtWidgets.QHBoxLayout(actions)
        self.layer_actions.setContentsMargins(0, 0, 0, 0)
        self.layer_actions.addStretch()
        layers.addWidget(actions, 1)
        self.set_visible_layers(("original", "boxes"))
        self.view_toggle.toggled.connect(self.sync_view_toggle)
        self.layer_bar.hide()
        content_layout.addWidget(self.layer_bar)
        content_layout.addWidget(splitter)

        content_layout.setStretchFactor(splitter, 1)

        content_widget.setLayout(content_layout)

        return content_widget

    def create_tool_button(self, text: str = "", svg: str = "", checkable: bool = False):
        if text:
            button = MToolButton().svg(svg).text_beside_icon()
            button.setText(text)
        else:
            button = MToolButton().svg(svg)

        button.setCheckable(True) if checkable else button.setCheckable(False)

        return button
