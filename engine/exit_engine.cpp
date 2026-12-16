// ============================================================================
// exit_engine.cpp  -  Core Terminal exit engine
//
// BUILD : g++ -O2 -std=c++20 -pthread exit_engine.cpp -o exit_engine -lssl -lcrypto   (or ../build_engine.sh)
// TEST  : ./exit_engine --selftest
// RUN   : started and supervised by exits.py
// ENV   : BINANCE_TESTNET_API_KEY / BINANCE_TESTNET_API_SECRET
// ============================================================================
#include <boost/asio.hpp>
#include <boost/asio/ssl.hpp>
#include <boost/beast.hpp>
#include <boost/beast/ssl.hpp>
#include <boost/beast/websocket/ssl.hpp>
#include <openssl/evp.h>
#include <openssl/hmac.h>
#include <openssl/ssl.h>

#include <algorithm>
#include <charconv>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <iostream>
#include <map>
#include <memory>
#include <optional>
#include <sstream>
#include <string>
#include <string_view>
#include <thread>
#include <vector>

namespace net = boost::asio;
namespace beast = boost::beast;
namespace http = beast::http;
namespace websocket = beast::websocket;
namespace ssl = net::ssl;
using tcp = net::ip::tcp;
using i64 = long long;
using sv = std::string_view;

// ----------------------------------------------------------------------------- globals / utils
static net::io_context IO;
static ssl::context SSLCTX{ssl::context::tls_client};
static std::string REST_HOST = "testnet.binancefuture.com", WS_HOST = "fstream.binancefuture.com", KEY, SEC;
static i64 TOFF = 0;  // server time - local time (ms)
static std::string EXINFO;
static bool EOF_SEEN = false;

static i64 steady_ms() { return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
static i64 epoch_ms() { return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::system_clock::now().time_since_epoch()).count(); }
static void LOGF(const char* tag, const std::string& m) {
    i64 t = epoch_ms(); time_t s = t / 1000; tm tmv; localtime_r(&s, &tmv); char b[16]; strftime(b, sizeof b, "%H:%M:%S", &tmv);
    std::printf("%s.%03d %-8s %s\n", b, (int)(t % 1000), tag, m.c_str()); std::fflush(stdout);
}
static std::string upper(std::string s) { for (auto& c : s) c = (char)toupper((unsigned char)c); return s; }
static std::string lower(std::string s) { for (auto& c : s) c = (char)tolower((unsigned char)c); return s; }
static net::awaitable<void> sleep_ms(int ms) {
    net::steady_timer t(co_await net::this_coro::executor, std::chrono::milliseconds(ms));
    co_await t.async_wait(net::use_awaitable);
}

// ----------------------------------------------------------------------------- tiny JSON helpers
static bool find_key(sv s, sv key, size_t& pos) {  // finds  "key":  and returns index after the colon
    char k[32]; size_t n = 0; k[n++] = '"'; for (char c : key) k[n++] = c; k[n++] = '"'; k[n++] = ':';
    auto p = s.find(sv(k, n)); if (p == sv::npos) return false; pos = p + n; return true;
}
static double num_at(sv s, size_t& i) {  // parse next number (skips quotes/commas/spaces), advances i
    while (i < s.size() && !(isdigit((unsigned char)s[i]) || s[i] == '-' || s[i] == '.')) ++i;
    double v = 0; auto r = std::from_chars(s.data() + i, s.data() + s.size(), v); i = (size_t)(r.ptr - s.data()); return v;
}
static double get_num(sv s, sv key) { size_t p; if (!find_key(s, key, p)) return 0; return num_at(s, p); }
static std::string get_str(sv s, sv key) {
    size_t p; if (!find_key(s, key, p)) return ""; while (p < s.size() && s[p] == ' ') ++p;
    if (p >= s.size() || s[p] != '"') return ""; ++p; auto e = s.find('"', p); return std::string(s.substr(p, e == sv::npos ? sv::npos : e - p));
}

// ----------------------------------------------------------------------------- symbol rules (integer tick math, no float drift)
struct SymInfo { int pdec = 2, qdec = 3; i64 pscale = 100, qscale = 1000, tickI = 1, stepI = 1; double tick = 0.01, step = 0.001, minQty = 0.001; };
static i64 p10(int d) { i64 r = 1; while (d-- > 0) r *= 10; return r; }
static int dec_of(const std::string& s) {
    auto p = s.find('.'); if (p == std::string::npos) return 0; size_t e = s.size(); while (e > p + 1 && s[e - 1] == '0') --e; return (int)(e - p - 1);
}
static std::string fp(double v, int d) { char b[48]; std::snprintf(b, sizeof b, "%.*f", d, v); return b; }
static std::string fmt_i(i64 v, int dec) {
    bool neg = v < 0; if (neg) v = -v; i64 sc = p10(dec); std::string s = std::to_string(v / sc);
    if (dec > 0) { std::string f = std::to_string(v % sc); s += "." + std::string(dec - f.size(), '0') + f; }
    return (neg ? "-" : "") + s;
}

static bool parse_syminfo(sv ex, const std::string& sym, SymInfo& si) {
    std::string needle = "\"symbol\":\"" + sym + "\""; auto p = ex.find(needle); if (p == sv::npos) return false;
    auto e = ex.find("\"symbol\":\"", p + needle.size()); sv obj = ex.substr(p, e == sv::npos ? sv::npos : e - p);
    auto f = obj.find("\"filters\":["); if (f == sv::npos) return false;
    std::string tickS, stepS, stepM; double minL = 0, minM = 0; bool haveM = false;
    size_t pos = f;
    while (true) {
        auto b = obj.find('{', pos); if (b == sv::npos) break; auto c = obj.find('}', b); if (c == sv::npos) break;
        sv o = obj.substr(b, c - b + 1); std::string ty = get_str(o, "filterType");
        if (ty == "PRICE_FILTER") tickS = get_str(o, "tickSize");
        else if (ty == "LOT_SIZE") { stepS = get_str(o, "stepSize"); minL = get_num(o, "minQty"); }
        else if (ty == "MARKET_LOT_SIZE") { stepM = get_str(o, "stepSize"); minM = get_num(o, "minQty"); haveM = true; }
        pos = c + 1; if (pos < obj.size() && obj[pos] == ']') break;
    }
    if (tickS.empty() || stepS.empty()) return false;
    si.pdec = dec_of(tickS); si.pscale = p10(si.pdec); si.tick = std::strtod(tickS.c_str(), nullptr); si.tickI = std::llround(si.tick * si.pscale);
    double step = std::strtod(stepS.c_str(), nullptr); int qd = dec_of(stepS); si.minQty = minL;
    if (haveM && !stepM.empty()) { step = std::max(step, std::strtod(stepM.c_str(), nullptr)); qd = std::max(qd, dec_of(stepM)); si.minQty = std::max(minL, minM); }
    si.qdec = qd; si.qscale = p10(qd); si.step = step; si.stepI = std::llround(step * si.qscale);
    return si.tickI > 0 && si.stepI > 0;
}


