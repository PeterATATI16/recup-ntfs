@echo off
cd /d "%~dp0"
py -m venv .venv-build || goto :erreur
.venv-build\Scripts\python -m pip install pyinstaller || goto :erreur
rem --onedir : rien n est decompresse sur C: au lancement.
.venv-build\Scripts\python -m PyInstaller --noconfirm --onedir --console --uac-admin --name recup-ntfs --add-data "recup\index.html;recup" lancer.py || goto :erreur
echo.
echo Termine : dossier dist\recup-ntfs
pause
exit /b 0
:erreur
echo La generation a echoue.
pause
exit /b 1
