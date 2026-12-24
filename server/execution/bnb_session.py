"""One serialized tick for an explicitly authorized BNB hedge.

No scheduler, credentials, start-on-import or account configuration. The host
must lock each account across ticks, persist *all* returned state, and provide
a durable checkpoint(snapshot) before live effects. Never reset a pending book.
"""
from copy import deepcopy
from decimal import Decimal as D, ROUND_CEILING, ROUND_FLOOR
from hashlib import sha256
import re
import time

from execution.bnb_exchange import Blocked, require, dec, SYMBOL

# Host limits are independent of proposed quantities and the installed strategy.
ZERO = D(0)
CENT = D('.01')
UNIT = D('.00000001')
SLACK = D('1.01')


def money(value, step=CENT, up=False):
    return (value / step).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR) * step


def budget(value):
    require(isinstance(value, str) and re.fullmatch(r'(?:0|[1-9][0-9]{0,7})(?:\.[0-9]{1,2})?', value)
            and dec(value) > ZERO, 'INVALID_COMMAND')
    return dec(value)


def requested(value):
    require(type(value) is D and value.is_finite() and value >= ZERO, 'INVALID_TARGET')
    return value


REASONS = {
    'BNB_ISOLATION_REQUIRED': '需确认本账户的 BNB 由本策略独占、用于全账户合约手续费。',
    'API_NOT_BOUND': '请先绑定实盘账户。',
    'API_PERMISSION': '接口权限不足，检查合约与闪兑权限及 IP 限制。',
    'API_SIGNATURE': '接口签名校验失败。',
    'CLOCK_SKEW': '服务器与交易所时间不一致。',
    'ACCOUNT_CANNOT_TRADE': '账户不允许合约交易。',
    'HEDGE_MODE_REQUIRED': '合约账户尚未启用双向持仓。',
    'SINGLE_ASSET_REQUIRED': '仅支持单资产保证金模式。',
    'BNB_BURN_DISABLED': '请先在币安开启合约 BNB 手续费抵扣。',
    'ISOLATED_5X_REQUIRED': 'BNBUSDT 需预先设为逐仓 5 倍。',
    'AUTO_MARGIN_ENABLED': '逐仓自动追加保证金会突破预算，请先关闭。',
    'BNB_OPEN_ORDERS': '已有 BNB 委托或条件单，暂停操作。',
    'OTHER_BNB_POSITION': '已有其他 BNB 仓位，暂停操作。',
    'BNB_COLLATERAL_IN_USE': '账户的 BNB 正被占用。',
    'EXISTING_BNB': '已有 BNB 余额或持仓，无法独立记账。',
    'ACCOUNT_CHANGED': '绑定账户与本次启动时不一致。',
    'CASH_LIMIT': '剩余对冲预算不足，不会调用其他本金。',
    'INSUFFICIENT_AVAILABLE': '合约钱包可用 USDT 不足。',
    'MINIMUM': '预算低于当前对冲起点或超出交易限制。',
    'QUOTE_LIMIT': '已达到本地闪兑频次上限，等待额度恢复。',
    'PRICE_LIMIT': '闪兑报价超出价格上限，等待新报价。',
    'BELOW_CONVERT_MIN': '已记账，尚未达到本次最小闪兑额。',
    'WAIT_CONVERT': '等待币安确认闪兑，不重复提交。',
    'WAIT_SHORT': '等待确认空头成交，不重复提交。',
    'WAIT_BALANCE': '等待余额与手续费流水同步，暂不补币。',
    'WAIT_MARGIN': '等待确认追加保证金，不重复提交。',
    'MARGIN_LIMIT': '强平距离过近且追加资金不足，请手动检查持仓。',
    'FUNDING_LIMIT': '实际资金费支出已超过剩余预算，请检查仓位。',
    'POSITION_MISMATCH': '空头数量或状态与账本不一致，请手动检查。',
    'BALANCE_MISMATCH': 'BNB 余额与已确认流水不一致，请手动核对。',
    'AMBIGUOUS': '上一笔交易结果未确认，已冻结预算，不会重复下单。',
    'CONVERT_FAILED': '闪兑未成功，已停止后续操作。',
    'SHORT_FAILED': '未能建立等量空头，请手动处理已购 BNB。',
    'CHECKPOINT_REQUIRED': '交易账本存储不可用，无法执行实盘。',
    'EXCHANGE_UNAVAILABLE': '交易所请求失败，未确认的操作不会重试。',
    'EXCHANGE_RATE_LIMIT': '交易所接口限频，请稍后核对。',
    'INCOME_WINDOW_FULL': '手续费流水超出对账窗口，已暂停。',
    'INVALID_TARGET': '策略目标超出已授权范围，已暂停。',
    'INVALID_COMMAND': '启动指令格式不正确。',
    'SESSION_CHANGED': '策略会话或已锁定预算发生变化，请核对账本。',
    'LEDGER_MISSING': '无法确认上次的对冲记录，已阻止重新开仓。',
    'HEDGE_FEE_LIMIT': '当前 BNB 合约吃单费率超过预留的单边万分之五。',
    'API_KEY_INVALID': '绑定的 API 标识无效。',
    'EXCHANGE_REJECTED': '交易所拒绝请求，请检查账户权限与可用额度。',
    'INVALID_QUOTE': '账户未取得可用的 USDT 换 BNB 报价。',
    'CONVERT_LIMIT': '本次兑换数量超过交易所限额。',
    'NOTIONAL_LIMIT': '订单数量、名义额或可用逐仓预算不满足限制。',
    'UNKNOWN_BNB_MOVEMENT': '发现无法核对的 BNB 资金变动。',
    'UNAVAILABLE': '缺少有效的交易所数据或运行状态，已暂停。',
}


