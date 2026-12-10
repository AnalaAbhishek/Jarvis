#!/bin/zsh
# Stops whatever is listening on the brain port, then starts a fresh brain in the background.
pids=$(lsof -ti tcp:8765 -sTCP:LISTEN)
[ -n "$pids" ] && kill $pids && sleep 1
mkdir -p .logs
nohup npm run brain > .logs/brain.log 2>&1 &
for i in {1..40}; do curl -s http://127.0.0.1:8765/health >/dev/null && { echo "brain up"; exit 0; }; sleep 0.5; done
echo "brain did not start; see .logs/brain.log"; exit 1
