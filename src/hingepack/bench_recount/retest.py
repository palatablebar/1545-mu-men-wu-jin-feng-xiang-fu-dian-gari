"""复测工单：为已派箱在封箱差分簿上排复测作业。

复测额度与下发封箱复点的工位额度分开对账。本模块只做试算和排序，
不修改原派单；调用方用本班冻结的聚类和校准给出每个组合的风险。
"""

from hashlib import sha256
from itertools import combinations
from typing import Callable

from .contracts import RISK_CUTOFF

RETEST_LINE = RISK_CUTOFF
DEFAULT_RETEST_QUOTA = 6


class RetestItem:
    """一项复测项目：可以改动一个或多个读数的置换估值。"""

    __slots__ = ('label', 'changes', 'work')

    def __init__(self, label: str, changes, work: int):
        if not isinstance(label, str) or not label.strip():
            raise ValueError('复测项目缺少名称')
        if type(work) is not int or work < 1:
            raise ValueError('复测项目工位须为正整数')
        settled = []
        for field, before, after in changes:
            if not isinstance(field, str) or not field:
                raise ValueError('复测项目缺少变更项')
            if before == after:
                raise ValueError('复测项目需要实质变动')
            settled.append((field, before, after))
        if not settled:
            raise ValueError('复测项目没有可用读数')
        fields = [field for field, _, _ in settled]
        if len(fields) != len(set(fields)):
            raise ValueError('复测项目重复改动同一读数')
        self.label = label
        self.changes = tuple(sorted(settled))
        self.work = work

    def __eq__(self, other):
        return isinstance(other, RetestItem) and self.key() == other.key()

    def __hash__(self):
        return hash(self.key())

    def key(self):
        return self.label, self.changes, self.work

    def evidence(self):
        return {'项目': self.label,
                '变更量测': {field: {'原值': before, '置换值': after} for field, before, after in self.changes},
                '工位': self.work}


class RetestCandidate:
    """一张已派箱上可选的复测项目。"""

    __slots__ = ('key', 'cohort', 'risk', 'items', 'rules')

    def __init__(self, key: str, cohort: str, risk: float, items=(), rules=()):
        if not isinstance(key, str) or not key:
            raise ValueError('复测单据缺少单号')
        self.key = key
        self.cohort = cohort
        self.risk = float(risk)
        self.items = tuple(items)
        self.rules = tuple(rules)


class RetestQuote:
    """本班聚类与校准对一组置换读数给出的风险。"""

    __slots__ = ('risk', 'excursions', 'rules', 'uncertain', 'outside')

    def __init__(self, risk: float, excursions=(), rules=(), uncertain: bool = False, outside: bool = False):
        self.risk = float(risk)
        self.excursions = tuple(excursions)
        self.rules = tuple(rules)
        self.uncertain = bool(uncertain)
        self.outside = bool(outside)

    @property
    def beyond_training(self):
        """未知作业区、校准不足或两项读数明显越出训练包络时不再自行排单。"""
        return self.outside or self.uncertain or len(self.excursions) >= 2


class RetestBundle:
    __slots__ = ('items', 'changes', 'cost', 'quote')

    def __init__(self, items, changes, cost, quote):
        self.items = tuple(items)
        self.changes = tuple(changes)
        self.cost = cost
        self.quote = quote


class RetestOrder:
    __slots__ = ('number', 'key', 'cohort', 'items', 'changes', 'rules', 'residual',
                 'before_risk', 'risk', 'cost', 'remaining')

    def __init__(self, number, key, cohort, items, changes, rules, residual,
                 before_risk, risk, cost, remaining):
        self.number = number
        self.key = key
        self.cohort = cohort
        self.items = tuple(items)
        self.changes = tuple(changes)
        self.rules = tuple(rules)
        self.residual = tuple(residual)
        self.before_risk = float(before_risk)
        self.risk = float(risk)
        self.cost = cost
        self.remaining = remaining

    @property
    def reduction(self):
        return self.before_risk - self.risk

    def evidence(self):
        return {'工单号': self.number, '关联单据': self.key, '作业区': self.cohort,
                '所选项目': '、'.join(item.label for item in self.items),
                '项目明细': [item.evidence() for item in self.items],
                '置换读数': {field: round(value, 4) for field, value in self.changes},
                '原命中规则': '、'.join(self.rules) or '—',
                '复测命中规则': '、'.join(self.residual) or '—',
                '原风险': round(self.before_risk, 4), '复测风险': round(self.risk, 4),
                '降分': round(self.reduction, 4), '占工位': self.cost, '剩余工位': self.remaining}


