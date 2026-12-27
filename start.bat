@echo off
cd /d "%~dp0"
echo Starting Private VR Cloud Platform at http://127.0.0.1:8800
python server.py --host 127.0.0.1 --port 8800
pause
