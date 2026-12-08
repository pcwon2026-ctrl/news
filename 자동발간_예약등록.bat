@echo off
chcp 65001 >nul
rem 매일 새벽 6시에 자동발간.bat 을 돌리는 예약 작업 등록 (한 번만 실행)
schtasks /Create /F /SC DAILY /ST 06:00 /TN "한국정치경제신문 자동발간" /TR "\"%~dp0자동발간.bat\" auto"
if %errorlevel%==0 (echo [OK] 매일 06:00 자동 발간이 예약되었습니다.) else (echo [X] 등록 실패 - 이 파일을 우클릭해 관리자 권한으로 실행해 보세요.)
pause
