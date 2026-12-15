@echo off
if /i not "%~1"=="--hidden" (
    start "" /b wscript.exe //B //NoLogo "%~dp0iniciar_luz_java.vbs" "%~f0"
    exit /b
)
setlocal
cd /d "%~dp0.."
java Control\LuzAmbientalApp.java
if errorlevel 1 (
    endlocal
    exit /b 1
)
endlocal
exit /b 0