def fmt(n):
    return format(n, 'f')


class _Book:
    def __init__(self, state, broker, checkpoint, now, policy, market_provider, events):
        self.s, self.b, self.checkpoint = state, broker, checkpoint
        self.live = state.get('mode') == 'live'
        self.clock = (lambda: int(time.time()*1000)) if now is None else (lambda: int(now*1000))
        self.policy, self.market_provider = policy, market_provider
        self.market, self.events = None, events
        self.l = state.get('_ledger')
        self.snap = None

    def note(self, code=''):
        self.s.update(reasonCode=code, reason=REASONS.get(code,'') if code else '')

    def log(self, kind, **fields):
        l = self.l
        l['seq'] += 1
        l['log'].append(dict(seq=l['seq'], time=self.clock(), kind=kind, **fields))
        del l['log'][:-128]

    def persist(self):
        if self.l:
            l = self.l
            used = sum(dec(l[k]) for k in ('cost', 'pad', 'margin', 'fundingPaid', 'extraFee'))
            if l['pending'] and l['pending']['kind'] in ('buy', 'refill'):
                used += dec(l['pending']['cost'])
            left = dec(l['budget']) - used
            self.s.update(remaining=fmt(money(max(ZERO, left),UNIT)), quantity=l['quantity'],
                          bnb=l['bnb'], short=l['short'], margin=l['margin'],
                          feesBNB=l['feesBNB'], funding=l['funding'],
                          perRound=l['perRound'], daily=l['daily'])
            if left < 0:
                self.s.update(active=False,state='paused')
                self.note('FUNDING_LIMIT' if dec(l['fundingPaid']) else 'CASH_LIMIT')
        if self.checkpoint:
            # A failed checkpoint must abort the caller, including before every POST.
            try:
                if self.checkpoint(deepcopy(self.s)) is False:
                    raise RuntimeError()
            except Exception:
                raise CheckpointError('durable checkpoint failed') from None

    def left(self):
        l = self.l
        return dec(l['budget']) - sum(dec(l[k]) for k in
                                     ('cost','pad','margin','fundingPaid','extraFee'))

    def add(self, field, amt):
        self.l[field] = fmt(dec(self.l[field])+amt)

    def init(self):
        s, m = self.s, self.market
        require(s['state']=='pending', 'LEDGER_MISSING')
        cap = budget(s['budget'])
        p = self.policy.opening(s['budget'], m, s['rounds'])
        require(type(p) is self.policy.Opening, 'INVALID_TARGET')
        s['minimum'] = fmt(requested(p.minimum))
        qty = requested(p.quantity)
        require(qty > ZERO, 'MINIMUM')
        require(m.qty_min <= qty <= m.qty_max and m.bnb_min <= qty <= m.bnb_max
                and qty % m.step == ZERO and qty * m.mark >= m.notional
                and m.convert_min <= qty * m.ask and qty * m.ask * SLACK <= m.usdt_max,
                'NOTIONAL_LIMIT')
        # Compute all spend limits locally, before either paper or live actions.
        buy = money(qty * m.ask * SLACK, up=True)
        margin = money(qty * m.mark * D('.30'), up=True)
        pad = money(qty * m.mark * D('.001'), up=True)
        require(buy <= m.usdt_max and buy + margin + pad <= money(cap * D('.85')), 'CASH_LIMIT')
        if self.live:
            a = self.snap
            require(a['short']==0 and a['bnb']==0, 'EXISTING_BNB')
            require(a['available']>=cap, 'INSUFFICIENT_AVAILABLE')
            require(qty*m.mark*SLACK<=a['limit'], 'NOTIONAL_LIMIT')
        self.l = s['_ledger'] = dict(
            seq=0, log=[], started=self.clock(), cursor=self.clock(), seen={}, quotes=[],
            session=s['session'], mode=s['mode'], budget=s['budget'], rounds=s['rounds'],
            account=self.snap['account'] if self.live else 'paper',
            phase='planned', pending=None, quantity=fmt(qty),
            perRound=fmt(requested(p.per_round)), daily=fmt(requested(p.daily)),
            buyLimit=fmt(buy), margin=fmt(margin), pad=fmt(pad),
            cost='0', short='0', bnb='0', funding='0', fundingPaid='0',
            feesBNB='0', hedgeFee='0', extraFee='0', entry='0')
        self.log('allocated', budget=s['budget'], quantity=self.l['quantity'])
        s['state']='running'
        if not self.live:
            self.l.update(phase='hedged',cost=fmt(buy),short=fmt(qty),bnb=fmt(qty),
                          entry=fmt(m.mark))
            self.log('paper_open', quantity=fmt(qty), cost=self.l['cost'])

    def refresh(self):
        self.snap = self.b.snapshot()
        if self.l:
            require(self.snap['account']==self.l['account'], 'ACCOUNT_CHANGED')

    def event(self, e):
        l = self.l
        when=int(e.get('time',0))
        if 0<when<10**11:
            when*=1000
        if when and when<l['started']-(0 if self.live else 999):
            return
        require(not when or when<=self.clock()+2000,'INVALID_EVENT_TIME')
        kind=e['kind']
        ident=str(e['id'])
        require(ident not in ('','None') and len(ident)<=150,'INVALID_EVENT_ID')
        # Binance tranId is unique by incomeType. Keep the original time for
        # overlap pruning. Paper trades may share a numeric ID across symbols.
        key=sha256(repr((kind,ident,str(e.get('symbol','')),when)).encode()).hexdigest()
        if key in l['seen']:
            return
        require(len(l['seen'])<20000,'INCOME_WINDOW_FULL')
        x=dec(e['amount'])
        if kind=='funding':
            self.add('funding',x)
            self.add('fundingPaid',max(x,ZERO))  # never spend funding credits
        elif kind=='hedgeFee':
            require(self.live and x>=0,'INVALID_FEE')
            self.add('hedgeFee',x)
            l['extraFee']=fmt(max(ZERO,dec(l['hedgeFee'])-dec(l['pad'])))
        else:
            require(kind in ('fee','feeUSDT') and x>0, 'INVALID_FEE')
            if kind=='feeUSDT':
                require(not self.live, 'INVALID_FEE')
                x=money(x/self.market.index,UNIT,True)
            require(x<=dec(l['bnb']), 'BALANCE_MISMATCH')
            self.add('bnb',-x)
            self.add('feesBNB',x)
        l['seen'][key]=when
        self.log(kind, event=key, amount=fmt(x), eventTime=when)

    def sync(self):
        l=self.l
        if self.live:
            until=self.clock()
            require(0<=until-l['cursor']<6*86400000,'INCOME_WINDOW_FULL')
            since=max(l['started'],l['cursor']-300000)
            for e in self.b.income(since,until):
                self.event(e)
            l['cursor']=until
            l['seen']={k:t for k,t in l['seen'].items() if t>=until-300000}
        else:
            for e in self.events:
                self.event(e)
        require(self.left()>=0,'FUNDING_LIMIT' if dec(l['fundingPaid']) else 'CASH_LIMIT')

    def intent(self, kind, **data):
        require(self.l['pending'] is None and self.left()>=0,'PENDING_CONFLICT')
        self.market.fresh(self.clock()//1000)
        self.l['pending']=dict(kind=kind,time=self.clock(),**data)
        self.log('intent',action=kind,**data)
        self.note({'buy':'WAIT_CONVERT','refill':'WAIT_CONVERT','short':'WAIT_SHORT',
                   'margin':'WAIT_MARGIN'}[kind])
        self.persist()
        require(self.s['active'] is True, 'CASH_LIMIT')

    def done(self, kind, **data):
        self.log('confirmed',action=kind,**data)
        self.l['pending']=None
        self.note()
        self.persist()

    def reconcile(self, response=None):
        """Read-only recovery for an earlier intent. Never re-submit it."""
        l=self.l
        p=l['pending']
        kind=p['kind']
        if kind in ('buy','refill'):
            r=self.b.conversion(p['id'])
            status=r['orderStatus']
            if status in ('PROCESS','ACCEPT_SUCCESS'):
                return self.wait(p,'WAIT_CONVERT')
            if status in ('FAIL','FAILED','REJECTED','EXPIRED'):
                l['pending']=None
                self.log('failed',action=kind)
                raise Blocked('CONVERT_FAILED')
            require(status=='SUCCESS' and r['fromAsset']=='USDT' and r['toAsset']=='BNB'
                    and dec(r['fromAmount'])==dec(p['cost'])
                    and dec(r['toAmount'])==dec(p['qty']), 'AMBIGUOUS')
            self.add('cost',dec(p['cost']))
            self.add('bnb',dec(p['qty']))
            if kind=='buy':
                l['phase']='bought'
            self.done(kind,amount=p['cost'],quantity=p['qty'])
        elif kind=='short':
            r=response if response is not None else self.b.order(p['id'])
            require(r['symbol']==SYMBOL and r['side']=='SELL' and r['positionSide']=='SHORT'
                    and r['clientOrderId']==p['id'], 'AMBIGUOUS')
            filled=dec(r['executedQty'])
            if r['status']=='NEW' and filled==0:
                return self.wait(p,'WAIT_SHORT')
            if r['status']!='FILLED' or filled!=dec(p['qty']):
                # A confirmed terminal zero-fill has no outstanding order.
                # Pause for manual BNB handling, never retry this session.
                if filled==0 and r['status'] in ('REJECTED','CANCELED','EXPIRED','EXPIRED_IN_MATCH'):
                    l['pending']=None
                    self.log('failed',action=kind,id=p['id'],status=r['status'])
                raise Blocked('SHORT_FAILED')
            require(dec(r['avgPrice'])>0, 'AMBIGUOUS')
            l.update(short=p['qty'],phase='initial_margin',entry=fmt(dec(r['avgPrice'])))
            self.done(kind,quantity=p['qty'],entry=l['entry'])
        elif kind=='margin':
            # Margin additions have no client ID. A checkpoint without a
            # verified receipt is deliberately never automatically resubmitted.
            require(response is not None and response.get('code')==200 and
                    int(response['type'])==1 and dec(response['amount'])==dec(p['amount']),
                    'AMBIGUOUS')
            self.refresh()
            require(self.snap['short']==dec(l['short']) and
                    self.snap['wallet']>=dec(p['before'])+dec(p['amount'])-UNIT,
                    'AMBIGUOUS')
            l['phase']='hedged'
            self.done(kind,amount=p['amount'])
        else:
            raise Blocked('AMBIGUOUS')
        return True

    def wait(self,p,code):
        require(0<=self.clock()-p['time']<=60000,'AMBIGUOUS')
        self.note(code)
        return False

    def convert(self, qty, initial=False):
        m,l=self.market,self.l
        kind='buy' if initial else 'refill'
        if qty<m.bnb_min or qty*m.ask<m.convert_min:
            require(not initial,'MINIMUM')
            self.note('BELOW_CONVERT_MIN')
            return False
        require(qty<=m.bnb_max and qty*m.ask<=m.usdt_max,'CONVERT_LIMIT')
        limit=min(self.left(),qty*m.ask*SLACK+UNIT)
        if initial:
            limit=min(limit,dec(l['buyLimit']))
        require(qty*m.ask<=self.left(),'CASH_LIMIT')
        if not self.live:
            charge=money(qty*m.ask*SLACK,UNIT)
            require(charge<=self.left(),'CASH_LIMIT')
            self.add('cost',charge)
            self.add('bnb',qty)
            self.log('paper_refill',quantity=fmt(qty),cost=fmt(charge))
            return True
        now=self.clock()
        l['quotes']=[t for t in l['quotes'] if t>now-86400000]
        if len(l['quotes'])>=500 or sum(t>now-3600000 for t in l['quotes'])>=360:
            self.note('QUOTE_LIMIT')
            return False
        l['quotes'].append(now)
        self.persist()
        quote=self.b.quote(qty)
        cost=dec(quote['fromAmount'])
        qid=str(quote.get('quoteId',''))
        require(qid.isdigit() and len(qid)<=80 and dec(quote['toAmount'])==qty
                and m.convert_min<=cost<=m.usdt_max,'INVALID_QUOTE')
        if cost>limit or int(quote['validTimestamp'])<=self.clock()+500:
            self.note('PRICE_LIMIT')
            return False
        # An independent strategy may have consumed some of the shared
        # wallet. Never refill against a deficit in this reservation.
        reserve=max(ZERO,dec(l['pad'])-dec(l['hedgeFee']))
        require(self.snap['available']>=self.left()+reserve+(dec(l['margin']) if initial else ZERO),
                'INSUFFICIENT_AVAILABLE')
        self.intent(kind,id=qid,qty=fmt(qty),cost=fmt(cost))
        self.b.accept(qid)
        return self.reconcile()

    def open(self):
        l,m=self.l,self.market
        qty=dec(l['quantity'])
        require(self.snap['short']==0,'OTHER_BNB_POSITION')
        if l['phase']=='planned':
            require(self.snap['bnb']==0,'EXISTING_BNB')
            require(self.snap['available']>=dec(l['budget']),'INSUFFICIENT_AVAILABLE')
            require(qty*m.mark>=m.notional and qty*m.mark*SLACK<=self.snap['limit']
                    and qty%m.step==0 and m.qty_min<=qty<=m.qty_max
                    and qty*m.mark*D('.21')<=dec(l['margin']), 'NOTIONAL_LIMIT')
            if not self.convert(qty,True):
                return False
            self.refresh()
        if l['phase']=='bought':
            if self.snap['bnb']!=qty:
                # A third-party trade may have charged its BNB fee between
                # conversion and short placement. Only verified fees explain it.
                self.sync()
            require(self.snap['short']==0 and self.snap['bnb']==dec(l['bnb'])>0,
                    'BALANCE_MISMATCH')
            require(self.snap['available']>=self.left()+dec(l['margin'])+dec(l['pad']),
                    'INSUFFICIENT_AVAILABLE')
            require(qty*m.mark*D('.21')<=dec(l['margin']) and qty*m.mark>=m.notional
                    and qty*m.mark*SLACK<=self.snap['limit'],'NOTIONAL_LIMIT')
            cid='qpb-'+sha256(l['session'].encode()).hexdigest()[:28]
            self.intent('short',id=cid,qty=fmt(qty))
            if not self.reconcile(self.b.short(cid,qty)):
                return False
            self.refresh()
        return True

    def margin(self):
        l,m=self.l,self.market
        q=dec(l['short'])
        reserved=dec(l['margin'])
        if self.live:
            wallet=self.snap['wallet']
            liq=self.snap['liquidation']
            require(self.snap['short']==q and q>0,'POSITION_MISMATCH')
            require(liq>m.mark and wallet>0,'POSITION_MISMATCH')
        else:
            wallet=reserved
            liq=(dec(l['entry'])+wallet/q)/D('1.005')
            require(liq>m.mark,'POSITION_MISMATCH')
        # The 30% opening reserve already includes the 5x initial margin.
        extra=ZERO
        if l['phase']=='initial_margin':
            extra=money(max(ZERO,reserved-wallet),UNIT)
            if wallet>reserved:
                require(wallet-reserved<=self.left(),'MARGIN_LIMIT')
                l['margin']=fmt(wallet)
            if not extra:
                l['phase']='hedged'
        else:
            goal=self.policy.margin_target(m.mark,liq)
            if goal is None:
                return False
            require(liq < m.mark * D('1.20') and liq < requested(goal) <= m.mark * D('1.50'),
                    'INVALID_TARGET')
            need=money((goal-liq)*q*D('1.005'),up=True)
            extra=money(min(need,self.left()))
            require(extra>0,'MARGIN_LIMIT')
            self.add('margin',extra)
        if extra<=0:
            return False
        if self.live:
            if self.snap['available']<extra:
                if l['phase']!='initial_margin':
                    self.add('margin',-extra)
                raise Blocked('INSUFFICIENT_AVAILABLE')
            self.intent('margin',amount=fmt(extra),before=fmt(wallet))
            self.reconcile(self.b.add_margin(extra))
        else:
            self.log('paper_margin',amount=fmt(extra))
        if self.left()<D('.01') and liq<m.mark*D('1.20'):
            raise Blocked('MARGIN_LIMIT')
        return True

    def run(self):
        s=self.s
        require(type(s['rounds'])==int and 1<=s['rounds']<=48
                and s['mode'] in ('paper','live') and isinstance(s['session'],str)
                and re.fullmatch('[0-9a-fA-F]{8,80}',s['session']), 'INVALID_COMMAND')
        budget(s['budget'])
        if self.l is not None:
            require(all(self.l[k]==s[k] for k in ('budget','rounds','session','mode')),
                    'SESSION_CHANGED')
        if self.live:
            require(callable(self.checkpoint),'CHECKPOINT_REQUIRED')
            require(self.b is not None,'API_NOT_BOUND')
            require(self.b.dedicated is True,'BNB_ISOLATION_REQUIRED')
            require(not self.events,'INVALID_COMMAND')
            self.refresh()
            if self.l and self.l['phase']=='hedged' and self.l['pending'] is None:
                require(self.snap['short']==dec(self.l['short'])>0, 'POSITION_MISMATCH')
        # Defer public I/O until account validation. A failed fetch follows
        # the same pause and checkpoint path as any other unavailable data.
        m = self.market = self.market_provider()
        m.fresh(self.clock()//1000)
        if self.l is None:
            self.init()
        l=self.l
        self.note()
        if l['pending']:
            if not self.reconcile():
                return
            self.refresh()
        if l['phase'] in ('planned','bought') and not self.open():
            return
        require(l['phase'] in ('hedged','initial_margin'), 'LEDGER_MISSING')
        self.sync()
        if self.margin():
            return
        if self.live and self.snap['bnb']!=dec(l['bnb']):
            start=l.setdefault('balanceWait',self.clock())
            require(self.clock()-start<90000, 'BALANCE_MISMATCH')
            self.note('WAIT_BALANCE')
            return
        l.pop('balanceWait',None)
        target, inventory = dec(l['quantity']), dec(l['bnb'])
        require(ZERO <= inventory <= target and target == dec(l['short']), 'BALANCE_MISMATCH')
        due = requested(self.policy.refill(target, inventory))
        require(due <= target - inventory, 'INVALID_TARGET')
        if due:
            self.convert(due)


class CheckpointError(RuntimeError):
    pass


def tick(state, broker=None, checkpoint=None, *, policy, market_provider, now=None, events=()):
    """Return a JSON-ready snapshot. Live actions require durable checkpoints.

    The host injects the verified policy and a no-argument public market provider.
    Paper events are dicts with id, time (Unix s or ms), symbol, kind and amount.
    fee = actual BNB fee; feeUSDT = already discounted fee in USDT;
    funding = signed expense in USDT, negative for a credit.
    """
    s=deepcopy(state)
    if 'budget' in s:
        s['budget']=str(s['budget'])
    s.setdefault('quantity','0')
    s.setdefault('remaining',str(s.get('budget','0')))
    if s.get('active') is not True or s.get('state') not in ('pending','running'):
        s['active']=False
        return s
    book=_Book(s,broker,checkpoint,now,policy,market_provider,events)
    try:
        book.run()
    except CheckpointError:
        raise
    except Exception as exc:
        code=str(exc) if isinstance(exc,Blocked) else 'UNAVAILABLE'
        if book.l and book.l.get('pending') and code!='SHORT_FAILED':
            code='AMBIGUOUS'
        book.note(code)
        if not s['reason']:
            s['reason']='安全检查未通过，请核对账户和持仓。'
        if book.l and book.live:
            if book.l['phase']=='bought' and code!='SHORT_FAILED':
                s['reason']+=' 已购入 BNB，空头尚未确认，请立即核对。'
            elif dec(book.l['short'])>0:
                s['reason']+=' 未自动平仓，请检查剩余持仓。'
        s.update(active=False,state='paused')
        if book.l:
            book.log('paused',reason=code)
    book.persist()
    return s