// ----------------------------------------------------------------------------- HTTPS (persistent keep-alive connection)
struct Resp { int status = 0; std::string body; };
static std::string hmac_hex(const std::string& key, const std::string& data) {
    unsigned char md[EVP_MAX_MD_SIZE]; unsigned len = 0;
    HMAC(EVP_sha256(), key.data(), (int)key.size(), (const unsigned char*)data.data(), data.size(), md, &len);
    static const char* H = "0123456789abcdef"; std::string o; for (unsigned i = 0; i < len; ++i) { o += H[md[i] >> 4]; o += H[md[i] & 15]; } return o;
}
static std::string signed_target(const std::string& path, std::string q) {
    if (!q.empty()) q += '&';
    q += "timestamp=" + std::to_string(epoch_ms() + TOFF) + "&recvWindow=5000";
    return path + "?" + q + "&signature=" + hmac_hex(SEC, q);
}
class Https {
public:
    explicit Https(std::string h) : host(std::move(h)) {}
    bool idle() const { return !busy; }
    net::awaitable<Resp> req(http::verb v, std::string target, bool withKey, int readSec = 4) {
        while (busy) co_await sleep_ms(1);
        busy = true; struct Rel { bool& b; ~Rel() { b = false; } } rel{busy};
        for (int a = 0;; ++a) {
            try {
                if (!st) co_await open();
                http::request<http::empty_body> rq{v, target, 11};
                rq.set(http::field::host, host); rq.set(http::field::user_agent, "sl-engine"); rq.set(http::field::connection, "keep-alive");
                if (withKey) rq.set("X-MBX-APIKEY", KEY);
                beast::get_lowest_layer(*st).expires_after(std::chrono::seconds(readSec));
                co_await http::async_write(*st, rq, net::use_awaitable);
                beast::flat_buffer buf; http::response_parser<http::string_body> p; p.body_limit(64u * 1024 * 1024);
                co_await http::async_read(*st, buf, p, net::use_awaitable);
                beast::get_lowest_layer(*st).expires_never();
                auto res = p.release(); bool ka = res.keep_alive();
                Resp o; o.status = (int)res.result_int(); o.body = std::move(res.body());
                if (!ka) st.reset();
                co_return o;
            } catch (const boost::system::system_error& e) {
                st.reset();  // a timeout is NOT retried (the caller re-reads the position); a dead keep-alive socket is retried once
                if (a >= 1 || e.code() == beast::error::timeout) throw;
            } catch (const std::exception&) {
                st.reset();
                if (a >= 1) throw;
            }
        }
    }
private:
    using Stream = beast::ssl_stream<beast::tcp_stream>;
    net::awaitable<void> open() {
        auto ex = co_await net::this_coro::executor; tcp::resolver rs(ex);
        auto r = co_await rs.async_resolve(host, "443", net::use_awaitable);
        auto s = std::make_unique<Stream>(ex, SSLCTX);
        if (!SSL_set_tlsext_host_name(s->native_handle(), host.c_str())) throw std::runtime_error("SNI failed");
        s->set_verify_callback(ssl::host_name_verification(host));
        beast::get_lowest_layer(*s).expires_after(std::chrono::seconds(5));
        co_await beast::get_lowest_layer(*s).async_connect(r, net::use_awaitable);
        beast::get_lowest_layer(*s).socket().set_option(tcp::no_delay(true));
        co_await s->async_handshake(ssl::stream_base::client, net::use_awaitable);
        beast::get_lowest_layer(*s).expires_never();
        st = std::move(s);
    }
    std::string host; std::unique_ptr<Stream> st; bool busy = false;
};

static i64 qty_i(double rem, const SymInfo& si) { i64 qi = (i64)std::floor(rem * si.qscale + 1e-6); return qi - qi % si.stepI; }  // largest valid order size <= rem, in step units

// ----------------------------------------------------------------------------- live price + trigger (pure, unit-tested)
struct Px { double last = 0, bid = 0, ask = 0; i64 lastMs = 0; };
// SL reached?  LONG: traded at / below the level, or the best bid is at / below it.  SHORT: mirror.  Exact level, no cushion.
static bool sl_hit(bool isLong, const Px& p, double sl) {
    if (!(sl > 0)) return false;
    if (isLong) return (p.last > 0 && p.last <= sl) || (p.bid > 0 && p.bid <= sl);
    return (p.last > 0 && p.last >= sl) || (p.ask > 0 && p.ask >= sl);
}
// combined-stream messages: {"stream":"btcusdt@aggTrade","data":{...}} / {"stream":"btcusdt@bookTicker","data":{...}}
static void apply_msg(Px& p, sv m, i64 now) {
    sv head = m.substr(0, 120);
    if (head.find("@aggTrade") != sv::npos) { double v = get_num(m, "p"); if (v > 0) { p.last = v; p.lastMs = now; } }
    else if (head.find("@bookTicker") != sv::npos) { double b = get_num(m, "b"), a = get_num(m, "a"); if (b > 0 && a > 0) { p.bid = b; p.ask = a; p.lastMs = now; } }
}
static void apply_rest_book(Px& p, sv body, i64 now) {  // /ticker/bookTicker?symbol=  ->  {"bidPrice":"..","askPrice":".."}
    double b = get_num(body, "bidPrice"), a = get_num(body, "askPrice");
    if (b > 0 && a > 0) { p.bid = b; p.ask = a; p.lastMs = now; }
}

// price feeds: where the live price comes from (public market data; orders never go there)
struct Feed { std::string wsHost, port, restHost, restPath; };
static std::map<std::string, Feed> FEEDS = {
    {"futures", {"fstream.binance.com", "443", "fapi.binance.com", "/fapi/v1/ticker/bookTicker?symbol="}},
    {"spot", {"stream.binance.com", "9443", "api.binance.com", "/api/v3/ticker/bookTicker?symbol="}},
    {"testnet", {"fstream.binancefuture.com", "443", "", "/fapi/v1/ticker/bookTicker?symbol="}},
};
static void feed_override(const char* env, const char* name) {
    const char* v = std::getenv(env); if (!v || !*v) return;
    std::string s = v, h = s, port = FEEDS[name].port; auto c = s.find(':'); if (c != std::string::npos) { h = s.substr(0, c); port = s.substr(c + 1); }
    FEEDS[name].wsHost = h; FEEDS[name].port = port;
}
static Feed feed_of(const std::string& n) { Feed f = FEEDS.at(n); if (f.restHost.empty()) f.restHost = REST_HOST; return f; }

