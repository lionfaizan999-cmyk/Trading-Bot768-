@echo off
:: BatchGotAdmin
:-------------------------------------
REM --> Check for permissions
>nul 2>&1 "%SYSTEMROOT%\system32\cacls.exe" "%SYSTEMROOT%\system32\config\system"

REM --> If error flag set, we do not have admin.
if '%errorlevel%' NEQ '0' (
    echo Requesting Administrator privileges to allow Mobile Connection...
    goto UACPrompt
) else ( goto gotAdmin )

:UACPrompt
    echo Set UAC = CreateObject^("Shell.Application"^) > "%temp%\getadmin.vbs"
    echo UAC.ShellExecute "cmd.exe", "/c ""%~s0""", "", "runas", 1 >> "%temp%\getadmin.vbs"

    "%temp%\getadmin.vbs"
    del "%temp%\getadmin.vbs"
    exit /B

:gotAdmin
    pushd "%CD%"
    CD /D "%~dp0"
:--------------------------------------

echo ========================================================
echo   Allowing Mobile Phone Connection in Windows Firewall
echo ========================================================
echo.

netsh advfirewall firewall delete rule name="Quotex Bot Port 5000" >nul 2>&1
netsh advfirewall firewall add rule name="Quotex Bot Port 5000" dir=in action=allow protocol=TCP localport=5000 profile=any remoteip=any >nul 2>&1

echo [SUCCESS] Port 5000 is now ALLOWED through Windows Firewall!
echo Your mobile phone can now connect to:
echo http://192.168.0.106:5000
echo.
pause
