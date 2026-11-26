import pytest

from hingepack.bench_recount.contracts import RISK_CUTOFF
from hingepack.bench_recount.retest import (
    RETEST_LINE,
    RetestCandidate,
    RetestItem,
    RetestQuote,
    bundles,
    combine,
    plan_retest_orders,
    retest_evidence,
)
from hingepack.pipeline import preview


def scan_item(before, after, work=1, label='补扫'):
    return RetestItem(label, (('scan_count', before, after),), work)


def fixed(risk, *, rules=(), excursions=(), uncertain=False, outside=False):
    return lambda key, changes: RetestQuote(risk, excursions, rules, uncertain, outside)


def test_line_is_the_recheck_threshold():
    assert RETEST_LINE == RISK_CUTOFF


def test_same_reading_with_different_estimate_cannot_be_combined():
    low = scan_item(10, 13, label='补扫三件')
    high = scan_item(10, 15, label='补扫五件')
    assert combine([low, high]) is None
    assert all(low not in chosen or high not in chosen for chosen, _, _ in bundles([low, high]))


def test_matching_estimate_merges_readings():
    a = RetestItem('甲', (('scan_count', 10, 13),), 1)
    b = RetestItem('乙', (('partial', 3, 1),), 1)
    assert combine([a, b]) == (('partial', 1), ('scan_count', 13))
    assert len(bundles([a, b])) == 3


def test_only_risk_below_line_and_no_rule_is_scheduled():
    item = scan_item(10, 13)
    candidate = RetestCandidate('A', '甲区', 0.9, [item])
    plan = plan_retest_orders([candidate], 4, fixed(0.4))
    assert len(plan.orders) == 1
    assert plan.orders[0].risk < RETEST_LINE and not plan.orders[0].rules


def test_risk_at_or_above_line_is_not_scheduled():
    item = scan_item(10, 13)
    for risk in (RETEST_LINE, RETEST_LINE + .1):
        plan = plan_retest_orders([RetestCandidate('A', '甲区', .95, [item])], 4, fixed(risk))
        assert plan.orders == ()
        assert plan.decisions[0].reason == 'ABOVE_RETEST_LINE'
        assert plan.used == 0 and plan.remaining == 4


def test_still_triggered_rule_blocks_the_order():
    item = scan_item(10, 13)
    plan = plan_retest_orders([RetestCandidate('A', '甲区', .9, [item])], 4, fixed(.3, rules=('HEAVY_KIT',)))
    assert plan.orders == ()
    assert plan.decisions[0].reason == 'RULE_STILL_TRIGGERED'


def test_out_of_training_combo_is_sent_to_manual_review():
    item = scan_item(10, 13)
    plan = plan_retest_orders([RetestCandidate('A', '甲区', .9, [item])], 4, fixed(.2, excursions=('mass_g', 'variant')))
    assert plan.orders == ()
    assert plan.decisions[0].state == '人工核对'
    assert plan.decisions[0].reason == 'OUT_OF_TRAINING_RANGE'
    review = retest_evidence(plan)['越界组合']
    assert review and review[0]['原因码'] == 'OUT_OF_TRAINING_RANGE'


def test_single_feature_excursion_is_still_scored():
    # 单项读数越出包络仍按本班聚类和校准重算，不直接转人工。
    item = scan_item(10, 13)
    plan = plan_retest_orders([RetestCandidate('A', '甲区', .9, [item])], 4, fixed(.2, excursions=('mass_g',)))
    assert len(plan.orders) == 1


def test_calibration_shortage_is_sent_to_manual_review():
    item = scan_item(10, 13)
    plan = plan_retest_orders([RetestCandidate('A', '甲区', .9, [item])], 4, fixed(.2, uncertain=True))
    assert plan.orders == ()
    assert plan.decisions[0].reason == 'INSUFFICIENT_CALIBRATION'


def test_more_boxes_below_line_beats_one_large_reduction():
    # 甲方案单箱占三只工位；乙、丙各占一只即可达标，应先让更多箱达标。
    heavy = scan_item(10, 20, work=3, label='大修')
    small = scan_item(10, 13, work=1, label='小修')
    candidates = [
        RetestCandidate('A', '甲区', .9, [heavy]),
        RetestCandidate('B', '甲区', 0.8, [small]),
        RetestCandidate('C', '乙区', 0.8, [small]),
    ]

    def quote(key, changes):
        return RetestQuote(0.30 if key == 'A' else 0.40)

    plan = plan_retest_orders(candidates, 3, quote)
    assert {order.key for order in plan.orders} == {'B', 'C'}
    assert len(plan.orders) == 2 and plan.used == 2 and plan.remaining == 1


def test_equal_box_count_prefers_larger_total_reduction():
    item = scan_item(10, 13)
    candidates = [
        RetestCandidate('A', '甲区', .9, [item]),
        RetestCandidate('B', '甲区', .9, [item]),
        RetestCandidate('C', '乙区', .9, [item]),
    ]

    def quote(key, changes):
        return RetestQuote({'A': .45, 'B': .35, 'C': .20}[key])

    plan = plan_retest_orders(candidates, 2, quote)
    assert {order.key for order in plan.orders} == {'B', 'C'}
    assert sum(order.reduction for order in plan.orders) > .9


