from __future__ import annotations

from PySide6.QtCore import QCoreApplication
from typing import TYPE_CHECKING
from modules.inpainting.lama import LaMa
from modules.inpainting.mi_gan import MIGAN
from modules.inpainting.aot import AOT
from modules.inpainting.schema import Config
from app.ui.messages import Messages
from app.ui.settings.settings_page import SettingsPage

if TYPE_CHECKING:
    from controller import MangaI18n

inpaint_map = {
    "LaMa": LaMa,
    "MI-GAN": MIGAN,
    "AOT": AOT,
}


def get_inpainter_backend(inpainter_key: str) -> str:
    inpainter_cls = inpaint_map[inpainter_key]
    return getattr(inpainter_cls, "preferred_backend", "onnx")

def get_config(settings_page: SettingsPage):
    strategy_settings = settings_page.get_hd_strategy_settings()
    if strategy_settings['strategy'] == settings_page.ui.tr("Resize"):
        config = Config(hd_strategy="Resize", hd_strategy_resize_limit = strategy_settings['resize_limit'])
    elif strategy_settings['strategy'] == settings_page.ui.tr("Crop"):
        config = Config(hd_strategy="Crop", hd_strategy_crop_margin = strategy_settings['crop_margin'],
                        hd_strategy_crop_trigger_size = strategy_settings['crop_trigger_size'])
    else:
        config = Config(hd_strategy="Original")

    return config

def validate_ocr(main: MangaI18n):
    if main.settings_page.get_tool_selection("ocr") not in {"Default", "Manga OCR", "Pororo"}:
        Messages.show_missing_tool_error(main, QCoreApplication.translate("Messages", "Text Recognition model"))
        return False
    return True


def validate_translator(main: MangaI18n, target_lang: str):
    from modules.translation.llm.custom import local_base_url

    settings = main.settings_page
    if settings.get_tool_selection("translator") != "Custom":
        Messages.show_missing_tool_error(main, QCoreApplication.translate("Messages", "Translator"))
        return False
    options = settings.get_llm_settings()
    try:
        local_base_url(options.get("api_url", ""))
    except ValueError:
        Messages.show_custom_not_configured_error(main)
        return False
    if not options.get("model", "").strip():
        Messages.show_custom_not_configured_error(main)
        return False
    return True


def font_selected(main: MangaI18n):
    if not main.render_settings().font_family:
        Messages.select_font_error(main)
        return False
    return True

def validate_settings(main: MangaI18n, target_lang: str):
    if not validate_ocr(main):
        return False
    if not validate_translator(main, target_lang):
        return False
    if not font_selected(main):
        return False
    
    return True
