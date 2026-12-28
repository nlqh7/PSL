@echo off
chcp 936 >nul
cd /d "%~dp0"
if exist "%~dp0MC开服台.exe" (
  start "" "%~dp0MC开服台.exe"
  exit /b 0
)
if exist "%~dp0desktop\dist\MC开服台.exe" (
  start "" "%~dp0desktop\dist\MC开服台.exe"
  exit /b 0
)
set "PYW=%~dp0runtime\python\pythonw.exe"
if exist "%PYW%" (
  start "" "%PYW%" "%~dp0server_client.py"
  exit /b 0
)
set "PYW="
for /f "delims=" %%i in ('where pythonw 2^>nul') do (
  if not defined PYW echo %%i | findstr /i /c:"WindowsApps" >nul || set "PYW=%%i"
)
if defined PYW (
  start "" "%PYW%" "%~dp0server_client.py"
  exit /b 0
)
where pyw >nul 2>nul
if not errorlevel 1 (
  start "" pyw -3 "%~dp0server_client.py"
  exit /b 0
)
echo [PSL] 未找到桌面程序、内置 Python 运行时或系统 Python。
echo 请安装 Python 3.10 或更高版本（安装时勾选 Add python.exe to PATH），或下载 Release 便携版解压运行。
pause