def test_quota_is_reconciled_separately_from_dispatch():
    candidates = [RetestCandidate(k, '甲区', .9, [scan_item(10, 13)]) for k in ('A', 'B', 'C')]
    plan = plan_retest_orders(candidates, 2, fixed(.3))
    assert plan.quota == 2 and plan.used == 2 and plan.remaining == 0
    assert sum(order.cost for order in plan.orders) == plan.used
    ledger = {row['核对项']: row['数量'] for row in retest_evidence(plan)['对账']}
    assert ledger['复测额度'] == 2 and ledger['已排工位'] == 2 and ledger['剩余工位'] == 0


def test_remaining_workstations_are_tracked_per_order():
    candidates = [RetestCandidate(k, '甲区', .9, [scan_item(10, 13)]) for k in ('A', 'B')]
    plan = plan_retest_orders(candidates, 5, fixed(.3))
    assert [order.remaining for order in plan.orders] == [4, 3]
    assert plan.remaining == 3


def test_order_evidence_names_items_risk_and_remaining():
    item = RetestItem('拆分不同门型', (('expected', 24, 18), ('variant', 8, 5)), 2)
    plan = plan_retest_orders([RetestCandidate('A', '甲区', .7, [item])], 4, fixed(.3))
    order = retest_evidence(plan)['工单'][0]
    assert order['所选项目'] == '拆分不同门型'
    assert order['复测风险'] < RETEST_LINE
    assert order['占工位'] == 2 and order['剩余工位'] == 2
    assert order['置换读数'] == {'expected': 18, 'variant': 5}


def test_trial_does_not_rewrite_original_dispatch():
    quota_two = preview(retest_quota=2)
    quota_six = preview(retest_quota=6)
    strip = lambda report: [{k: v for k, v in row.items() if k != 'retest'} for row in report['rows']]
    assert strip(quota_two) == strip(quota_six)
    assert quota_two['run_id'] == quota_six['run_id']
    assert quota_two['sections'][6]['retest_rows']['复测额度'] == 2


def test_zero_quota_still_classifies_but_schedules_nothing():
    item = scan_item(10, 13)
    plan = plan_retest_orders([RetestCandidate('A', '甲区', .9, [item])], 0, fixed(.3))
    assert plan.orders == () and plan.used == 0 and plan.remaining == 0
    assert plan.decisions[0].reason == 'RETEST_CAPACITY_REACHED'


def test_invalid_quota_and_duplicate_keys_are_rejected():
    with pytest.raises(ValueError, match='复测额度'):
        plan_retest_orders([], True, fixed(.3))
    with pytest.raises(ValueError, match='复测额度'):
        plan_retest_orders([], 61, fixed(.3))
    duplicate = [RetestCandidate('A', '甲区', .9, [scan_item(10, 13)])] * 2
    with pytest.raises(ValueError, match='重复'):
        plan_retest_orders(duplicate, 4, fixed(.3))


def test_retest_items_need_real_change_and_work():
    with pytest.raises(ValueError, match='实质变动'):
        RetestItem('空动作', (('scan_count', 10, 10),), 1)
    with pytest.raises(ValueError, match='工位'):
        RetestItem('零工位', (('scan_count', 10, 13),), 0)
    with pytest.raises(ValueError, match='重复'):
        RetestItem('同字段', (('scan_count', 10, 13), ('scan_count', 10, 14)), 1)


def test_sample_work_orders_are_verifiable():
    report = preview()
    section = report['sections'][6]
    assert section['retest_title'] == '复测工单'
    rows = section['retest_rows']
    for order in rows['工单']:
        assert order['复测风险'] < rows['复点线']
        assert order['所选项目'] and order['项目明细']
        assert order['剩余工位'] >= 0
    assert rows['已排工位'] + rows['剩余工位'] == rows['复测额度']
    scheduled = {row['key'] for row in report['rows'] if row.get('retest')}
    assert scheduled == {order['关联单据'] for order in rows['工单']}


def test_exported_row_names_the_work_order():
    report = preview()
    rows = {row['key']: row for row in report['rows']}
    for order in report['sections'][6]['retest_rows']['工单']:
        attached = rows[order['关联单据']]['retest']
        assert attached['工单号'] == order['工单号']
        assert attached['所选项目'] == order['所选项目']
        assert attached['复测风险'] == order['复测风险']
        assert attached['剩余工位'] == order['剩余工位']


def test_retest_quota_reaches_run_and_stage_routes():
    from hingepack.entry import app
    client = app.test_client()
    run = client.post('/api/hingepack/run', json={'capacity': 12, 'retest_quota': 3})
    assert run.status_code == 200
    body = run.get_json()
    assert body['sections'][6]['retest_rows']['复测额度'] == 3
    stage = client.get('/api/hingepack/stages/bench_recount?capacity=12&retest_quota=3')
    assert stage.status_code == 200
    assert stage.get_json()['retest_rows'] == body['sections'][6]['retest_rows']


@pytest.mark.parametrize('quota', [-1, 61, True, '3', 3.5, None])
def test_bad_retest_quota_is_rejected(quota):
    from hingepack.entry import app
    response = app.test_client().post('/api/hingepack/run', json={'retest_quota': quota})
    assert response.status_code == 422
