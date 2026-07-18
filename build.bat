@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo [1/4] 安装 PyInstaller（若已安装会跳过）...
python -m pip install -q "pyinstaller>=6.0"
if errorlevel 1 (
  echo pip 安装失败
  pause
  exit /b 1
)
echo [2/4] 打包单文件 exe...
python -m PyInstaller --noconfirm --clean --onefile --windowed --name "PosBatchConsumeForm" main.py
if errorlevel 1 (
  echo 打包失败
  pause
  exit /b 1
)
echo [3/4] 复制配置与版本文件到 dist...
if not exist "dist\config.json" copy /Y config.example.json "dist\config.json" >nul
copy /Y VERSION "dist\VERSION" >nul
copy /Y RELEASE_SUMMARY "dist\RELEASE_SUMMARY" >nul
echo [4/4] 完成
echo.
echo 产物：dist\PosBatchConsumeForm.exe
echo 请与 dist\config.json、VERSION、RELEASE_SUMMARY 放在同一目录使用。
pause
