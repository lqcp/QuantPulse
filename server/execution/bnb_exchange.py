"""Small USD-M adapter for the BNB hedge. No account settings or transfers.

No retries, redirects, environment credential discovery or request logging.
Only a server handling an explicit command may construct this adapter.
"""
from decimal import Decimal as D
from hashlib import sha256
import hmac
import http.client
import json
import ssl
import time
from urllib.parse import urlencode

SYMBOL = 'BNBUSDT'


class Blocked(Exception):
    """Only a fixed, non-sensitive error code may be exposed to the caller."""


def require(ok, code):
    if not ok:
        raise Blocked(code)


def dec(x):
    n = D(str(x))
    require(n.is_finite(), 'INVALID_EXCHANGE_AMOUNT')
    return n


class Binance:
    def __init__(self, key, secret, *, dedicated=False, before_post=None):
        self._before_post = before_post
        self.dedicated = dedicated is True
        self._key = key
        self._secret = secret

    def _call(self, endpoint, *, post=False, version=1, **params):
        require(self.dedicated, 'BNB_ISOLATION_REQUIRED')
        require(self._key and self._secret, 'API_NOT_BOUND')
        if post:
            require(endpoint in ('convert/getQuote', 'convert/acceptQuote', 'order',
                                 'positionMargin'), 'UNSUPPORTED_REQUEST')
        path = '/fapi/v%d/%s' % (version, endpoint)
        params.update(timestamp=int(time.time()*1000), recvWindow=5000)
        query = urlencode(params)
        key = self._secret
        mac = hmac.new(key.encode() if isinstance(key, str) else key,
                       query.encode('ascii'), sha256).hexdigest()
        form = query+'&signature='+mac
        headers = {'X-MBX-APIKEY': self._key, 'Content-Type': 'application/x-www-form-urlencoded'}
        conn = http.client.HTTPSConnection('fapi.binance.com', timeout=5,
                                           context=ssl.create_default_context())
        try:
            if post:
                if self._before_post is not None:
                    self._before_post()
                conn.request('POST', path, form, headers)
            else:
                conn.request('GET', path+'?'+form, headers=headers)
            response = conn.getresponse()
            raw = response.read(4_000_001)
            require(len(raw) <= 4_000_000, 'INVALID_EXCHANGE_REPLY')
            if response.status in (418, 429):
                raise Blocked('EXCHANGE_RATE_LIMIT')
            data = json.loads(raw, parse_float=D)
            code = data.get('code') if isinstance(data, dict) else None
            if response.status != 200 or code not in (None, 200):
                raise Blocked({-2015:'API_PERMISSION', -2014:'API_KEY_INVALID',
                               -1021:'CLOCK_SKEW', -1022:'API_SIGNATURE',
                               -2019:'MARGIN_INSUFFICIENT', -2013:'ORDER_UNCONFIRMED'
                               }.get(code, 'EXCHANGE_REJECTED'))
            return data
        except Blocked:
            raise
        except Exception:
            raise Blocked('EXCHANGE_UNAVAILABLE') from None
        finally:
            conn.close()

    def snapshot(self):
        cfg = self._call('accountConfig')
        require(cfg['canTrade'] is True, 'ACCOUNT_CANNOT_TRADE')
        require(cfg['dualSidePosition'] is True, 'HEDGE_MODE_REQUIRED')
        require(cfg['multiAssetsMargin'] is False, 'SINGLE_ASSET_REQUIRED')
        require(self._call('feeBurn')['feeBurn'] is True, 'BNB_BURN_DISABLED')
        sc = self._call('symbolConfig', symbol=SYMBOL)
        require(len(sc)==1 and sc[0]['symbol']==SYMBOL, 'SYMBOL_CONFIG')
        spec = sc[0]
        require(spec['marginType']=='ISOLATED' and int(spec['leverage'])==5,
                'ISOLATED_5X_REQUIRED')
        require(str(spec['isAutoAddMargin']).lower()=='false', 'AUTO_MARGIN_ENABLED')
        fees = self._call('commissionRate', symbol=SYMBOL)
        require(fees['symbol']==SYMBOL and D(0)<=dec(fees['takerCommissionRate'])<=D('0.0005'),
                'HEDGE_FEE_LIMIT')
        # Reject regular and conditional BNB orders. Other fee-generating
        # strategies remain untouched, including funds reserved for them.
        for path in ('openOrders', 'openAlgoOrders'):
            require(self._call(path, symbol=SYMBOL)==[], 'BNB_OPEN_ORDERS')
        short = wallet = liquidation = D(0)
        positions = self._call('positionRisk', version=3)
        require(isinstance(positions, list), 'INVALID_EXCHANGE_REPLY')
        for row in positions:
            if not row['symbol'].startswith('BNB'):
                continue
            amt = dec(row['positionAmt'])
            if not amt:
                continue
            require(row['symbol']==SYMBOL and row['positionSide']=='SHORT' and amt<0
                    and not short, 'OTHER_BNB_POSITION')
            short, wallet = -amt, dec(row['isolatedWallet'])
            liquidation = dec(row['liquidationPrice'])
        bal = {r['asset']:r for r in self._call('balance', version=3)}
        usd = bal['USDT']
        alias = usd['accountAlias']
        require(isinstance(alias,str) and alias, 'ACCOUNT_UNVERIFIED')
        # Bind the ledger to the account and API identity without keeping
        # any credential. A rebind requires fresh human reconciliation.
        identity = self._key or b''
        if isinstance(identity, str):
            identity = identity.encode()
        bnb = bal.get('BNB')
        stock = dec(bnb['balance']) if bnb else D(0)
        if bnb:
            require(bnb['accountAlias']==alias and dec(bnb['crossWalletBalance'])==stock
                    and dec(bnb['availableBalance'])>=stock, 'BNB_COLLATERAL_IN_USE')
        return dict(account=sha256(alias.encode()+b'\0'+identity).hexdigest(), bnb=stock,
                    available=dec(usd['availableBalance']), short=short,
                    wallet=wallet, liquidation=liquidation, limit=dec(spec['maxNotionalValue']))

    def income(self, start_ms, end_ms):
        for kind in ('COMMISSION','FUNDING_FEE'):
            extra = {'symbol':SYMBOL} if kind=='FUNDING_FEE' else {}
            rows = self._call('income', incomeType=kind, startTime=start_ms, endTime=end_ms,
                              limit=1000, **extra)
            require(isinstance(rows,list) and len(rows)<1000, 'INCOME_WINDOW_FULL')
            for r in rows:
                require(r['incomeType']==kind and start_ms<=int(r['time'])<=end_ms,
                        'INCOME_MISMATCH')
                if kind=='COMMISSION' and r['asset']!='BNB' and r['symbol']!=SYMBOL:
                    continue
                cost = -dec(r['income'])
                if kind=='FUNDING_FEE':
                    require(r['asset']=='USDT' and r['symbol']==SYMBOL, 'UNKNOWN_FUNDING')
                    name = 'funding'
                elif r['asset']=='BNB':
                    require(cost>0,'UNKNOWN_BNB_MOVEMENT')
                    name = 'fee'
                else:
                    require(r['asset']=='USDT' and cost>=0, 'UNKNOWN_FEE')
                    name = 'hedgeFee'
                yield dict(kind=name, id=str(r['tranId']), time=int(r['time']),
                           amount=format(cost,'f'), symbol=r['symbol'])

    def quote(self, quantity):
        return self._call('convert/getQuote', post=True, fromAsset='USDT', toAsset='BNB',
                          toAmount=format(quantity,'f'))

    def accept(self, quote_id):
        return self._call('convert/acceptQuote', post=True, quoteId=quote_id)

    def conversion(self, quote_id):
        return self._call('convert/orderStatus', quoteId=quote_id)

    def short(self, client_id, quantity):
        return self._call('order', post=True, symbol=SYMBOL, side='SELL', positionSide='SHORT',
                          type='MARKET', quantity=format(quantity,'f'), newClientOrderId=client_id,
                          newOrderRespType='RESULT')

    def order(self, client_id):
        return self._call('order', symbol=SYMBOL, origClientOrderId=client_id)

    def add_margin(self, amount):
        return self._call('positionMargin', post=True, symbol=SYMBOL, type=1,
                          positionSide='SHORT', amount=format(amount,'f'))
