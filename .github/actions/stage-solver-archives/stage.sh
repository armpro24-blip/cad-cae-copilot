set -euo pipefail

base=https://github.com/armpro24-blip/cad-cae-copilot/releases/download/benchmark-assets-1
stage="$(mktemp -d "$RUNNER_TEMP/solver-archives.XXXXXXXX")"
for path in step_handover/window_plate/{A-refined,B-refined,results}.zip transfer_fork/{fork,redistributed,ribbed}.aieng; do
  if [[ ! -e "scripts/bench/agent_ab/$path" ]]; then
    name=${path##*/}
    curl -q --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
      --max-redirs 5 --max-time 120 --max-filesize 30000000 \
      --output "$stage/$name" "$base/$name"
  fi
done
python scripts/restore_solver_archives.py --from-dir "$stage"
