#!/bin/sh
cd "$(dirname "$0")"
[ -d .venv ] || { python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt; }
{ [ -x engine/exit_engine ] && [ ! engine/exit_engine.cpp -nt engine/exit_engine ]; } || ./build_engine.sh || echo 'Exit engine not built (see build_engine.sh). The rest of the terminal still runs.'
.venv/bin/python server.py
