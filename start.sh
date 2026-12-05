#!/bin/sh
# Start GoTani on macOS / Linux: ./start.sh
cd "$(dirname "$0")" || exit 1
for py in python3.14 python3.13 python3.12 python3 python; do
    if command -v "$py" >/dev/null 2>&1 &&
       "$py" -c "import sys; sys.exit(sys.version_info[:2] < (3, 12))" 2>/dev/null; then
        exec "$py" start.py "$@"
    fi
done
echo "Python 3.12 or newer was not found. Install it from https://www.python.org/downloads/"
exit 1