class RetestDecision:
    __slots__ = ('key', 'cohort', 'state', 'reason', 'risk', 'revised_risk', 'cost')

    def __init__(self, key, cohort, state, reason, risk, revised_risk=None, cost=None):
        self.key = key
        self.cohort = cohort
        self.state = state
        self.reason = reason
        self.risk = float(risk)
        self.revised_risk = None if revised_risk is None else float(revised_risk)
        self.cost = cost

    def evidence(self):
        return {'关联单据': self.key, '作业区': self.cohort, '处置': self.state, '原因码': self.reason,
                '风险': round(self.risk, 4),
                '复测风险': None if self.revised_risk is None else round(self.revised_risk, 4),
                '占工位': self.cost}


class RetestReview:
    """超出训练范围的组合；不排工单，转人工核对。"""

    __slots__ = ('key', 'cohort', 'bundled')

    def __init__(self, key, cohort, bundle):
        self.key = key
        self.cohort = cohort
        self.bundled = bundle

    def evidence(self):
        quote = self.bundled.quote
        return {'关联单据': self.key, '作业区': self.cohort,
                '所选项目': '、'.join(item.label for item in self.bundled.items),
                '置换读数': {field: round(value, 4) for field, value in self.bundled.changes},
                '试算风险': round(quote.risk, 4), '占工位': self.bundled.cost,
                '偏离特征': '、'.join(quote.excursions) or '—',
                '命中规则': '、'.join(quote.rules) or '—',
                '原因码': 'INSUFFICIENT_CALIBRATION' if quote.uncertain else 'OUT_OF_TRAINING_RANGE'}


class RetestPlan:
    __slots__ = ('orders', 'decisions', 'manual', 'quota', 'used', 'remaining', 'line', 'stamp')

    def __init__(self, orders, decisions, manual, quota, used, remaining, line, stamp):
        if type(quota) is not int or not 0 <= quota <= 60:
            raise ValueError('复测额度须在 0 至 60 之间')
        if used + remaining != quota:
            raise ArithmeticError('复测额度核对失败')
        if sum(order.cost for order in orders) != used:
            raise ArithmeticError('复测工单与工位用量不符')
        if any(order.cost < 1 for order in orders):
            raise ArithmeticError('复测工单需要有效工位')
        if len({order.key for order in orders}) != len(orders):
            raise ArithmeticError('复测工单重复排入同一单据')
        if len({order.number for order in orders}) != len(orders):
            raise ArithmeticError('复测工单编号重复')
        for order in orders:
            if not order.risk < line:
                raise ArithmeticError('复测后风险未降到复点线以下不能排工单')
            if order.residual:
                raise ArithmeticError('复测后仍触发复点规则不能排工单')
        scheduled = {order.key for order in orders}
        if set(decision.key for decision in decisions) & scheduled != scheduled:
            raise ArithmeticError('复测工单缺少处置记录')
        for decision in decisions:
            if decision.key in scheduled and decision.state != '已排':
                raise ArithmeticError('复测工单与处置记录不一致')
        if len({decision.key for decision in decisions}) != len(decisions):
            raise ArithmeticError('复测处置记录重复')
        self.orders = tuple(orders)
        self.decisions = tuple(decisions)
        self.manual = tuple(manual)
        self.quota = quota
        self.used = used
        self.remaining = remaining
        self.line = line
        self.stamp = stamp

    def ledger(self):
        rows = [{'核对项': '复测额度', '数量': self.quota},
                {'核对项': '已排工位', '数量': self.used},
                {'核对项': '剩余工位', '数量': self.remaining}]
        counts = {}
        for decision in self.decisions:
            counts[decision.state] = counts.get(decision.state, 0) + 1
        rows.extend({'核对项': state, '数量': count} for state, count in sorted(counts.items()))
        return rows


