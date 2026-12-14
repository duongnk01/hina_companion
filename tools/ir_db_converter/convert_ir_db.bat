@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"

set "SCRIPT_DIR=%~dp0"
set "PY_SCRIPT=%SCRIPT_DIR%ir_db_converter.py"
set "PY_CMD="

where python >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    set "PY_CMD=python"
) else (
    where py >nul 2>nul
    if %ERRORLEVEL% EQU 0 (
        set "PY_CMD=py -3"
    )
)

if "%PY_CMD%"=="" (
    echo [LOI] Khong tim thay Python 3 trong PATH. Vui long cai Python 3.10+ roi thu lai.
    exit /b 1
)

if not "%~1"=="" (
    %PY_CMD% "%PY_SCRIPT%" %*
    exit /b %ERRORLEVEL%
)

:menu
echo.
echo ============================================================
echo   IR Database Converter (Tuya S11+ / HACS Custom Component)
echo ============================================================
echo   1. Tai SmartIR + Convert preset VN -^> result/
echo   2. Tai SmartIR + Flipper-IRDB + Convert preset VN -^> result/
echo   3. Tai SmartIR + Flipper-IRDB + Convert TAT CA hang -^> result/
echo   4. Convert tu thu muc local (sources/) -^> result/
echo   5. Test chuyen doi nhanh 1 ma Broadlink Base64 -^> Tuya b64:
echo   6. Giai ma 1 ma Tuya Base64 (tu S11+) sang mang xung us
echo   0. Thoat
echo ============================================================
set "CHOICE="
set /p "CHOICE=Chon chuc nang [0-6]: "

if "%CHOICE%"=="1" (
    %PY_CMD% "%PY_SCRIPT%" --fetch smartir --preset vn --format tuya
    goto :after_action
)
if "%CHOICE%"=="2" (
    %PY_CMD% "%PY_SCRIPT%" --fetch all --preset vn --format tuya
    goto :after_action
)
if "%CHOICE%"=="3" (
    %PY_CMD% "%PY_SCRIPT%" --fetch all --preset all --format tuya
    goto :after_action
)
if "%CHOICE%"=="4" (
    set "SRC_PATH="
    set /p "SRC_PATH=Nhap duong dan thu muc nguon (Enter de dung sources/ mac dinh): "
    if "%SRC_PATH%"=="" (
        %PY_CMD% "%PY_SCRIPT%" --preset vn --format tuya
    ) else (
        %PY_CMD% "%PY_SCRIPT%" --smartir-dir "%SRC_PATH%" --preset vn --format tuya
    )
    goto :after_action
)
if "%CHOICE%"=="5" (
    set "BL_CODE="
    set /p "BL_CODE=Dan chuoi Broadlink Base64: "
    %PY_CMD% "%PY_SCRIPT%" --convert-broadlink "%BL_CODE%"
    goto :after_action
)
if "%CHOICE%"=="6" (
    set "TY_CODE="
    set /p "TY_CODE=Dan chuoi Tuya Base64 (co hoac khong co b64:): "
    %PY_CMD% "%PY_SCRIPT%" --decode-tuya "%TY_CODE%"
    goto :after_action
)
if "%CHOICE%"=="0" (
    exit /b 0
)

echo Lua chon khong hop le.
goto :menu

:after_action
echo.
if %ERRORLEVEL% NEQ 0 (
    echo [THAT BAI] Ma loi: %ERRORLEVEL%
) else (
    echo [HOAN TAT]
)
pause
goto :menu
