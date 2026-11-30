#!/bin/sh
# Launch the logic gate simulator.
cd "$(dirname "$0")" || exit 1
exec python3 -m logicsim "$@"