def combine(items):
    """合做多项复测；同一读数给出不同估值的项目不能合做。"""
    changes = {}
    for item in items:
        for field, _, after in item.changes:
            previous = changes.get(field)
            if previous is not None and previous != after:
                return None
            changes[field] = after
    return tuple(sorted(changes.items()))


def bundles(items):
    """展开可合做的项目组合，按变更项合并读数。"""
    unique = []
    for item in sorted(items, key=lambda entry: entry.key()):
        if item not in unique:
            unique.append(item)
    found = []
    for size in range(1, len(unique) + 1):
        for chosen in combinations(unique, size):
            changes = combine(chosen)
            if changes is None:
                continue
            found.append((tuple(chosen), changes, sum(item.work for item in chosen)))
    return found


def _better_option(candidate, current):
    return (candidate.quote.risk, candidate.cost, len(candidate.items), candidate.changes) < \
           (current.quote.risk, current.cost, len(current.items), current.changes)


def _best_per_cost(options):
    chosen = {}
    for option in options:
        previous = chosen.get(option.cost)
        if previous is None or _better_option(option, previous):
            chosen[option.cost] = option
    return [chosen[cost] for cost in sorted(chosen)]


def _signature(picks):
    parts = []
    for key, option in picks:
        parts.append(key + ':' + ','.join(f'{field}={value}' for field, value in option.changes))
    return '|'.join(parts)


def _better_state(candidate, current):
    if current is None:
        return True
    count, reduction, picks, cost = candidate
    old_count, old_reduction, old_picks, old_cost = current
    if count != old_count:
        return count > old_count
    if round(reduction, 9) != round(old_reduction, 9):
        return round(reduction, 9) > round(old_reduction, 9)
    if cost != old_cost:
        return cost < old_cost
    return _signature(picks) < _signature(old_picks)


def _classify(candidate, evaluate, line):
    """把一个箱上可合做的组合分成可排、超训练域和不能达标三类。

    只有风险低于复点线且不再触发复点规则的组合可以排工单；
    读数超出训练包络或校准不足的组合转人工核对。
    """
    if candidate.risk < line and not candidate.rules:
        return '无需复测', [], [], 'ALREADY_BELOW_LINE'
    schedulable = []
    outside = []
    blocked = []
    for chosen, changes, cost in bundles(candidate.items):
        quote = evaluate(candidate.key, changes)
        bundle = RetestBundle(chosen, changes, cost, quote)
        if quote.beyond_training:
            outside.append(bundle)
        elif quote.rules or quote.risk >= line:
            blocked.append(bundle)
        else:
            schedulable.append(bundle)
    if schedulable:
        return '可用', schedulable, outside, None
    if outside:
        reason = 'INSUFFICIENT_CALIBRATION' if all(item.quote.uncertain for item in outside) else 'OUT_OF_TRAINING_RANGE'
        return '人工核对', [], outside, reason
    if not candidate.items:
        return '待复测', [], [], 'NO_RETEST_ACTION'
    if all(item.quote.rules for item in blocked):
        return '待复测', [], [], 'RULE_STILL_TRIGGERED'
    return '待复测', [], [], 'ABOVE_RETEST_LINE'


