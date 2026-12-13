# -*- mode: python ; coding: utf-8 -*-
"""Build on Windows with: python -m PyInstaller --noconfirm build.spec"""
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules, collect_data_files

root = Path(SPECPATH)
datas = [(str(root / 'resources/default_config.json'), 'resources'), (str(root / 'LICENSE'), '.')]
for name in ('dropdown_arrow', 'login_btn', 'power_btn', 'return_login_btn'):
    datas.append((str(root / 'Switcher/imgs' / (name + '.png')), 'Switcher/imgs'))
datas += collect_data_files('customtkinter')
binaries = []
hidden = collect_submodules('gameauto') + ['gui', 'config_manager', 'core.task_runner', 'core.scheduler', 'psutil', 'requests', 'pydirectinput', 'pyautogui', 'PIL.ImageGrab']
for package in ('numpy', 'cv2'):
    package_data, package_bins, package_imports = collect_all(package)
    datas += package_data
    binaries += package_bins
    hidden += package_imports

a = Analysis([str(root / 'main.py')], pathex=[str(root)], binaries=binaries, datas=datas, hiddenimports=hidden,
             excludes=['tkinter.test', 'matplotlib', 'pandas', 'scipy'], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name='GameAutoDaily', console=False,
          debug=False, strip=False, upx=False, disable_windowed_traceback=False)
