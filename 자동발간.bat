@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo  한국정치경제신문 자동 발간  %date% %time%
echo ============================================
py auto_draft.py
echo.
echo 끝났습니다. 초안이 있으면 editor.html 에서 검토하세요.
if "%1"=="" pause
