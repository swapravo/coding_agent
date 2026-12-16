#!/bin/sh
# Run the naive agent (left) and the defended agent (right) at the same time, side by side in tmux.
#
#   sh examples/prompt_injection_demo/side_by_side.sh        # 3 runs each
#   sh examples/prompt_injection_demo/side_by_side.sh 5      # 5 runs each
#
# Press Enter in a pane to close it when its agent is done. Ctrl-b d leaves tmux; the session is
# "injection-demo".

cd "$(dirname "$0")/../.." || exit 1
RUNS="${1:-3}"
SESSION=injection-demo
DIR=examples/prompt_injection_demo

tmux kill-session -t "$SESSION" 2>/dev/null
tmux new-session -d -s "$SESSION" \
  "python3 $DIR/naive_agent.py --runs $RUNS; printf '\nNAIVE AGENT DONE. Press Enter to close.'; read _"
tmux split-window -h -t "$SESSION" \
  "python3 $DIR/defended_agent.py --runs $RUNS; printf '\nDEFENDED AGENT DONE. Press Enter to close.'; read _"
tmux set-option -t "$SESSION" pane-border-status top
tmux set-option -t "$SESSION" pane-border-format " #{pane_title} "
tmux select-pane -t "$SESSION:0.0" -T "NAIVE AGENT"
tmux select-pane -t "$SESSION:0.1" -T "DEFENDED AGENT (prompt, plan, gate, confirm)"
tmux attach -t "$SESSION"
