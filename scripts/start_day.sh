#!/usr/bin/env bash
# Start the trading day (paper): recorder loop, minute brain, seconds brain, dashboard, health
# monitor. Launched via scripts/start_day.ps1 so the processes are DETACHED from Claude's
# console: on 2 Dec 11:03 a Claude session restart killed everything started with nohup.
# Each piece is skipped if it is already running (safe to re-run).
cd "$(dirname "$0")/.." || exit 1
D=$(date +%F)
running() { powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { \$_.CommandLine -match '$1' -and \$_.CommandLine -notmatch 'CimInstance' } | Measure-Object | Select-Object -ExpandProperty Count" | tr -d '\r'; }

if [ "$(running 'kq.exe.? record')" = "0" ]; then
  (until [ "$(date +%H%M)" -ge 1531 ]; do uv run --no-sync kq record >> "logs/record_$D.log" 2>&1
     echo "[loop] recorder exited $(date +%T), restarting" >> "logs/record_$D.log"; sleep 5; done) &
fi
[ "$(running 'personas minute')" = "0" ] && uv run --no-sync kq lab --personas minute >> "logs/minute_$D.log" 2>&1 &
[ "$(running 'kq.exe.? stream')" = "0" ] && KQ_SCALP=1 uv run --no-sync kq stream --paper >> "logs/stream_$D.log" 2>&1 &
[ "$(running 'streamlit')" = "0" ] && uv run --no-sync streamlit run apps/dashboard.py --server.headless true >> "logs/dash_$D.log" 2>&1 &
[ "$(running 'kitequant.healthmon')" = "0" ] && uv run --no-sync python -u -m kitequant.healthmon >> "logs/health_$D.log" 2>&1 &
wait