def plan_retest_orders(candidates, quota, evaluate: Callable, *, line=RETEST_LINE):
    """按复测额度为已派箱排工单。

    先让尽可能多的箱达到复点线以下，再比较总降分；单箱降分最大但
    占用多个工位的方案不会挤掉更多可达标箱。试算结果不写入原派单。
    """
    if type(quota) is not int or not 0 <= quota <= 60:
        raise ValueError('复测额度须在 0 至 60 之间')
    book = sorted(candidates, key=lambda row: (row.key, row.cohort))
    if len({row.key for row in book}) != len(book):
        raise ValueError('复测单据编号重复')

    prepared = []
    decisions = {}
    review = []
    for candidate in book:
        state, options, outside, reason = _classify(candidate, evaluate, line)
        prepared.append((candidate, options))
        for bundle in outside:
            review.append((candidate, bundle))
        if state == '人工核对':
            decisions[candidate.key] = RetestDecision(candidate.key, candidate.cohort, '人工核对', reason, candidate.risk)
        elif state == '待复测':
            decisions[candidate.key] = RetestDecision(candidate.key, candidate.cohort, '待复测', reason, candidate.risk)
        elif state == '无需复测':
            decisions[candidate.key] = RetestDecision(candidate.key, candidate.cohort, '无需复测', reason, candidate.risk)

    # 额度为零也要逐箱核对风险，只是不排工单。
    states = {0: (0, 0.0, (), 0)}
    for candidate, options in prepared:
        if not options or not quota:
            continue
        current = dict(states)
        for cost, (count, reduction, picks, spent) in states.items():
            for option in _best_per_cost(options):
                total = cost + option.cost
                if total > quota:
                    continue
                trial = (count + 1, reduction + (candidate.risk - option.quote.risk),
                         picks + ((candidate.key, option),), spent + option.cost)
                if _better_state(trial, current.get(total)):
                    current[total] = trial
        states = current
    best = None
    for cost in sorted(states):
        if _better_state(states[cost], best):
            best = states[cost]
    chosen = {} if best is None else {key: option for key, option in best[2]}
    used = sum(option.cost for option in chosen.values())
    remaining = quota - used

    orders = []
    for candidate in book:
        option = chosen.get(candidate.key)
        if option is not None:
            orders.append(RetestOrder(f'RT-{len(orders)+1:02d}', candidate.key, candidate.cohort,
                                      option.items, option.changes, candidate.rules,
                                      option.quote.rules, candidate.risk, option.quote.risk,
                                      option.cost, None))
    running = quota
    settled = []
    for order in orders:
        running -= order.cost
        settled.append(RetestOrder(order.number, order.key, order.cohort, order.items, order.changes,
                                   order.rules, order.residual, order.before_risk, order.risk,
                                   order.cost, running))
    orders = settled

    for candidate, options in prepared:
        if candidate.key in chosen:
            option = chosen[candidate.key]
            decisions[candidate.key] = RetestDecision(candidate.key, candidate.cohort, '已排', 'RETEST_SCHEDULED',
                                                      candidate.risk, option.quote.risk, option.cost)
        elif options:
            best_option = min(options, key=lambda item: (item.quote.risk, item.cost, item.changes))
            decisions[candidate.key] = RetestDecision(candidate.key, candidate.cohort, '候补', 'RETEST_CAPACITY_REACHED',
                                                      candidate.risk, best_option.quote.risk, best_option.cost)
    ordered_decisions = tuple(decisions[key] for key in sorted(decisions))
    payload = tuple((order.number, order.key, order.cost, order.risk, order.remaining) for order in orders)
    stamp = sha256(repr((quota, line, payload)).encode()).hexdigest()[:16]
    manual = tuple(RetestReview(candidate.key, candidate.cohort, bundle) for candidate, bundle in review)
    return RetestPlan(orders, ordered_decisions, manual, quota, used, remaining, line, stamp)


def retest_evidence(plan: RetestPlan):
    return {'复点线': plan.line, '复测额度': plan.quota, '已排工位': plan.used,
            '剩余工位': plan.remaining, '凭证': plan.stamp,
            '工单': [order.evidence() for order in plan.orders],
            '人工核对': [decision.evidence() for decision in plan.decisions if decision.state == '人工核对'],
            '越界组合': [item.evidence() for item in plan.manual],
            '候补': [decision.evidence() for decision in plan.decisions if decision.state == '候补'],
            '待复测': [decision.evidence() for decision in plan.decisions if decision.state == '待复测'],
            '无需复测': [decision.evidence() for decision in plan.decisions if decision.state == '无需复测'],
            '对账': plan.ledger()}
