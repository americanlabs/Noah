#!/bin/bash
# Conversation eval and the single-question regression set on this checkout's
# code. Pass a folder holding an older assistant.py to run the regression set
# on it too, for a side-by-side comparison:
#   bash run_all.sh [OLD_CODE_DIR]
cd "$(dirname "$0")" || exit 1
NEW=$(cd ../.. && pwd)
OLD=$1
R=results_$(date +%Y%m%d_%H%M)
mkdir -p "$R"
python3 run_eval.py convo "$NEW" "$R/convo" > "$R/convo.log" 2>&1
python3 run_eval.py single "$NEW" regression_questions.txt "$R/single_new" > "$R/single_new.log" 2>&1
if [ -n "$OLD" ]; then
  python3 run_eval.py single "$OLD" regression_questions.txt "$R/single_old" > "$R/single_old.log" 2>&1
fi
echo "done: $R"
