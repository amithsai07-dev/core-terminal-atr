# Engine

C++20 exit engine for Core Terminal. Started and supervised by `exits.py`.

```bash
../build_engine.sh              # build + self-test
./exit_engine --selftest        # self-test only
```

Requirements: C++20 compiler, Boost ≥ 1.74 headers, OpenSSL.
macOS: `brew install boost openssl@3`. Debian / Ubuntu: `apt install g++ libboost-dev libssl-dev`.

Credentials are read from `BINANCE_TESTNET_API_KEY` / `BINANCE_TESTNET_API_SECRET`.
