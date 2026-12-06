@echo off
setlocal
chcp 65001 >nul
title Брандмауэр для пульта Яндекс Музыки

set "PORT=%~1"
if "%PORT%"=="" set "PORT=8765"

net session >nul 2>&1
if errorlevel 1 (
    echo Запрашиваю права администратора...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '%PORT%' -Verb RunAs"
    exit /b
)

netsh advfirewall firewall delete rule name="Yandex Music Remote" >nul 2>&1
netsh advfirewall firewall add rule name="Yandex Music Remote" dir=in action=allow protocol=TCP localport=%PORT% profile=private,domain
if errorlevel 1 (
    echo.
    echo   Не удалось создать правило брандмауэра.
    echo   Попробуй запустить файл ещё раз от имени администратора.
) else (
    echo.
    echo   Готово: TCP-порт %PORT% разрешён в частной и доменной сети.
)
echo.
pause
