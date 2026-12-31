from PySide6.QtGui import QTextCursor


def qt_offset(text: str, index: int) -> int:
    """QTextCursor counts UTF-16 code units, including surrogate pairs."""
    return len(text[:index].encode("utf-16-le")) // 2


def apply_text_delta(doc, new_text: str) -> bool:
    old_text = doc.toPlainText()
    if old_text == new_text:
        return False

    prefix = 0
    max_prefix = min(len(old_text), len(new_text))
    while prefix < max_prefix and old_text[prefix] == new_text[prefix]:
        prefix += 1

    suffix = 0
    max_suffix = min(len(old_text) - prefix, len(new_text) - prefix)
    while suffix < max_suffix and old_text[-(suffix + 1)] == new_text[-(suffix + 1)]:
        suffix += 1

    old_mid_end = len(old_text) - suffix
    new_mid_end = len(new_text) - suffix
    old_mid = old_text[prefix:old_mid_end]
    new_mid = new_text[prefix:new_mid_end]

    cursor = QTextCursor(doc)
    start = qt_offset(old_text, prefix)
    cursor.setPosition(start)
    insert_format = cursor.charFormat() if old_text else None

    cursor.beginEditBlock()
    if old_mid:
        cursor.setPosition(start)
        cursor.setPosition(qt_offset(old_text, old_mid_end), QTextCursor.KeepAnchor)
        cursor.removeSelectedText()
    if new_mid:
        cursor.setPosition(start)
        if insert_format is not None:
            cursor.setCharFormat(insert_format)
        cursor.insertText(new_mid)
    cursor.endEditBlock()
    return True
