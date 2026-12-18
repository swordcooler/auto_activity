@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================
echo   打包 自动活动 (单文件)
echo ============================================
echo.

if not exist main.py (
    echo [错误] 找不到 main.py
    pause
    exit /b 1
)

REM ---------- 图标 ----------
set ICON_ARG=
if exist 1.ico (
    echo [图标] 使用 1.ico
    set ICON_ARG=--icon 1.ico
) else (
    echo [图标] 未找到 1.ico，跳过图标
)

echo.
echo [1/3] 检查依赖...
pip show pyinstaller >nul 2>&1
if errorlevel 1 (
    echo   - 安装 pyinstaller
    pip install pyinstaller
)

echo.
echo [2/3] 清理旧构建...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist
if exist 自动活动.spec del /q 自动活动.spec

echo.
echo [3/3] 打包中（可能需要 2-5 分钟）...
pyinstaller ^
    --name 自动活动 ^
    --onefile ^
    --windowed ^
    --noconfirm ^
    --clean ^
    %ICON_ARG% ^
    --collect-all playwright ^
    --collect-all pypinyin ^
    --hidden-import pandas ^
    --hidden-import openpyxl ^
    --hidden-import tkinter ^
    main.py

if errorlevel 1 (
    echo.
    echo [错误] 打包失败！
    pause
    exit /b 1
)

echo.
echo ============================================
echo   打包完成！
echo   可执行文件: dist\自动活动.exe
echo ============================================
echo.
echo [重要] 首次运行前，把以下文件放到 exe 同级目录：
echo   - config.json
echo   - price_config.json
echo   - 活动价批量修改模版.xlsx
echo.
pause