// ----------------------------------------------------------------------------- venue abstraction (real exchange / fake for self-test)
struct OrdRes { bool ok = false; int code = 0; std::string msg, status; double exec = 0, avg = 0; };
class Venue {
public:
    virtual ~Venue() = default;
    virtual net::awaitable<OrdRes> place_market(const std::string& sym, bool sell, const std::string& qty, const std::string& cid) = 0;  // reduce-only MARKET
    virtual net::awaitable<double> position(const std::string& sym) = 0;  // signed positionAmt
    virtual net::awaitable<void> warm() = 0;
    virtual net::awaitable<void> sync_time() = 0;
};
static double parse_position(sv b) {
    const std::string k = "\"positionAmt\":\""; size_t pos = 0;
    while ((pos = b.find(k, pos)) != sv::npos) { pos += k.size(); double v = 0; std::from_chars(b.data() + pos, b.data() + b.size(), v); if (v != 0) return v; }
    return 0;
}
static int pick_conn(bool busy0, bool busy1) { return !busy0 ? 0 : (!busy1 ? 1 : 0); }  // idle socket first, socket 0 as default
class RealVenue : public Venue {
public:
    explicit RealVenue(const std::string& host) : h(host), h2(host) {}
    Https& conn() { return pick_conn(!h.idle(), !h2.idle()) == 0 ? h : h2; }
    net::awaitable<OrdRes> place_market(const std::string& sym, bool sell, const std::string& qty, const std::string& cid) override {
        std::string q = "symbol=" + sym + "&side=" + (sell ? "SELL" : "BUY") + "&type=MARKET&quantity=" + qty + "&reduceOnly=true&newOrderRespType=RESULT&newClientOrderId=" + cid;
        auto r = co_await conn().req(http::verb::post, signed_target("/fapi/v1/order", q), true, 3);
        OrdRes o;
        if (r.status == 200) { o.ok = true; o.status = get_str(r.body, "status"); o.exec = get_num(r.body, "executedQty"); o.avg = get_num(r.body, "avgPrice"); }
        else { o.code = (int)get_num(r.body, "code"); o.msg = get_str(r.body, "msg"); if (o.code == 0) o.code = -r.status; }
        co_return o;
    }
    net::awaitable<double> position(const std::string& sym) override {
        auto r = co_await conn().req(http::verb::get, signed_target("/fapi/v2/positionRisk", "symbol=" + sym), true);
        if (r.status != 200) throw std::runtime_error("positionRisk " + std::to_string(r.status) + " " + r.body.substr(0, 160));
        co_return parse_position(r.body);
    }
    net::awaitable<void> warm() override {  // ping the two sockets alternately; never when the other one is busy, so one is always free for an order
        Https& w = (turn++ & 1) ? h2 : h; Https& o = (&w == &h) ? h2 : h; if (!w.idle() || !o.idle()) co_return;
        co_await w.req(http::verb::get, "/fapi/v1/ping", false);
    }
    net::awaitable<void> sync_time() override {
        auto r = co_await conn().req(http::verb::get, "/fapi/v1/time", false);
        if (r.status == 200) TOFF = (i64)get_num(r.body, "serverTime") - epoch_ms();
    }
    Https h, h2; unsigned turn = 0;
};

// ----------------------------------------------------------------------------- guard (one armed position per symbol)
using WsT = websocket::stream<beast::ssl_stream<beast::tcp_stream>>;
struct Guard {
    std::string sym, feed = "futures"; bool isLong = true; double sl = 0; SymInfo si; Px px; int staleMs = 1500;
    enum St { Watching, Exiting, Done } st = Watching;
    bool halt = false, firstPx = false; double posQty = 0; WsT* ws = nullptr;
    std::shared_ptr<Venue> vx, va;  // exec venue (orders only) / aux venue (position)
    std::shared_ptr<Https> pub; std::string pubHost;  // public REST for the stale-feed fallback
};
static std::map<std::string, std::shared_ptr<Guard>> G;
static std::map<std::string, SymInfo> SICACHE;
static std::optional<net::executor_work_guard<net::io_context::executor_type>> WORK;

static void maybe_quit() { if (EOF_SEEN && G.empty() && WORK) { LOGF("ENGINE", "stdin closed and nothing armed -> exit"); WORK.reset(); } }
static void finish(const std::shared_ptr<Guard>& g, const std::string& why) {
    g->halt = true; g->st = Guard::Done;
    if (g->ws) { beast::error_code ec; beast::get_lowest_layer(*g->ws).socket().close(ec); }
    auto it = G.find(g->sym); if (it != G.end() && it->second == g) G.erase(it);
    LOGF("DISARMED", g->sym + " (" + why + ")"); maybe_quit();
}

