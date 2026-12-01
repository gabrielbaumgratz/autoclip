@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Rode instalar.bat primeiro. / Run instalar.bat first.
  pause
  exit /b 1
)
set "PY=.venv\Scripts\python.exe"
if "%~1"=="" goto menu
if /i "%~1"=="demo" goto demo
if /i "%~1"=="configurar" goto configurar
"%PY%" clipper.py %*
exit /b %errorlevel%

:demo
"%PY%" demo.py %2 %3 %4
exit /b %errorlevel%

:configurar
"%PY%" configurar.py %2 %3
exit /b %errorlevel%

:menu
echo.
echo AutoClip
echo Cole um link ou arraste um video para esta janela e aperte Enter.
echo Paste a link or drag a video here and press Enter.
set "ALVO="
set /p "ALVO=> "
if not defined ALVO exit /b 0
set "ALVO=%ALVO:"=%"
"%PY%" clipper.py "%ALVO%"
pause
