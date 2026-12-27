@echo off
call "C:\Program Files\Microsoft Visual Studio\18\Professional\VC\Auxiliary\Build\vcvars64.bat" >nul
cd /d "%~dp0"
rc /nologo /fo app.res app.rc
if errorlevel 1 exit /b 1
cl /nologo /O2 /EHsc /utf-8 /I include webview_host.c app.res /Fe:..\bin\MXDexWebViewHost.exe /Fo:webview_host.obj user32.lib ole32.lib shell32.lib
if errorlevel 1 exit /b 1
echo BUILD OK
