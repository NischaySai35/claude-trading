# Detached launcher: survives Claude session restarts (see start_day.sh).
$root = Split-Path $PSScriptRoot
Start-Process -FilePath "C:\Program Files\Git\bin\bash.exe" -ArgumentList "-l", "-c", "'cd /d/claude-trading && ./scripts/start_day.sh'" -WindowStyle Hidden -WorkingDirectory $root
