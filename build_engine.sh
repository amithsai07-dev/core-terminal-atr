#!/bin/sh
# Builds engine/exit_engine and runs its self-test. Linux: apt install g++ libboost-dev libssl-dev   Mac: brew install boost openssl@3
cd "$(dirname "$0")/engine" || exit 1
INC=""; LIB=""
if command -v brew >/dev/null 2>&1; then
  B=$(brew --prefix boost 2>/dev/null); O=$(brew --prefix openssl@3 2>/dev/null)
  INC="-I$B/include -I$O/include"; LIB="-L$O/lib"
fi
FAIL=0
for E in exit_engine; do
  [ -f "$E.cpp" ] || continue
  ${CXX:-c++} -O2 -std=c++20 -pthread $INC $E.cpp -o $E $LIB -lssl -lcrypto && ./$E --selftest || { echo "$E build failed. Need a C++20 compiler, Boost >= 1.74 headers and OpenSSL."; FAIL=1; }
done
exit $FAIL
