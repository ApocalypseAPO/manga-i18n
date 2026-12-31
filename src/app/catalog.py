"""Built-in language names and rendering options."""
from modules.utils.language_utils import language_codes


def _rendering(language: str) -> dict[str, bool | str]:
    return {
        "direction": "rtl" if language in {"Arabic", "Hebrew", "Persian"} else "ltr",
        "no_space": language in {"Japanese", "Simplified Chinese", "Traditional Chinese", "Thai"},
        "vertical": language in {"Japanese", "Simplified Chinese", "Traditional Chinese"},
    }


TARGET_LANGUAGES = [
    {"value": value, "label": label, "code": language_codes[value], "rendering": _rendering(value)} for value, label in [
        ("English", "English"), ("Korean", "한국어"), ("Japanese", "日本語"),
        ("French", "Français"), ("Simplified Chinese", "简体中文"),
        ("Traditional Chinese", "繁體中文"), ("Russian", "Русский"), ("German", "Deutsch"),
        ("Dutch", "Nederlands"), ("Spanish", "Español"), ("Italian", "Italiano"),
        ("Turkish", "Türkçe"), ("Polish", "Polski"), ("Portuguese", "Português"),
        ("Brazilian Portuguese", "Português (Brasil)"), ("Thai", "ไทย"), ("Vietnamese", "Tiếng Việt"),
        ("Hungarian", "Magyar"), ("Indonesian", "Bahasa Indonesia"), ("Finnish", "Suomi"),
        ("Arabic", "العربية"), ("Hebrew", "עברית"), ("Czech", "Čeština"),
        ("Croatian", "Hrvatski"), ("Persian", "فارسی"), ("Romanian", "Română"), ("Mongolian", "Монгол"),
    ]
]
