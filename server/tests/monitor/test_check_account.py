"""Offline-only protocol and fail-closed tests for the binding/start preflight."""

import hashlib
import hmac
import io
import json
import ssl
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPResponse
from unittest.mock import Mock, patch

if __package__:
    from . import check_account as check
else:
    import check_account as check


NOW = 1770736694138
KEY, SECRET = "K" * 64, "S" * 64
TIME = "/fapi/v1/time"
FLAGS = "/sapi/v1/account/apiRestrictions"
MARKET = "/fapi/v1/exchangeInfo"
CONFIG = "/fapi/v1/accountConfig"
SYMBOL_CONFIG = "/fapi/v1/symbolConfig"
POSITIONS = "/fapi/v3/positionRisk"
ORDERS = "/fapi/v1/openOrders"
ALGOS = "/fapi/v1/openAlgoOrders"
BALANCE = "/fapi/v3/balance"


def fixtures():
    return {
        TIME: {"serverTime": NOW + 40},
        FLAGS: {"ipRestrict": True, "enableFutures": True, "enableReading": True,
                "enableWithdrawals": False, "enableInternalTransfer": False,
                "permitsUniversalTransfer": False, "enableFixReadOnly": True,
                "enableMargin": False, "enableSpotAndMarginTrading": False,
                "createTime": NOW - 10_000},
        MARKET: {"symbols": [{"symbol": "OTHERUSDT"},
                             {"symbol": "ZHIPUUSDT", "quoteAsset": "USDT",
                              "marginAsset": "USDT", "status": "TRADING",
                              "contractType": "TRADIFI_PERPETUAL",
                              "underlyingType": "HK_EQUITY",
                              "orderTypes": ["MARKET", "STOP_MARKET"]}]},
        CONFIG: {"canTrade": True, "dualSidePosition": True,
                 "multiAssetsMargin": False, "canWithdraw": True},
        SYMBOL_CONFIG: [{"symbol": "ZHIPUUSDT", "marginType":"ISOLATED", "isAutoAddMargin":"false"}],
        POSITIONS: [{"symbol": "ZHIPUUSDT", "positionAmt": "-0.000", "positionSide": "SHORT"}],
        ORDERS: [],
        ALGOS: [],
        BALANCE: [{"asset": "USDC", "balance": "1", "availableBalance": "1"},
                  {"asset": "USDT", "balance": "99.00", "availableBalance": "19.21000000"}],
    }


