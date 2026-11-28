#!/bin/sh
# A/B: same 40 stress cases through the real Jarvis agent on each server config, plus the speed bench.
cd ~/local-assistant
python -c "from assistant import tasks; p=tasks.worker_pid(); p and tasks.stop_worker(p)"   # worker + its Chrome off: fair RAM
sleep 15
N=40
stopsrv() { powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='llama-server.exe'\" | Where-Object { \$_.ExecutablePath -like '*local-assistant*' } | ForEach-Object { Stop-Process -Id \$_.ProcessId -Force }"; sleep 3; }
mem() { echo "free RAM $(python -c 'import psutil;print(psutil.virtual_memory().available//2**20)') MB, VRAM $(nvidia-smi --query-gpu=memory.used --format=csv,noheader)"; }
echo "### A ollama $(date +%T)"; mem
python -m bench.speed --url http://127.0.0.1:11434/v1 --label "AB2 ollama"
python -m bench.stress --model forge3 --sample $N --tag ab2-ollama --limit 10
ollama stop forge3; while tasklist | grep -qi "ollama.*llama-server\|^llama-server"; do sleep 3; done; sleep 10
run() {  # name, server args
  name=$1; shift
  echo "### $name $(date +%T)"
  sh scripts/srv.sh $name "$@" || { echo "$name did not start"; return; }
  mem
  python -m bench.speed --label "AB2 $name"
  python -m bench.stress --model forge3 --url http://127.0.0.1:8080/v1 --sample $N --tag ab2-$name --limit 10
  stopsrv
}
COMMON="-t 6 -lm none -b 512 -ub 512"
run plain -ngl 22 $COMMON
run draft -ngl 19 $COMMON --spec-type draft-simple -md models/qwen3-0.6b-Q8_0.gguf -ngld 99 --spec-draft-n-max 4 -ctkd q8_0 -ctvd q8_0
run ngram -ngl 22 $COMMON --spec-type ngram-simple --spec-ngram-simple-size-n 4 --spec-ngram-simple-size-m 16
echo "### done $(date +%T)"; mem
python -c "from assistant import tasks; print('worker back', tasks.start_worker())"
