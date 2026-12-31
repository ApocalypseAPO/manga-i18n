from __future__ import annotations

from typing import TYPE_CHECKING

from modules.utils.archives import close_pdf_cache
from . import archive
from .native_state import (
    load_archive,
    release_blob_paths,
    ensure_lazy_blob_materialized,
    remap_project_file_path,
    save_archive,
)

if TYPE_CHECKING:
    from controller import MangaI18n


def save_state_to_proj_file(main_window: MangaI18n, file_name: str):
    if not str(file_name).lower().endswith(".mi18n"):
        raise ValueError("Manga I18n projects require .mi18n")
    return save_archive(main_window, file_name)


def close_state_store(file_name: str | None = None) -> None:
    release_blob_paths(file_name)
    # Release cached pdfplumber objects to free memory.
    close_pdf_cache()


def ensure_project_blob_materialized(path: str) -> bool:
    return ensure_lazy_blob_materialized(path)


def load_state_from_proj_file(main_window: MangaI18n, file_name: str):
    if not archive.native(file_name):
        raise ValueError("Expected a native .mi18n project")
    return load_archive(main_window, file_name)