// ----------------------------------------------------------------------------- the exit: reduce-only MARKET, verified against the real position
// reason "SL" (price reached the level) or "TP" (indicator signalled take-profit).  ref = price to report slippage against (0 = none).
static net::awaitable<void> do_exit(std::shared_ptr<Guard> g, std::string reason, double trigPx, double ref) {
    const auto t0 = steady_ms(); const auto& si = g->si; const bool sell = g->isLong; const int pd = si.pdec;
    const std::string pfx = reason == "TP" ? "tpx" : "slx";
    LOGF("TRIGGER", g->sym + (g->isLong ? " LONG " : " SHORT ") + reason + (reason == "SL" ? " level " + fp(g->sl, pd + 2) + (trigPx > 0 ? ", price " + fp(trigPx, pd) : std::string()) : std::string(" signal")) + " -> MARKET exit now");
    auto dust = [&](double q) { return q + 1e-9 < si.minQty || qty_i(q, si) <= 0; };
    double rem = g->posQty, fillQ = 0, fillN = 0; int orders = 0, clk = 0, verifyFail = 0, turns = 0; bool flat = false, giveUp = false, needVerify = dust(rem);
    while (!flat && !giveUp && turns++ < 40 && orders < 10) {
        if (needVerify) {  // truth from the exchange
            double p = 0; bool ok = true;
            try { p = co_await g->vx->position(g->sym); } catch (const std::exception& e) { ok = false; LOGF("WARN", std::string("position read failed: ") + e.what()); }
            if (!ok) { if (++verifyFail >= 5) { giveUp = true; break; } co_await sleep_ms(100); continue; }
            verifyFail = 0; double a = g->isLong ? p : -p;
            if (a < 0) LOGF("WARN", "position is on the opposite side now - not touching it");
            rem = a > 0 ? a : 0; needVerify = false;
            if (dust(rem)) { flat = true; break; }
        }
        std::string qty = fmt_i(qty_i(rem, si), si.qdec), cid = pfx + std::to_string(epoch_ms()) + "n" + std::to_string(orders);
        LOGF("ORDER", std::string("MARKET ") + (sell ? "SELL " : "BUY ") + qty + " reduceOnly (" + reason + ")");
        OrdRes r; bool neterr = false;
        try { r = co_await g->vx->place_market(g->sym, sell, qty, cid); } catch (const std::exception& e) { neterr = true; LOGF("WARN", std::string("order request failed: ") + e.what()); }
        ++orders;
        if (neterr) { needVerify = true; continue; }  // the request may have filled anyway: read the real position
        if (r.ok) {
            LOGF("FILL", r.status + " executed " + fp(r.exec, si.qdec) + " avg " + fp(r.avg, pd));
            if (r.exec > 0) { rem -= r.exec; fillQ += r.exec; fillN += r.exec * r.avg; }
            needVerify = true;                                   // always confirm flat with the exchange
        } else {
            LOGF("ORDERR", "code " + std::to_string(r.code) + " " + r.msg);
            if (r.code == -1021 && clk++ < 3) { try { co_await g->vx->sync_time(); } catch (...) {} continue; }
            needVerify = true; co_await sleep_ms(80);
        }
    }
    if (giveUp && dust(rem) && fillQ > 0) { LOGF("WARN", "could not re-read the position, but our fills cover it: treating as flat"); flat = true; }
    if (flat) {
        double avg = fillQ > 0 ? fillN / fillQ : 0, bps = 0, base = reason == "SL" ? g->sl : ref;
        if (avg > 0 && base > 0) bps = (g->isLong ? (base - avg) : (avg - base)) / base * 1e4;
        std::string vs = base > 0 ? ", vs " + std::string(reason == "SL" ? "stop level " : "candle close ") + fp(base, pd + 2) + " " + fp(bps, 1) + "bps (+ = worse)" : std::string();
        if (fillQ <= 0) LOGF("EXITED", g->sym + " " + reason + " is flat, but no fill was reported to us (closed elsewhere, or the order response was lost) after " + std::to_string(orders) + " order(s)");
        else LOGF("EXITED", g->sym + " " + reason + " flat in " + std::to_string(steady_ms() - t0) + "ms, " + std::to_string(orders) + " order(s), avg " + fp(avg, pd) + vs);
    } else LOGF("ALERT", g->sym + " EXIT NOT CONFIRMED - CHECK POSITION MANUALLY NOW");
    finish(g, flat ? reason + (fillQ > 0 ? " executed" : " position found flat") : "exit failed");
}

static void check_trigger(const std::shared_ptr<Guard>& g) {
    if (g->st != Guard::Watching) return;
    const Px& p = g->px;
    if (!g->firstPx && (p.last > 0 || p.bid > 0)) { g->firstPx = true; LOGF("PRICE", g->sym + " live " + g->feed + " price: last " + fp(p.last, g->si.pdec) + " bid " + fp(p.bid, g->si.pdec) + " ask " + fp(p.ask, g->si.pdec) + ", SL " + fp(g->sl, g->si.pdec + 2)); }
    if (!sl_hit(g->isLong, p, g->sl)) return;
    g->st = Guard::Exiting;
    double px = g->isLong ? ((p.last > 0 && p.last <= g->sl) ? p.last : p.bid) : ((p.last > 0 && p.last >= g->sl) ? p.last : p.ask);
    net::co_spawn(IO, do_exit(g, "SL", px, 0), net::detached);
}

// ----------------------------------------------------------------------------- feed handling
static net::awaitable<void> ws_loop(std::shared_ptr<Guard> g) {
    auto ex = co_await net::this_coro::executor; std::string lc = lower(g->sym);
    std::string target = "/stream?streams=" + lc + "@aggTrade/" + lc + "@bookTicker";
    while (!g->halt) {
        try {
            Feed f = feed_of(g->feed);
            tcp::resolver rs(ex); auto res = co_await rs.async_resolve(f.wsHost, f.port, net::use_awaitable);
            WsT ws(ex, SSLCTX); struct Ref { std::shared_ptr<Guard> g; Ref(std::shared_ptr<Guard> x, WsT* w) : g(std::move(x)) { g->ws = w; } ~Ref() { g->ws = nullptr; } } ref(g, &ws);
            if (!SSL_set_tlsext_host_name(ws.next_layer().native_handle(), f.wsHost.c_str())) throw std::runtime_error("SNI failed");
            ws.next_layer().set_verify_callback(ssl::host_name_verification(f.wsHost));
            beast::get_lowest_layer(ws).expires_after(std::chrono::seconds(8));
            co_await beast::get_lowest_layer(ws).async_connect(res, net::use_awaitable);
            beast::get_lowest_layer(ws).socket().set_option(tcp::no_delay(true));
            co_await ws.next_layer().async_handshake(ssl::stream_base::client, net::use_awaitable);
            beast::get_lowest_layer(ws).expires_never();
            ws.set_option(websocket::stream_base::timeout::suggested(beast::role_type::client));
            co_await ws.async_handshake(f.wsHost + (f.port == "443" ? "" : ":" + f.port), target, net::use_awaitable);
            LOGF("FEED", g->sym + " live price stream connected (" + g->feed + ")");
            beast::flat_buffer buf;
            while (!g->halt) {
                buf.clear(); co_await ws.async_read(buf, net::use_awaitable);
                auto d = buf.data(); apply_msg(g->px, sv(static_cast<const char*>(d.data()), d.size()), steady_ms()); check_trigger(g);
            }
        } catch (const std::exception& e) { if (!g->halt) LOGF("WARN", g->sym + " price feed: " + e.what()); }
        if (!g->halt) co_await sleep_ms(300);
    }
}

