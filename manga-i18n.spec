"""Build the Manga I18n macOS app from the repository root."""

name = "Manga I18n"
project_type = "app.manga-i18n.project"
analysis = Analysis(
    ["src/manga_i18n.py"],
    pathex=["src"],
    datas=[("src/resources", "resources"), ("LICENSE", "."), ("NOTICE", ".")],
    hiddenimports=["photoshopapi"],
)
pyz = PYZ(analysis.pure)
exe = EXE(pyz, analysis.scripts, [], exclude_binaries=True, name=name, console=False)
bundle = COLLECT(exe, analysis.binaries, analysis.datas, name=name)
app = BUNDLE(
    bundle,
    name=name + ".app",
    icon="src/resources/icons/icon.icns",
    bundle_identifier="app.manga-i18n.desktop",
    info_plist={
        "CFBundleDisplayName": name,
        "CFBundleDocumentTypes": [{
            "CFBundleTypeName": "Manga I18n Project",
            "CFBundleTypeRole": "Editor",
            "CFBundleTypeIconFile": "resources/icons/file_icon.icns",
            "LSHandlerRank": "Owner",
            "LSItemContentTypes": [project_type],
        }],
        "UTExportedTypeDeclarations": [{
            "UTTypeIdentifier": project_type,
            "UTTypeDescription": "Manga I18n Project",
            "UTTypeConformsTo": ["public.data"],
            "UTTypeTagSpecification": {"public.filename-extension": ["mi18n"]},
        }],
    },
)
