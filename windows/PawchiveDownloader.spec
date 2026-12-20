# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
import sys

directory = Path(SPECPATH)
sys.path.insert(0, str(directory))
from build_support import without_system_icu
from PySide6.QtCore import QLibraryInfo

translations=Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
translation_datas=[(str(translations/('qtbase_'+language+'.qm')), 'translations')
                   for language in ('zh_CN','zh_TW','ja')]

a = Analysis(
    [str(directory / 'download_pawchive_images.py')],
    pathex=[str(directory)],
    binaries=[],
    datas=[(str(directory / '1.ico'), '.'),(str(directory/'neko.ico'),'.'),
           (str(directory/'activation_public.json'),'.')]+[
               (str(directory/'assets/companions'/(name+'.png')),'assets/companions')
               for name in ('butter','mint','calico')]+[
               (str(directory/'assets'/name),'assets') for name in
               ('cathead_butter.ico','cathead_calico.ico','cathead_mint.ico','star_lines.json')]+translation_datas,
    # These modules are imported from menu/dialog callbacks, so keeping them
    # explicit makes the frozen build independent of PyInstaller's optional
    # function-scope import analysis.
    hiddenimports=['artist_cards', 'popular_features', 'subscriptions', 'subscription_ui',
                   'queue_operations', 'queue_failure_ui','queue_recycle','recycle_ui','download_plan',
                   'update_checker','release_story','release_diary_ui','version_companions','glass_ui','glass_interactions','checkin_stamps','artist_migration','download_settings',
                   'static_download_plan','artist_lookup','batch_artists','subscription_preview','ota_update',
                   'background_surfaces','pixiv_integration','pixiv_plugin','source_journal',
                   'directory_easter_egg','star_keepsake','star_animations','gui_gc','acrylic_background',
                   'http_sessions','stream_resume','pawchive_integrity','download_performance',
                   'startup_presentation','windows_identity','github_repository',
                   'pixiv_core.web_login','pixiv_core.login_workers','PySide6.QtWebEngineCore',
                   'PySide6.QtWebEngineWidgets'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(directory / 'runtime_windows_icu.py')],
    excludes=['PyQt5', 'PyQt6', 'PySide2'],
    noarchive=False,
)
a.binaries = without_system_icu(a.binaries)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name='XphOS',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(directory / '1.ico'),
    version=str(directory / 'version_info.txt'),
)
