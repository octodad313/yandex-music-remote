@echo off
setlocal
chcp 65001 >nul
title Пульт Яндекс Музыки
cd /d "%~dp0"

echo.
echo   Пульт Яндекс Музыки
echo   ------------------------------

set "PYTHON=python"
where python >nul 2>&1
if errorlevel 1 (
    where py >nul 2>&1
    if errorlevel 1 goto :python_missing
    set "PYTHON=py -3"
)

%PYTHON% -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 goto :python_version

if not exist ".venv\Scripts\python.exe" (
    echo   Первый запуск: создаю окружение...
    %PYTHON% -m venv .venv
    if errorlevel 1 goto :env_fail
)

".venv\Scripts\python.exe" -c "import winrt.windows.media.control, pycaw, qrcode" >nul 2>&1
if errorlevel 1 (
    echo   Устанавливаю зависимости...
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
    if errorlevel 1 goto :deps_fail
)

".venv\Scripts\python.exe" server.py %*
set "exit_code=%errorlevel%"
if not "%exit_code%"=="0" (
    echo.
    echo   Пульт завершился с ошибкой. Код: %exit_code%
)
echo.
pause
exit /b %exit_code%

:python_missing
echo.
echo   Python не найден.
echo   Установи Python 3.10+ с https://www.python.org/downloads/windows/
echo   и включи "Add python.exe to PATH".
pause
exit /b 1

:python_version
echo.
echo   Нужен Python 3.10 или новее.
echo   Скачай актуальную версию: https://www.python.org/downloads/windows/
pause
exit /b 1

:env_fail
echo.
echo   Не удалось создать окружение. Проверь установку Python и права на папку.
pause
exit /b 1

:deps_fail
echo.
echo   Не удалось установить зависимости. Проверь интернет и попробуй снова.
pause
exit /b 1
