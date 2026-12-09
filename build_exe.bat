@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo [1/3] 安装运行依赖...
python -m pip install -r requirements.txt
echo [2/3] 安装打包工具...
python -m pip install pyinstaller
echo [3/3] 打包 exe...
pyinstaller --noconfirm --onefile --windowed --name "拾文" --icon "assets\icon.ico" --add-data "assets\icon.ico;assets" --workpath build --distpath dist gzh_extractor.py
echo.
echo 完成：dist\拾文.exe
pause
