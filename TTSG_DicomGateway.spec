# -*- mode: python ; coding: utf-8 -*-
# Nguồn cấu hình build DUY NHẤT cho Gateway Server — build_server_exe.bat chạy file này.
# Sửa hidden imports / datas tại đây, không thêm tham số CLI vào các file .bat.


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('templates', 'templates'), ('static', 'static'), ('docs/index.html', 'docs')],
    hiddenimports=['waitress', 'cryptography', 'pydicom', 'pynetdicom', 'watchdog', 'pypdfium2', 'PIL', 'yaml', 'sqlite3', 'werkzeug', 'jinja2', 'license_manager', 'utils', 'dicom_builder', 'dicom_sender', 'retry_worker', 'worklist_client', 'storage_commitment_listener', 'pymssql', 'secret_store', 'his_client', 'hl7_builder', 'hl7_push_store', 'pacs_hl7_service'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # license_generator là công cụ ký license của nhà phát triển — không bao giờ giao cho khách
    excludes=['license_generator', 'pytest'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='TTSG_DicomGateway',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['static/favicon.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='TTSG_DicomGateway',
)