class OfflineTest(unittest.TestCase):
    def setUp(self):
        self.data = fixtures()
        self.status = {}
        self.calls = []
        self.connections = []
        self.start_patch("socket.getaddrinfo", side_effect=AssertionError("offline tests only"))
        self.start_patch("http.client.HTTPSConnection", side_effect=self.connect)
        self.start_patch("time.time_ns", return_value=NOW * 1_000_000)

    def start_patch(self, name, **kwargs):
        patcher = patch(name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def connect(self, host, timeout, context):
        connection = Mock()
        self.connections.append((connection, timeout, context))

        def request(method, target, headers):
            self.calls.append((host, method, target, headers))

        def reply():
            path = self.calls[-1][2].split("?")[0]
            item = self.data[path]
            if isinstance(item, Exception):
                raise item
            raw = item if isinstance(item, bytes) else json.dumps(item).encode()
            code = self.status.get(path, 200)
            header = f"HTTP/1.1 {code} Test\r\nContent-Length: {len(raw)}\r\n\r\n"
            sock = Mock()
            sock.makefile.return_value = io.BytesIO(header.encode() + raw)
            response = HTTPResponse(sock)
            response.begin()
            return response

        connection.request.side_effect = request
        connection.getresponse.side_effect = reply
        return connection

    def expect(self, result, balance="0"):
        self.assertEqual(check.validate(KEY, SECRET, strategy="zhipu"), (result, balance))

    def test_get_only_exact_hosts_hmac_and_symbol_scoped_paths(self):
        self.expect("ok", "19.21")
        self.assertEqual(len(self.connections), 2)
        for connection, timeout, context in self.connections:
            self.assertTrue(0 < timeout <= 3)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
            connection.close.assert_called_once()
            connection.set_debuglevel.assert_called_once_with(0)
        self.assertEqual([c[2].split("?")[0] for c in self.calls], list(self.data))
        for host, method, target, headers in self.calls:
            path, _, query = target.partition("?")
            self.assertEqual(host, "api.binance.com" if path == FLAGS else "fapi.binance.com")
            self.assertEqual(method, "GET")
            self.assertNotIn(SECRET, repr(headers))
            if path in (TIME, MARKET):
                self.assertEqual(headers, {"Accept": "application/json"})
                self.assertFalse(query)
            else:
                unsigned = f"recvWindow=5000&timestamp={NOW + 40}"
                if path in (SYMBOL_CONFIG, POSITIONS, ORDERS, ALGOS):
                    unsigned = "symbol=ZHIPUUSDT&" + unsigned
                digest = hmac.new(SECRET.encode(), unsigned.encode(), hashlib.sha256).hexdigest()
                self.assertEqual(query, unsigned + "&signature=" + digest)
                self.assertEqual(headers["X-MBX-APIKEY"], KEY)

    def test_bad_input_never_sent(self):
        for value in ("", None, 1, b"a" * 16, "a" * 15, "a" * 81, KEY + "\n", SECRET + "ß"):
            for pair in [(value, SECRET), (KEY, value)]:
                self.assertEqual(check.validate(*pair), ("invalid_key", "0"))
        self.assertEqual(self.calls, [])

    def test_mandatory_permissions(self):
        for name, error in (("ipRestrict", "unsafe_key"), ("enableWithdrawals", "unsafe_key"),
                            ("enableInternalTransfer", "unsafe_key"),
                            ("permitsUniversalTransfer", "unsafe_key"),
                            ("enableReading", "invalid_key"), ("enableFutures", "no_futures")):
            expected = fixtures()[FLAGS][name]
            for value in (not expected, int(expected), str(expected), None):
                with self.subTest(name=name, value=value):
                    self.data = fixtures()
                    if value is None:
                        del self.data[FLAGS][name]
                    else:
                        self.data[FLAGS][name] = value
                    self.expect(error)
                    self.assertEqual(self.calls[-1][2].split("?")[0], FLAGS)

    def test_other_write_scopes(self):
        for name in ("enableMargin", "enableSpotAndMarginTrading", "enableVanillaOptions",
                     "enablePortfolioMarginTrading", "enableFixApiTrade", "futureTransfer"):
            self.data = fixtures()
            self.data[FLAGS][name] = True
            self.expect("unsafe_key")

    def test_mode(self):
        for name in ("canTrade", "multiAssetsMargin", "dualSidePosition"):
            wanted = fixtures()[CONFIG][name]
            for value in (not wanted, int(wanted), str(wanted), None):
                self.data = fixtures()
                self.data[CONFIG][name] = value
                self.expect("account_mode")

    def test_exposure_on_other_symbols(self):
        for path in (POSITIONS, ORDERS, ALGOS):
            self.data = fixtures()
            self.data[path].append({"symbol": "OTHERUSDT", "positionAmt": "-0.00000001"})
            self.expect("ok", "19.21")
        self.data = fixtures()
        self.data[POSITIONS] = []
        self.expect("ok", "19.21")

    def test_target_exposure_and_open_orders(self):
        for path in (POSITIONS, ORDERS, ALGOS):
            for qty in ("-0.00000001", "1.00000000"):
                self.data = fixtures()
                self.data[path].append({"symbol":"ZHIPUUSDT", "positionAmt":qty})
                self.expect("not_flat")
            for symbol in ("", "ZhipuUSDT", "ZHIPUUSDT ", 1, None):
                self.data = fixtures()
                self.data[path].append({"symbol":symbol, "positionAmt":"1"})
                self.expect("validation_failed")

    def test_hedge_both_legs_checked_independently(self):
        rows = [{"symbol": "ZHIPUUSDT", "positionSide": side, "positionAmt": "0"}
                for side in ("SHORT","LONG")]
        self.data[POSITIONS] = rows
        self.expect("ok","19.21")
        for short, long in (("-1","0"),("0","1"),("-1","1")):
            rows[0]["positionAmt"],rows[1]["positionAmt"] = short,long
            self.expect("not_flat")
        for unknown in ("BOTH", "LONG", "short", None, False):
            rows[0].update(positionAmt="0", positionSide=unknown)
            rows[1].update(positionAmt="0")
            self.expect("account_mode")
        del rows[0]["positionSide"]
        self.expect("account_mode")

    def test_hedge_cannot_be_enabled_by_binding(self):
        self.data[CONFIG]["dualSidePosition"] = False
        self.assertEqual(check.validate(KEY, SECRET, binding=True), ("account_mode", "0"))
        self.assertTrue(all(method == "GET" for _, method, _, _ in self.calls))

    def test_binding_cannot_grant_order_authorization(self):
        self.data[SYMBOL_CONFIG] = []
        self.data[ORDERS] = [{"symbol":"ZHIPUUSDT"}]
        self.assertEqual(check.validate(KEY, SECRET, binding=True), ("ok","19.21"))
        self.assertFalse(any(call[2].split("?")[0] in (SYMBOL_CONFIG, POSITIONS, ORDERS, ALGOS)
                             for call in self.calls))
        self.expect("account_mode")
        self.data[SYMBOL_CONFIG] = fixtures()[SYMBOL_CONFIG]
        self.expect("not_flat")

    def test_isolation_compulsory_no_automatic_margin(self):
        for disabled in (False, "false"):
            self.data[SYMBOL_CONFIG][0]["isAutoAddMargin"] = disabled
            self.expect("ok", "19.21")
        for wrong in (None, "FALSE", "0", 0, "true", True, "false "):
            self.data[SYMBOL_CONFIG][0]["isAutoAddMargin"] = wrong
            self.expect("account_mode")
        for bad in ("CROSS", "CROSSED", None, "ISOLATED "):
            self.data = fixtures()
            self.data[SYMBOL_CONFIG][0]["marginType"] = bad
            self.expect("account_mode")
        for field in ("isAutoAddMargin", "marginType"):
            self.data = fixtures()
            del self.data[SYMBOL_CONFIG][0][field]
            self.expect("account_mode")
        for cfg in ([],fixtures()[SYMBOL_CONFIG]*2,[{"symbol":"OTHERUSDT"}]):
            self.data[SYMBOL_CONFIG] = cfg
            self.expect("account_mode")

    def test_binding_independent_of_symbol_and_trading_mode_choice(self):
        self.data[MARKET] = RuntimeError("binding must not query a market")
        self.assertEqual(check.validate(KEY,SECRET,binding=True),("ok","19.21"))
        self.assertEqual([c[2].split("?")[0] for c in self.calls],
                         [TIME, FLAGS, CONFIG, BALANCE])
        self.assertEqual(check.validate(KEY,SECRET),("validation_failed","0"))
        self.assertEqual(check.validate(KEY,SECRET,strategy="paper"),("validation_failed","0"))

    def rotation(self, expected):
        symbols = frozenset({"AAPLUSDT","MSTRUSDT","ZHIPUUSDT"})
        with patch.object(check,"_rotation_universe",return_value=symbols):
            self.assertEqual(check.validate(KEY,SECRET,strategy="rotate236"),
                             (expected,"19.21" if expected=="ok" else "0"))

    def test_rotation_without_zhipu_requires_market_and_isolated_flat_candidate(self):
        self.data[MARKET]["symbols"][-1]["symbol"] = "AAPLUSDT"
        self.rotation("account_mode")
        self.data[SYMBOL_CONFIG][0]["symbol"] = "AAPLUSDT"
        self.rotation("ok")
        self.assertFalse(any("symbol=" in c[2] or c[1]!="GET" for c in self.calls))
        self.data[SYMBOL_CONFIG][0]["isAutoAddMargin"] = True
        self.rotation("account_mode")
        self.data[SYMBOL_CONFIG][0]["isAutoAddMargin"] = False
        self.data[SYMBOL_CONFIG][0]["marginType"] = "CROSSED"
        self.rotation("account_mode")
        self.data[MARKET]["symbols"][-1]["symbol"] = "BTCUSDT"
        self.rotation("market_closed")

    def test_sibling_exact_quantity_and_protection_are_required(self):
        peer = dict(symbol="ZHIPUUSDT",positionSide="LONG",qty="2.00",stop="hhR11s1_2",
                    stopAlgoId=13,trigger="9.90")
        position = dict(symbol="ZHIPUUSDT",positionSide="LONG",positionAmt="2",marginAsset="USDT")
        algo = dict(symbol="ZHIPUUSDT",positionSide="LONG",quantity="2",clientAlgoId="hhR11s1_2",
                    algoId=13,side="SELL",algoType="CONDITIONAL",orderType="STOP_MARKET",
                    triggerPrice="9.9",workingType="CONTRACT_PRICE",closePosition=False,algoStatus="NEW")
        self.data[POSITIONS]=[position]
        self.data[ALGOS]=[algo]
        def expect(code):
            self.assertEqual(check.validate(KEY,SECRET,strategy="zhipu",sibling=peer),
                             (code,"19.21" if code=="ok" else "0"))
        expect("ok")
        self.expect("not_flat")
        for bad in ([],[position,position],[dict(position,positionAmt="2.1")],
                    [dict(position,positionSide="SHORT",positionAmt="-2")],
                    [dict(position,marginAsset="USDC")]):
            self.data[POSITIONS]=bad
            expect("not_flat")
        self.data[POSITIONS]=[position]
        for bad in ([],[algo,algo],[dict(algo,closePosition=True)],[dict(algo,algoId=14)],
                    [dict(algo,quantity="2.01")],[dict(algo,triggerPrice="2.01")]):
            self.data[ALGOS]=bad
            expect("not_flat")
        self.data[ALGOS]=[algo]
        self.data[ORDERS]=[dict(symbol="ZHIPUUSDT")]
        expect("not_flat")

    def test_rotation_rejects_unknown_exposure_and_filters_conflicts(self):
        for path in (POSITIONS,ORDERS,ALGOS):
            self.data = fixtures()
            self.data[path].append({"symbol":"ZHIPUUSDT","positionAmt":"1","positionSide":"LONG"})
            self.rotation("not_flat")
            self.data[MARKET]["symbols"].append(dict(self.data[MARKET]["symbols"][-1],symbol="AAPLUSDT"))
            self.data[SYMBOL_CONFIG].append(dict(self.data[SYMBOL_CONFIG][0],symbol="AAPLUSDT"))
            self.rotation("ok")
            self.data[path].append({})
            self.rotation("validation_failed")

    def test_pinned_universe_is_not_client_controlled(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d)/"universe.json"
            raw = json.dumps(dict(groups=dict(US=["A"+str(i)+"USDT" for i in range(236)],HK=[],KR=[],CN=[]))).encode()
            f.write_bytes(raw)
            with patch.object(check,"_UNIVERSE_FILE",str(f)):
                self.assertEqual(check.validate(KEY,SECRET,strategy="rotate236"),("validation_failed","0"))
                with patch.object(check,"_UNIVERSE_DIGEST",hashlib.sha256(raw).hexdigest()):
                    self.assertEqual(len(check._rotation_universe()),236)
                    f.chmod(0o666)
                    with self.assertRaises(check._Rejected):
                        check._rotation_universe()
        self.assertEqual(self.calls,[])

    def test_malformed_responses_never_mean_flat(self):
        for path in (TIME, FLAGS, MARKET, CONFIG, SYMBOL_CONFIG, POSITIONS, ORDERS, ALGOS, BALANCE):
            self.data = fixtures()
            self.data[path] = None
            self.expect("validation_failed")
        for value in (False, 0, None, "", "1e-100", "NaN", "0_0", "Infinity", " 0"):
            self.data = fixtures()
            self.data[POSITIONS][0]["positionAmt"] = value
            self.expect("validation_failed")

    def test_market(self):
        for name, value in (("symbol", "BTCUSDT"), ("contractType", "CURRENT_QUARTER"),
                            ("underlyingType", "COIN"), ("marginAsset", "USDC"),
                            ("status", "CLOSE"), ("orderTypes", ["MARKET"])):
            self.data = fixtures()
            self.data[MARKET]["symbols"][-1][name] = value
            self.expect("market_closed")
        self.data = fixtures()
        self.data[MARKET]["symbols"] *= 2
        self.expect("validation_failed")

    def test_funds_and_precision(self):
        for name in ("balance", "availableBalance"):
            for value in ("0", "-0.00001"):
                self.data = fixtures()
                self.data[BALANCE][-1][name] = value
                self.expect("no_balance")
        self.data = fixtures()
        self.data[BALANCE] *= 2
        self.expect("validation_failed")
        self.data[BALANCE] = []
        self.expect("no_balance")
        self.data = fixtures()
        self.data[BALANCE][-1]["balance"] = "100000000"
        for value in ("100000000", "0.000000001", "Infinity", "NaN", 2.5, True):
            self.data[BALANCE][-1]["availableBalance"] = value
            self.expect("validation_failed")
        for value in ("99999999.99999999", "0.00000001", "10"):
            self.data[BALANCE][-1]["availableBalance"] = value
            self.expect("ok", value)

    def test_does_not_reserve_floating_profits(self):
        self.data[BALANCE][-1]["availableBalance"] = "120"
        self.expect("ok","99")
        self.data[BALANCE][-1]["crossWalletBalance"] = "30.00000000"
        self.expect("ok","30")

    def test_clock_skew_stops_before_credentials(self):
        self.data[TIME]["serverTime"] += 5000
        self.expect("clock")
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn("X-MBX-APIKEY", self.calls[0][3])

    def test_total_elapsed_deadline(self):
        self.start_patch("time.monotonic", side_effect=[0, 1, 13])
        self.expect("network")
        self.assertEqual(len(self.calls), 1)

    def test_error_codes_and_redaction(self):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            for code, result in ((-2015, "invalid_key"), (-1022, "invalid_key"),
                                 (-1011, "ip_denied"), (-1021, "clock"),
                                 (-1003, "network"), (-9999, "validation_failed")):
                self.data[FLAGS] = {"code": code, "msg": KEY + SECRET}
                self.status[FLAGS] = 400
                self.expect(result)
            self.status.clear()
            self.data[FLAGS] = TimeoutError(KEY + SECRET)
            self.expect("network")
            self.data[FLAGS] = RuntimeError(KEY + SECRET)
            self.expect("validation_failed")
        self.assertEqual(output.getvalue(), "")

    def test_redirect_rate_limit_and_malformed_json(self):
        for status in (301, 307, 418, 429, 503):
            self.status[FLAGS] = status
            previous = len(self.calls)
            self.expect("network")
            self.assertEqual(len(self.calls) - previous, 2)
        self.status.clear()
        for raw in (b'{"x":1,"x":2}', b'{"x":NaN}', b'{} trailing', b"x" * (2**21 + 1)):
            self.data[FLAGS] = raw
            self.expect("validation_failed")


if __name__ == "__main__":
    unittest.main()