static net::awaitable<void> watchdog(std::shared_ptr<Guard> g) {
    i64 lastWarm = steady_ms(), lastPos = steady_ms(), lastSync = steady_ms(); int zero = 0; bool stale = false;
    try { co_await g->vx->warm(); co_await g->vx->warm(); } catch (const std::exception& e) { LOGF("WARN", std::string("exec socket warm-up failed: ") + e.what()); }  // both order sockets open before any trigger
    while (!g->halt) {
        try {
            i64 now = steady_ms();
            if (g->px.lastMs == 0 || now - g->px.lastMs > g->staleMs) {  // price stream silent: poll the public REST book so we are never blind
                if (!stale) { stale = true; LOGF("WARN", g->sym + " price stream silent -> polling REST book"); }
                try {
                    Feed f = feed_of(g->feed);
                    if (!g->pub || g->pubHost != f.restHost) { g->pub = std::make_shared<Https>(f.restHost); g->pubHost = f.restHost; }
                    auto r = co_await g->pub->req(http::verb::get, f.restPath + g->sym, false, 3);
                    if (r.status == 200) { apply_rest_book(g->px, r.body, steady_ms()); check_trigger(g); }
                    else LOGF("WARN", "REST book HTTP " + std::to_string(r.status));
                } catch (const std::exception& e) { LOGF("WARN", std::string("REST book failed: ") + e.what()); }
            } else if (stale) { stale = false; LOGF("FEED", g->sym + " price stream recovered"); }
            if (g->st == Guard::Watching && !g->halt) {
                if (now - lastWarm > 10000) { lastWarm = now; co_await g->vx->warm(); }  // keep the order socket hot
                if (now - lastPos > 1000) {
                    lastPos = now; double p = co_await g->va->position(g->sym); double a = g->isLong ? p : -p;
                    if (g->st == Guard::Watching) {
                        if (a < 0) { finish(g, "position flipped to opposite side"); break; }
                        if (a == 0) { if (++zero >= 2) { finish(g, "position closed elsewhere"); break; } }
                        else { zero = 0; if (std::fabs(a - g->posQty) > 1e-12) { LOGF("POS", g->sym + " size " + fp(g->posQty, g->si.qdec) + " -> " + fp(a, g->si.qdec)); g->posQty = a; } }
                    }
                }
            }
            if (now - lastSync > 300000) { lastSync = now; co_await g->va->sync_time(); }
        } catch (const std::exception& e) { LOGF("WARN", g->sym + " watchdog: " + e.what()); }
        co_await sleep_ms(stale ? 200 : 250);
    }
}

// ----------------------------------------------------------------------------- commands
static net::awaitable<void> do_arm(std::vector<std::string> t) {
    try {
        if (t.size() < 4) { LOGF("ERROR", "usage: ARM <SYM> <LONG|SHORT> <slPrice> [feed=futures|spot|testnet] [stale=1500]"); co_return; }
        std::string sym = upper(t[1]), sd = upper(t[2]), feed = "futures"; bool isLong; int stale = 1500;
        if (sd == "LONG" || sd == "BUY") isLong = true; else if (sd == "SHORT" || sd == "SELL") isLong = false; else { LOGF("ERROR", "side must be LONG or SHORT"); co_return; }
        double sl = std::stod(t[3]);
        for (size_t i = 4; i < t.size(); ++i) {
            auto e = t[i].find('='); if (e == std::string::npos) continue; std::string k = lower(t[i].substr(0, e)), v = t[i].substr(e + 1);
            if (k == "feed") feed = lower(v); else if (k == "stale") stale = std::max(200, std::stoi(v));
        }
        if (!FEEDS.count(feed)) { LOGF("ERROR", "feed must be futures, spot or testnet"); co_return; }
        if (!(sl > 0) || !std::isfinite(sl)) { LOGF("ERROR", "invalid SL price"); co_return; }
        SymInfo si; auto ci = SICACHE.find(sym);
        if (ci != SICACHE.end()) si = ci->second; else if (parse_syminfo(EXINFO, sym, si)) SICACHE[sym] = si; else { LOGF("ERROR", sym + " not found in exchangeInfo"); co_return; }
        auto it = G.find(sym);
        if (it != G.end()) {
            auto g = it->second; if (g->st != Guard::Watching) { LOGF("ERROR", sym + " is exiting right now, ARM ignored"); co_return; }
            bool fchg = g->feed != feed; g->isLong = isLong; g->sl = sl; g->staleMs = stale; g->firstPx = false;
            if (fchg) { g->feed = feed; g->px = Px{}; if (g->ws) { beast::error_code ec; beast::get_lowest_layer(*g->ws).socket().close(ec); } }  // the stream loop reconnects to the new feed
            LOGF("REARMED", sym + (isLong ? " LONG" : " SHORT") + " sl " + fp(sl, si.pdec + 2) + " feed " + feed); co_return;
        }
        auto g = std::make_shared<Guard>(); g->sym = sym; g->isLong = isLong; g->sl = sl; g->si = si; g->feed = feed; g->staleMs = stale;
        g->vx = std::make_shared<RealVenue>(REST_HOST); g->va = std::make_shared<RealVenue>(REST_HOST);
        G[sym] = g;
        LOGF("ARMED", sym + (isLong ? " LONG" : " SHORT") + " sl " + fp(sl, si.pdec + 2) + " feed " + feed + " - engine-side only, nothing placed on Binance");
        net::co_spawn(IO, ws_loop(g), net::detached);  // price stream starts first, the position check runs in parallel
        double p = 0; bool ok = true;
        try { p = co_await g->va->position(sym); } catch (const std::exception& e) { ok = false; LOGF("WARN", std::string("could not read position yet (stays armed): ") + e.what()); }
        if (ok) {
            double a = isLong ? p : -p;
            if (a < 0) { LOGF("ERROR", "open position is on the OPPOSITE side of this ARM"); finish(g, "side mismatch"); co_return; }
            if (a == 0) LOGF("WARN", sym + " no open position yet; will disarm if still flat in ~2s");
            g->posQty = a; if (a > 0) LOGF("POS", sym + " size " + fp(a, si.qdec));
        }
        net::co_spawn(IO, watchdog(g), net::detached);
    } catch (const std::exception& e) { LOGF("ERROR", std::string("ARM failed: ") + e.what()); }
}
static void signal_exit(const std::vector<std::string>& t, const std::string& reason) {
    if (t.size() < 2) { LOGF("ERROR", reason + " needs a symbol"); return; }
    auto it = G.find(upper(t[1])); if (it == G.end()) { LOGF("ERROR", "not armed: " + t[1]); return; }
    auto g = it->second; if (g->st != Guard::Watching) { LOGF("WARN", g->sym + " is already exiting, " + reason + " signal ignored"); return; }
    double ref = 0; for (size_t i = 2; i < t.size(); ++i) if (lower(t[i]).rfind("ref=", 0) == 0) { try { ref = std::stod(t[i].substr(4)); } catch (...) {} }
    g->st = Guard::Exiting; net::co_spawn(IO, do_exit(g, reason, 0, ref), net::detached);
}
static void handle_cmd(const std::string& line) {
    std::istringstream is(line); std::vector<std::string> t; std::string w; while (is >> w) t.push_back(w);
    if (t.empty()) return; std::string c = upper(t[0]);
    if (c == "ARM") net::co_spawn(IO, do_arm(t), net::detached);
    else if (c == "TP") signal_exit(t, "TP");
    else if (c == "SL") signal_exit(t, "SL");
    else if (c == "DISARM" && t.size() > 1) {
        auto it = G.find(upper(t[1])); if (it == G.end()) LOGF("ERROR", "not armed: " + t[1]);
        else if (it->second->st != Guard::Watching) LOGF("ERROR", "exit in progress, cannot disarm");
        else finish(it->second, "manual");
    } else if (c == "STATUS") {
        if (G.empty()) LOGF("STATUS", "nothing armed");
        for (auto& [s, g] : G) {
            const Px& p = g->px;
            LOGF("STATUS", s + (g->isLong ? " LONG " : " SHORT ") + (g->st == Guard::Watching ? "WATCHING" : "EXITING") + " sl " + fp(g->sl, g->si.pdec + 2) + " last " + fp(p.last, g->si.pdec) + " bid " + fp(p.bid, g->si.pdec) + " ask " + fp(p.ask, g->si.pdec) + " qty " + fp(g->posQty, g->si.qdec) + " feed " + g->feed + " priceAge " + (p.lastMs ? std::to_string(steady_ms() - p.lastMs) + "ms" : "n/a"));
        }
    } else if (c == "QUIT") {
        bool force = t.size() > 1 && upper(t[1]) == "FORCE";
        if (!G.empty() && !force) LOGF("ERROR", "positions are armed - refusing to quit (QUIT FORCE to override, they would be UNPROTECTED)");
        else { WORK.reset(); IO.stop(); }
    } else LOGF("ERROR", "unknown command: " + line);
}

