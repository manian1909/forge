#!/bin/sh
# usage: srv.sh LOGNAME extra-args...  (restarts llama-server on :8080 and waits for it)
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='llama-server.exe'\" | Where-Object { \$_.ExecutablePath -like '*local-assistant*' } | ForEach-Object { Stop-Process -Id \$_.ProcessId -Force }" 
sleep 3
name=$1; shift
cd ~/local-assistant
tools/llama.cpp/llama-server.exe -m models/forge3-Q4_K_M.gguf --host 127.0.0.1 --port 8080 -c 8192 --jinja --reasoning-budget 0 -fa on -ctk q8_0 -ctv q8_0 -np 1 "$@" > ~/srv-$name.log 2>&1 &
for i in $(seq 1 80); do curl -s 127.0.0.1:8080/health | grep -q ok && exit 0; sleep 3; done
echo "server did not come up"; tail -5 ~/srv-$name.log; exit 1
