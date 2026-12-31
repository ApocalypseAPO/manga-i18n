"""Register this Manga I18n checkout for the current Windows user."""
from pathlib import Path
import sys


PROG_ID = "MangaI18n.Project"


def open_command(python, script):
    return f'"{python}" -B "{script}" "%1"'


def register():
    import ctypes
    import winreg

    root = Path(__file__).resolve().parent
    launcher = Path(sys.executable).with_name("pythonw.exe")
    script = root / "manga_i18n.py"
    icon = root / "resources/icons/file_icon.ico"
    for path in (launcher, script, icon):
        if not path.is_file():
            raise FileNotFoundError(path)

    def write(key, value, name=""):
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Software\\Classes\\" + key) as handle:
            winreg.SetValueEx(handle, name, 0, winreg.REG_SZ, value)

    write(PROG_ID, "Manga I18n Project")
    write(PROG_ID + r"\DefaultIcon", f'"{icon}",0')
    write(PROG_ID + r"\Application", "Manga I18n", "ApplicationName")
    write(PROG_ID + r"\shell\open\command", open_command(launcher, script))
    write(r".mi18n\OpenWithProgids", "", PROG_ID)
    # Leave an existing handler and Explorer's UserChoice preference intact.
    try:
        current = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, ".mi18n")
    except FileNotFoundError:
        current = None
    if not current or current == PROG_ID:
        write(".mi18n", PROG_ID)
    else:
        print(f"Existing .mi18n handler kept: {current}. Select Manga I18n in Open with.")
    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # SHCNE_ASSOCCHANGED
    print(f"Registered Manga I18n for .mi18n files using {script}")


if __name__ == "__main__":
    if sys.platform != "win32":
        raise SystemExit("This registration script is for Windows only.")
    register()