// ----------------------------------------------------------------------------- self-test (no network)
#define CHECK(c) do { ++T_N; if (!(c)) { ++T_F; std::printf("  FAIL line %d: %s\n", __LINE__, #c); } } while (0)
static int T_N = 0, T_F = 0;
struct FakeVenue : Venue {
    double pos = 0; int calls = 0; std::vector<std::string> cids, qtys; std::vector<bool> sells; bool dropOnce = false, strict = true; double fill[8] = {1, 1, 1, 1, 1, 1, 1, 1}; int delayMs = 0, rejectAll = 0;
    net::awaitable<OrdRes> place_market(const std::string&, bool sell, const std::string& qty, const std::string& cid) override {
        int n = calls++; cids.push_back(cid); qtys.push_back(qty); sells.push_back(sell); if (delayMs) co_await sleep_ms(delayMs);
        double q = std::strtod(qty.c_str(), nullptr), f = fill[std::min(n, 7)], ex = std::min(std::fabs(pos), q * f);
        if (dropOnce && n == 0) { pos += pos < 0 ? ex : -ex; throw std::runtime_error("net drop (but the order DID fill)"); }
        OrdRes o;
        if (rejectAll) { o.code = rejectAll; o.msg = "rejected"; co_return o; }
        if (std::fabs(pos) < 1e-12 || (strict && q > std::fabs(pos) + 1e-12)) { o.code = -2022; o.msg = "ReduceOnly Order is rejected"; co_return o; }
        pos += pos < 0 ? ex : -ex; o.ok = true; o.exec = ex; o.avg = 99.5; o.status = ex >= q ? "FILLED" : "PARTIALLY"; co_return o;
    }
    net::awaitable<double> position(const std::string&) override { co_return pos; }
    net::awaitable<void> warm() override { co_return; }
    net::awaitable<void> sync_time() override { co_return; }
};
static std::shared_ptr<Guard> mk_guard(std::shared_ptr<FakeVenue> v, bool isLong, double qty, const std::string& sym = "TESTUSDT") {
    auto g = std::make_shared<Guard>(); g->sym = sym; g->isLong = isLong; g->sl = 100; g->posQty = qty; g->vx = v; g->va = v;
    g->si.pdec = 2; g->si.pscale = 100; g->si.tickI = 1; g->si.tick = 0.01; g->si.qdec = 3; g->si.qscale = 1000; g->si.stepI = 1; g->si.minQty = 0.001; G[sym] = g; return g;
}
static net::awaitable<void> exit_tests() {
    { auto v = std::make_shared<FakeVenue>(); v->pos = 2; auto g = mk_guard(v, true, 2); co_await do_exit(g, "SL", 99.9, 0);          // stop: one MARKET sell, tagged slx
      CHECK(v->pos == 0); CHECK(v->calls == 1); CHECK(v->cids[0].rfind("slx", 0) == 0); CHECK(v->sells[0] == true); CHECK(v->qtys[0] == "2.000"); CHECK(G.count("TESTUSDT") == 0); CHECK(g->st == Guard::Done); }
    { auto v = std::make_shared<FakeVenue>(); v->pos = 2; auto g = mk_guard(v, true, 2); co_await do_exit(g, "TP", 0, 101.0);          // take-profit: tagged tpx
      CHECK(v->pos == 0); CHECK(v->calls == 1); CHECK(v->cids[0].rfind("tpx", 0) == 0); }
    { auto v = std::make_shared<FakeVenue>(); v->pos = -2; auto g = mk_guard(v, false, 2); co_await do_exit(g, "SL", 100.1, 0);       // short exits with a BUY
      CHECK(v->pos == 0); CHECK(v->calls == 1); CHECK(v->sells[0] == false); }
    { auto v = std::make_shared<FakeVenue>(); v->pos = 2; v->fill[0] = 0.5; v->fill[1] = 0.5; auto g = mk_guard(v, true, 2); co_await do_exit(g, "SL", 99.9, 0);  // partial fills: remainder re-read and sold
      CHECK(v->pos == 0); CHECK(v->calls == 3); CHECK(v->qtys[1] == "1.000"); CHECK(v->qtys[2] == "0.500"); }
    { auto v = std::make_shared<FakeVenue>(); v->pos = 2; v->dropOnce = true; auto g = mk_guard(v, true, 2); co_await do_exit(g, "SL", 99.9, 0);   // response lost after the fill: no second order
      CHECK(v->pos == 0); CHECK(v->calls == 1); }
    { auto v = std::make_shared<FakeVenue>(); v->pos = 0; auto g = mk_guard(v, true, 2); co_await do_exit(g, "TP", 0, 0);              // closed elsewhere, stale cache: rejected once, verified flat, stops
      CHECK(v->pos == 0); CHECK(v->calls == 1); CHECK(G.count("TESTUSDT") == 0); }
    { auto v = std::make_shared<FakeVenue>(); v->pos = 1; auto g = mk_guard(v, true, 2); co_await do_exit(g, "SL", 99.9, 0);             // cache larger than the real position: reject, re-read, sell the real size
      CHECK(v->pos == 0); CHECK(v->calls == 2); CHECK(v->qtys[1] == "1.000"); }
    { auto v = std::make_shared<FakeVenue>(); v->pos = 2; auto g = mk_guard(v, true, 0); co_await do_exit(g, "TP", 0, 0);                // size not known yet: read it first, then one order
      CHECK(v->pos == 0); CHECK(v->calls == 1); CHECK(v->qtys[0] == "2.000"); }
    { auto v = std::make_shared<FakeVenue>(); v->pos = 2; v->rejectAll = -4003; auto g = mk_guard(v, true, 2); co_await do_exit(g, "SL", 99.9, 0);   // exchange keeps refusing: bounded retries, then ALERT, never an endless loop
      CHECK(v->pos == 2); CHECK(v->calls == 10); CHECK(G.count("TESTUSDT") == 0); }
    // trigger -> exit through check_trigger
    { auto v = std::make_shared<FakeVenue>(); v->pos = 2; auto g = mk_guard(v, true, 2); g->sl = 100.0;
      g->px.last = 100.5; g->px.bid = 100.4; g->px.ask = 100.6; check_trigger(g); CHECK(g->st == Guard::Watching);      // above the stop: nothing
      g->px.last = 100.0; check_trigger(g); CHECK(g->st != Guard::Watching); co_await sleep_ms(50); CHECK(v->pos == 0 && v->calls == 1 && v->cids[0].rfind("slx", 0) == 0); }
    { auto v = std::make_shared<FakeVenue>(); v->pos = -2; auto g = mk_guard(v, false, 2); g->sl = 100.0;
      g->px.last = 99.5; g->px.bid = 99.4; g->px.ask = 99.6; check_trigger(g); CHECK(g->st == Guard::Watching);
      g->px.ask = 100.0; check_trigger(g); CHECK(g->st != Guard::Watching); co_await sleep_ms(50); CHECK(v->pos == 0 && v->sells[0] == false); }
    { auto v = std::make_shared<FakeVenue>(); v->pos = 2; auto g = mk_guard(v, true, 2); g->sl = 100.0; g->px.last = 99.0; check_trigger(g); check_trigger(g); check_trigger(g);   // fires once only
      co_await sleep_ms(50); CHECK(v->calls == 1); }
    // TP / SL commands through the real command parser
    { auto v = std::make_shared<FakeVenue>(); v->pos = 2; auto g = mk_guard(v, true, 2); handle_cmd("TP testusdt ref=101.5"); co_await sleep_ms(50);
      CHECK(v->pos == 0 && v->calls == 1 && v->cids[0].rfind("tpx", 0) == 0); handle_cmd("TP TESTUSDT"); }                // second TP: not armed any more, harmless
    { auto v = std::make_shared<FakeVenue>(); v->pos = 2; v->delayMs = 80; auto g = mk_guard(v, true, 2); handle_cmd("TP TESTUSDT"); handle_cmd("SL TESTUSDT"); handle_cmd("TP TESTUSDT"); co_await sleep_ms(250);   // TP and SL at once: one exit
      CHECK(v->calls == 1 && v->pos == 0); }
}
static int selftest() {
    const char* ex = R"({"symbols":[{"symbol":"ETHUSDT","filters":[{"filterType":"PRICE_FILTER","tickSize":"0.01"}]},{"symbol":"BTCUSDT","pair":"BTCUSDT","filters":[{"minPrice":"556.80","maxPrice":"4529764","filterType":"PRICE_FILTER","tickSize":"0.10"},{"filterType":"LOT_SIZE","maxQty":"1000","minQty":"0.001","stepSize":"0.001"},{"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001","maxQty":"120"}],"orderTypes":["LIMIT"]}]})";
    SymInfo si; CHECK(parse_syminfo(ex, "BTCUSDT", si)); CHECK(si.pdec == 1 && si.tickI == 1 && si.qdec == 3 && si.stepI == 1 && si.minQty == 0.001); CHECK(!parse_syminfo(ex, "XRPUSDT", si));
    // trigger: exactly at the level counts, one tick away does not
    Px p; p.last = 100.01; p.bid = 100.0; p.ask = 100.02;
    CHECK(sl_hit(true, p, 100.0));                                   // long: bid is AT the level
    p.bid = 100.01; CHECK(!sl_hit(true, p, 100.0)); p.last = 100.0; CHECK(sl_hit(true, p, 100.0)); p.last = 99.99; CHECK(sl_hit(true, p, 100.0));
    Px s; s.last = 99.99; s.bid = 99.98; s.ask = 100.0; CHECK(sl_hit(false, s, 100.0)); s.ask = 99.99; CHECK(!sl_hit(false, s, 100.0)); s.last = 100.0; CHECK(sl_hit(false, s, 100.0));
    CHECK(!sl_hit(true, Px{}, 100.0)); CHECK(!sl_hit(false, Px{}, 100.0)); CHECK(!sl_hit(true, p, 0));   // no price yet / no level: never fires
    CHECK(sl_hit(true, Px{0, 99.0, 99.1, 0}, 99.0) && !sl_hit(true, Px{0, 99.1, 99.2, 0}, 99.0));         // book only (no trade yet)
    // feed parsing: futures + spot combined streams, REST fallback
    Px f; apply_msg(f, R"({"stream":"btcusdt@aggTrade","data":{"e":"aggTrade","E":1,"a":26129,"s":"BTCUSDT","p":"64000.25","q":"0.001","f":100,"l":105,"T":1,"m":true}})", 5);
    CHECK(f.last == 64000.25 && f.lastMs == 5 && f.bid == 0);
    apply_msg(f, R"({"stream":"btcusdt@bookTicker","data":{"e":"bookTicker","u":1,"s":"BTCUSDT","b":"64000.10","B":"2.3","a":"64000.20","A":"1.1","T":1,"E":1}})", 6);
    CHECK(f.bid == 64000.10 && f.ask == 64000.20 && f.last == 64000.25 && f.lastMs == 6);
    apply_msg(f, R"({"stream":"ethusdt@bookTicker","data":{"u":400900217,"s":"ETHUSDT","b":"3000.50","B":"3","a":"3000.60","A":"4"}})", 7); CHECK(f.bid == 3000.50 && f.ask == 3000.60);   // spot layout
    apply_msg(f, R"({"stream":"ethusdt@depth5","data":{"b":[["1","2"]]}})", 8); CHECK(f.bid == 3000.50 && f.lastMs == 7);                                                       // unknown stream ignored
    Px r; apply_rest_book(r, R"({"symbol":"BTCUSDT","bidPrice":"64000.10","bidQty":"2.3","askPrice":"64000.20","askQty":"1.1","time":1})", 9); CHECK(r.bid == 64000.10 && r.ask == 64000.20 && r.lastMs == 9);
    apply_rest_book(r, R"({"code":-1121,"msg":"Invalid symbol."})", 10); CHECK(r.lastMs == 9);
    CHECK(parse_position(R"([{"symbol":"X","positionAmt":"-0.002","entryPrice":"1"}])") == -0.002); CHECK(parse_position(R"([{"positionAmt":"0.000"}])") == 0);
    CHECK(fmt_i(5, 3) == "0.005" && fmt_i(12345, 2) == "123.45");
    CHECK(pick_conn(false, false) == 0 && pick_conn(true, false) == 1 && pick_conn(false, true) == 0 && pick_conn(true, true) == 0);
    SymInfo s2; s2.pdec = 2; s2.pscale = 100; s2.tickI = 1; s2.tick = 0.01; s2.qdec = 3; s2.qscale = 1000; s2.stepI = 1; s2.minQty = 0.001;
    CHECK(qty_i(2.0, s2) == 2000 && qty_i(0.0004, s2) == 0); { SymInfo s3 = s2; s3.stepI = 10; CHECK(qty_i(1.2345, s3) == 1230); }   // step 0.010: 1.2345 -> 1.230
    CHECK(FEEDS.at("futures").wsHost == "fstream.binance.com" && FEEDS.at("spot").port == "9443" && feed_of("testnet").restHost == REST_HOST);
    // exits against a fake exchange
    IO.restart(); net::co_spawn(IO, exit_tests(), net::detached); IO.run();
    std::printf("selftest: %d checks, %d failed\n", T_N, T_F); return T_F ? 1 : 0;
}

