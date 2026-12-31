from pathlib import Path
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, field_validator

from app.projects.native_state import UUID4_PATTERN
from modules.utils.language_utils import language_codes

IMAGES = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".avif"}
COMICS = {".cbz", ".zip", ".cbr", ".rar", ".7z", ".cb7", ".cbt", ".tar", ".pdf", ".epub"}
Identifier = Annotated[str, Field(pattern=UUID4_PATTERN)]
Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
Box = tuple[int, int, int, int]
Text = Annotated[str, Field(max_length=12000)]


def check(condition, message, status=409):
    if not condition:
        raise HTTPException(status, message)


def local_path(raw, suffixes, private, *, directory=False):
    p = Path(raw)
    check(p.is_absolute() and not str(p).startswith(("\\\\", "//"))
          and ":" not in str(p)[len(p.anchor):] and not p.is_symlink(),
          "Absolute local path required", 422)
    p = p.resolve()
    if directory and p.is_dir():
        check(not p.is_relative_to(private), "Invalid input directory", 422)
        return p
    check(p.suffix.lower() in suffixes and p.parent.is_dir() and not p.is_relative_to(private)
          and (not p.exists() or p.is_file()), "Invalid file type or location", 422)
    return p


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=False)


class Project(Input):
    path: str


class Begin(Project):
    page_ids: list[Identifier] = Field(min_length=1)


class Undo(Project):
    batch_id: Identifier
    page_id: Identifier


class End(Input):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    summary: str = Field(min_length=1, max_length=2000)


class Arrange(Input):
    action: Literal["move", "insert", "remove"]
    page_id: Identifier | None = None
    before: Identifier | None = None
    inputs: list[str] = Field(default_factory=list)
    confirmed: bool = Field(strict=True)

    @field_validator("confirmed")
    @classmethod
    def must_confirm(cls, value):
        if not value:
            raise ValueError("Ask the user to confirm the layout first")
        return value


class Languages(Input):
    source: str | None = None
    target: str | None = None

    @field_validator("source", "target")
    @classmethod
    def language(cls, value, info):
        if value not in language_codes and not (info.field_name == "source" and value == "Auto"):
            raise ValueError("Use a canonical language name")
        return value


class Import(Languages):
    inputs: list[str] = Field(min_length=1)


class Create(Import, Project):
    pass


class Pages(Input):
    pages: list[PositiveInt] | None = Field(default=None, min_length=1)


class Preprocess(Languages):
    ocr: Literal["Default", "Manga OCR", "Pororo"] = "Default"
    inpainter: Literal["LaMa", "MI-GAN", "AOT"] = "AOT"


class Tools(Pages, Preprocess):
    skip: bool | None = None


class Style(Input):
    font: str = Field(default="Microsoft YaHei", min_length=1, max_length=128)
    size: int = Field(default=36, ge=4, le=512)
    minimum: int = Field(default=6, ge=1, le=512)
    spacing: float = Field(default=1, ge=0.2, le=6)
    color: Color = "#000000"
    align: Literal["left", "center", "right"] = "center"
    bold: bool = False
    italic: bool = False
    underline: bool = False
    outline: Color | None = "#ffffff"
    width: float = Field(default=1, ge=0, le=30)
    vertical: bool | None = None
    rtl: bool = False


class Change(Input):
    page: PositiveInt
    id: Identifier | None = None
    box: Box | None = None
    angle: float | None = Field(default=None, ge=-360, le=360)
    source_text: Text | None = None
    translation: Text | None = None
    style: Style | None = None
    remove: bool = False


class Edit(Input):
    items: list[Change] = Field(min_length=1)
    render: bool = False


class Translation(Input):
    page: PositiveInt
    id: Identifier
    translation: Text
    expected_source: Text | None = None


class Manuscript(Input):
    items: list[Translation] = Field(min_length=1)
    render: bool = True


class Patch(Input):
    page: PositiveInt
    mode: Literal["paint", "rect", "erase"]
    points: list[tuple[int, int]] = Field(min_length=1, max_length=30000)
    width: int = Field(default=12, ge=1, le=1024)
    color: Color | None = None
    sample: tuple[int, int] | None = None


class Brush(Input):
    page: PositiveInt
    mode: Literal["paint", "erase", "clear"]
    points: list[tuple[int, int]] = Field(default_factory=list, max_length=30000)
    width: float = Field(default=25, ge=1, le=1024)


class Render(Pages):
    style: Style | None = None


class Replace(Pages):
    field: Literal["source_text", "translation"] = "translation"
    find: str = Field(min_length=1)
    replacement: Text


class Export(Render):
    path: str
    rerender: bool = True
    allow_missing: bool = False
