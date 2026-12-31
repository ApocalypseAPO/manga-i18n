#!/usr/bin/env python3
"""Build the Windows desktop app as dist/manga-i18n.exe.

From the repository root, in a dedicated Windows Python 3.13 environment:
    python -m pip install -r requirements.txt
    python src/prepare_models.py --download  # only if models are missing
    python tools/build_exe.py

Bundle the verified default models from src/models or MANGA_I18N_MODELS.
"""
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
BUILD = ROOT / "build" / "windows"


def model_assets() -> list[tuple[Path, str]]:
    """Use the same registry and checksum validation as prepare_models.py."""
    sys.path.insert(0, str(SRC))
    from prepare_models import DEFAULT_MODELS
    from modules.utils.download import ModelDownloader, models_base_dir

    root = Path(models_base_dir)
    assets = []
    for model in DEFAULT_MODELS:
        try:
            files = ModelDownloader.file_paths(model)
        except FileNotFoundError as exc:
            raise SystemExit(
                f"Missing or invalid model {model.value} in {root}. "
                "Run python src/prepare_models.py --download and rebuild."
            ) from exc
        for path in map(Path, files):
            destination = Path("models") / path.parent.relative_to(root)
            assets.append((path, destination.as_posix()))
    print(f"Verified {len(DEFAULT_MODELS)} models ({len(assets)} files) in {root}", flush=True)
    return assets


def main() -> None:
    if sys.platform != "win32":
        raise SystemExit("Build the Windows EXE on Windows.")
    try:
        from PyInstaller.__main__ import run
        from PyInstaller.utils.hooks import collect_delvewheel_libs_directory
    except ModuleNotFoundError as exc:
        raise SystemExit(f"{exc}. Run python -m pip install -r requirements.txt") from exc

    # Only registered model files and desktop assets go into the executable.
    assets = [
        (SRC / "resources/icons/*.svg", "resources/icons"),
        (SRC / "resources/static", "resources/static"),
        (SRC / "resources/translations/compiled/*.qm", "resources/translations/compiled"),
        (ROOT / "LICENSE", "."),
        (ROOT / "NOTICE", "."),
        *model_assets(),
    ]
    # PhotoshopAPI is imported lazily and ships its DLLs outside its package.
    datas, binaries = collect_delvewheel_libs_directory("photoshopapi")
    run([
        "--onefile", "--windowed", "--noupx", "--noconfirm",
        "--name", "manga-i18n",
        "--icon", str(SRC / "resources/icons/icon.ico"),
        "--distpath", str(ROOT / "dist"),
        "--workpath", str(BUILD / "work"),
        "--specpath", str(BUILD),
        "--paths", str(SRC),
        "--hidden-import", "photoshopapi",
        "--exclude-module", "torch",
        "--exclude-module", "torchvision",
        *(f"--add-data={path}:{dest}" for path, dest in assets + datas),
        *(f"--add-binary={path}:{dest}" for path, dest in binaries),
        str(SRC / "manga_i18n.py"),
    ])


if __name__ == "__main__":
    main()