// ----------------------------------------------------------------------------- main
static std::string strip_scheme(std::string h) { auto p = h.find("://"); if (p != std::string::npos) h = h.substr(p + 3); while (!h.empty() && h.back() == '/') h.pop_back(); return h; }
int main(int argc, char** argv) {
    std::signal(SIGPIPE, SIG_IGN);  // a write to a dropped socket must raise an error, never kill the engine silently
    if (argc > 1 && std::string(argv[1]) == "--selftest") return selftest();
    if (const char* e = std::getenv("SL_REST_HOST")) REST_HOST = strip_scheme(e);
    feed_override("PX_WS_FUTURES", "futures"); feed_override("PX_WS_SPOT", "spot"); feed_override("PX_WS_TESTNET", "testnet");
    auto env = [](const char* a, const char* b) { const char* v = std::getenv(a); if (!v || !*v) v = std::getenv(b); return std::string(v ? v : ""); };
    KEY = env("BINANCE_TESTNET_API_KEY", "BINANCE_API_KEY"); SEC = env("BINANCE_TESTNET_API_SECRET", "BINANCE_API_SECRET");
    // ORDERS only ever go to a testnet / demo host. (The public price feeds are read-only market data.)
    auto isTest = [](const std::string& h) { return h.find("testnet") != std::string::npos || h.find("demo") != std::string::npos || h.find("binancefuture.com") != std::string::npos; };
    if (!isTest(REST_HOST) && !std::getenv("SL_ALLOW_MAINNET")) { std::fprintf(stderr, "Refusing mainnet order host (%s). Set SL_ALLOW_MAINNET=1 to allow.\n", REST_HOST.c_str()); return 2; }
    if (KEY.empty() || SEC.empty()) { std::fprintf(stderr, "API key/secret missing in environment\n"); return 2; }
    SSLCTX.set_default_verify_paths(); SSLCTX.set_verify_mode(ssl::verify_peer);
    WORK.emplace(net::make_work_guard(IO));
    net::co_spawn(IO, []() -> net::awaitable<void> {
        try {
            RealVenue v(REST_HOST);
            // exchangeInfo is ~1 MB: the old 4 s read limit failed on a slow link and the engine exited (FATAL), so it never became READY and nothing could be armed.
            // Now: 30 s per attempt, up to 6 attempts, the engine stays up meanwhile (ARM commands wait in the stdin pipe).
            for (int a = 1;; ++a) {
                bool again = false;                                            // (co_await is not allowed inside a catch block: wait after it)
                try {
                    co_await v.sync_time();
                    auto r = co_await v.h.req(http::verb::get, "/fapi/v1/exchangeInfo", false, 30);
                    if (r.status != 200) throw std::runtime_error("exchangeInfo HTTP " + std::to_string(r.status));
                    EXINFO = std::move(r.body);
                } catch (const std::exception& e) {
                    if (a >= 6) throw;
                    LOGF("WARN", std::string("startup attempt ") + std::to_string(a) + " failed (" + e.what() + "), retrying");
                    again = true;
                }
                if (!again) break;
                co_await sleep_ms(2000);
            }
            LOGF("READY", "orders " + REST_HOST + ", price feeds: futures " + FEEDS["futures"].wsHost + ", spot " + FEEDS["spot"].wsHost + ":" + FEEDS["spot"].port + ", clock offset " + std::to_string(TOFF) + "ms; send ARM commands on stdin");
            std::thread([] {
                std::string l; while (std::getline(std::cin, l)) net::post(IO, [l] { handle_cmd(l); });
                net::post(IO, [] { EOF_SEEN = true; maybe_quit(); });
            }).detach();
        } catch (const std::exception& e) { LOGF("FATAL", std::string("init failed: ") + e.what()); std::exit(1); }
    }, net::detached);
    IO.run(); return 0;
}
