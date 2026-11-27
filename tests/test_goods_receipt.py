import pytest

from clinicstock.goods_receipt.contracts import InvalidRow, parse_note, parse_receipt
from clinicstock.goods_receipt.service import evaluate, validate
from clinicstock.goods_receipt import algorithm
from clinicstock.goods_receipt.acceptance_ledger import acceptance_balance


def note(name='DN-1', order='RO-1', **changes):
    return dict(note=name, order_ref=order, sku='GAUZE-10', store='门诊', pack=12,
                case_cost=600, ordered_units=48, due_day=10) | changes


def receipt(name='DN-1', voucher='GR-1', **changes):
    return dict(note=name, sku='GAUZE-10', store='门诊', receipt=voucher, day=10, posted=10,
                revision=1, unit='piece', pack=12, accepted_units=48, rejected_units=0) | changes


def stock_row(**changes):
    return dict(sku='GAUZE-10', store='门诊', pack=12, case_cost=600, on_hand=10, inbound=48,
                critical=False, cold_capacity=200, min_term_days=8) | changes


def forecast(total=70.0, store='门诊', sku='GAUZE-10'):
    return [{'store': store, 'sku': sku, 'forecast_total': total}]


# TRAP-61 只有验收合格件数才转现货，未到件数留在原送货单作欠交
def test_only_accepted_pieces_become_stock_and_shortage_stays_as_backorder():
    result = evaluate([note()], [receipt(accepted_units=30, rejected_units=6)], as_of=12)
    settled, = result['records']
    assert settled['accepted_units'] == 30
    assert settled['backorder_units'] == 18
    assert settled['state'] == 'SHORT_SHIPPED'
    assert 'BACKORDER_OPEN' in settled['reason'] and 'REJECTED_ON_INSPECTION' in settled['reason']
    posted, = result['posting']
    assert posted['accepted_pieces'] == 30 and posted['rejected_pieces'] == 6


def test_completely_undelivered_note_keeps_full_order_as_backorder():
    result = evaluate([note()], [], as_of=12)
    settled, = result['records']
    assert settled['accepted_units'] == 0
    assert settled['backorder_units'] == 48
    assert settled['state'] == 'AWAITING_DELIVERY'


def test_case_and_piece_mixed_delivery_is_flagged_but_pieces_conserve():  # TRAP-62 混送
    rows = evaluate(
        [note(ordered_units=48)],
        [receipt(voucher='GR-1', unit='case', pack=12, accepted_units=2, rejected_units=0),
         receipt(voucher='GR-2', unit='piece', pack=12, accepted_units=20, rejected_units=0)],
        as_of=12,
    )
    settled, = rows['records']
    assert settled['mixed_delivery'] is True
    assert settled['accepted_units'] == 2 * 12 + 20 == 44
    assert settled['backorder_units'] == 4
    assert 'MIXED_CASE_AND_PIECE' in settled['reason']


# TRAP-63 入库与门诊领用分账：验收不产生临床消耗
def test_goods_receipt_never_feeds_clinical_consumption_ledger():
    result = evaluate([note()], [receipt(accepted_units=48)], as_of=12)
    balance = acceptance_balance(result)
    assert balance['clinical_consumption_pieces'] == 0
    assert balance['accepted_pieces_total'] == 48
    # 入库件数不会出现在任何 issue/return 净值口径里
    assert balance['open_backorder_pieces'] == 0


def test_late_acceptance_is_flagged_and_settles_against_original_note():  # TRAP-65 晚到
    result = evaluate([note(due_day=10)], [receipt(day=14, posted=14)], as_of=15)
    settled, = result['records']
    assert settled['late_delivery'] is True
    assert settled['received_day'] == 14
    assert settled['state'] == 'LATE_COMPLETE'
    assert 'LATE_DELIVERY' in settled['reason']


def test_acceptance_posted_after_snapshot_does_not_touch_current_stock():
    result = evaluate([note()], [receipt(day=10, posted=20)], as_of=12)
    pending, = result['posting']
    assert pending['posted_state'] == 'PENDING'
    assert pending['accepted_pieces'] is None
    settled, = result['records']
    assert settled['accepted_units'] == 0 and settled['backorder_units'] == 48


# TRAP-64 同一张送货单（验收凭证）重试不能重复入库
def test_duplicate_retry_of_same_acceptance_posts_only_once():
    first = receipt()
    result = evaluate([note()], [first, dict(first)], as_of=12)
    assert len(result['posting']) == 1
    posted, = result['posting']
    assert posted['duplicate'] is True
    assert posted['reason'] == 'DUPLICATE_RETRY_IGNORED'
    balance = acceptance_balance(result)
    assert balance['posted_acceptance_documents'] == 1
    assert balance['accepted_pieces_total'] == 48
    assert balance['duplicate_retry_documents'] == 1


def test_higher_revision_supersedes_earlier_acceptance_without_double_posting():
    result = evaluate(
        [note()],
        [receipt(accepted_units=40, revision=1),
         receipt(accepted_units=44, revision=2)],
        as_of=12,
    )
    posted, = result['posting']
    assert posted['revision'] == 2 and posted['accepted_pieces'] == 44
    assert posted['superseded'] == 1
    settled, = result['records']
    assert settled['accepted_units'] == 44 and settled['backorder_units'] == 4


def test_conflicting_same_revision_acceptance_is_challenged_and_not_posted():
    result = evaluate(
        [note()],
        [receipt(accepted_units=40), receipt(accepted_units=44)],
        as_of=12,
    )
    posted, = result['posting']
    assert posted['posted_state'] == 'REJECTED'
    assert posted['reason'] == 'CHALLENGED_ACCEPTANCE'
    assert posted['accepted_pieces'] is None
    settled, = result['records']
    assert settled['accepted_units'] == 0 and settled['backorder_units'] == 48


def test_same_receipt_number_in_other_store_is_a_separate_document():
    rows = [receipt(store='门诊'), receipt(store='注射室')]
    result = evaluate([note(store='门诊'), note(store='注射室')], rows, as_of=12)
    assert len(result['posting']) == 2
    assert acceptance_balance(result)['posted_acceptance_documents'] == 2


# TRAP-66 欠交等待 vs 转新单：以门诊用量能否撑到补送为准
def test_wait_when_runway_covers_supplier_wait_window():
    # 现货 30 件，日需求 1 件（7 天 7 件），等待窗 7 天：可等
    result = evaluate([note(ordered_units=48)],
                      [receipt(accepted_units=30, rejected_units=0)],
                      as_of=12, forecasts=forecast(7.0), wait_days=7)
    policy, = result['policies']
    assert policy['decision'] == 'WAIT_BACKORDER'
    assert policy['reason'] == 'RUNWAY_COVERS_WAIT'
    assert policy['reserved_cases'] == ceil_units(18, 12)
    assert policy['reserved_cost_cents'] == policy['reserved_cases'] * 600


def test_reorder_new_when_runway_is_shorter_than_wait_window():
    # 现货 6 件，日需求 2 件（7 天 14 件），runway=3 < 7：等不到，转新单
    result = evaluate([note(ordered_units=48)],
                      [receipt(accepted_units=6, rejected_units=0)],
                      as_of=12, forecasts=forecast(14.0), wait_days=7)
    policy, = result['policies']
    assert policy['decision'] == 'REORDER_NEW'
    assert policy['reason'] == 'RUNWAY_SHORTER_THAN_WAIT'
    assert policy['reserved_cases'] == 0
    assert policy['replacement_order_ref'] == 'NR-RO-1'


def test_wait_backorder_occupies_budget_but_reorder_releases_it():
    waiting = evaluate([note()], [receipt(accepted_units=30)], as_of=12,
                       forecasts=forecast(7.0), wait_days=7)['policies'][0]
    reorder = evaluate([note()], [receipt(accepted_units=6)], as_of=12,
                       forecasts=forecast(14.0), wait_days=7)['policies'][0]
    assert waiting['reserved_cost_cents'] > 0 and reorder['reserved_cost_cents'] == 0


def test_missing_forecast_does_not_invent_demand_and_waits_for_manual_review():
    result = evaluate([note()], [receipt(accepted_units=6)], as_of=12,
                      forecasts=[], wait_days=7)
    policy, = result['policies']
    assert policy['decision'] == 'WAIT_BACKORDER'
    assert policy['reason'] == 'FORECAST_UNAVAILABLE_MANUAL_REVIEW'
    assert policy['daily_demand_rate'] is None


# TRAP-67 晚到送货记录重算同一张补货单，转新单欠交不重复占用
def test_recompute_moves_accepted_units_to_on_hand_and_keeps_backorder_out_of_stock():
    result = evaluate([note()], [receipt(accepted_units=30)], as_of=12,
                      forecasts=forecast(7.0), stock_rows=[stock_row()], wait_days=7)
    req, = result['recomputed']['requests']
    # 原 inbound=48（未验收）被否掉：现货只加合格 30 件，欠交 18 件留在在途
    assert req['on_hand'] == 10 + 30
    assert req['inbound'] == 18
    assert req['open_backorder_units'] == 18
    assert result['recomputed']['recomputed_orders'] == ['RO-1']
    assert result['recomputed']['duplicate_order_lines'] == 0


def test_reorder_new_backorder_is_excluded_from_inbound_to_avoid_double_occupation():
    result = evaluate([note()], [receipt(accepted_units=6)], as_of=12,
                      forecasts=forecast(14.0), stock_rows=[stock_row()], wait_days=7)
    policy, = result['policies']
    assert policy['decision'] == 'REORDER_NEW'
    req, = result['recomputed']['requests']
    assert req['inbound'] == 0
    assert req['reorder_excluded_units'] == 42
    assert req['on_hand'] == 16


def test_late_note_recomputes_same_order_without_creating_a_second_line():
    result = evaluate([note(due_day=10)], [receipt(day=14, posted=14)], as_of=15,
                      forecasts=forecast(7.0), stock_rows=[stock_row()], wait_days=7)
    recomputed = result['recomputed']
    assert recomputed['late_notes'] == ['DN-1']
    assert recomputed['recomputed_orders'] == ['RO-1']
    assert recomputed['order_count'] == 1 and recomputed['duplicate_order_lines'] == 0


def test_two_notes_on_one_order_recompute_one_order_line():
    notes = [note('DN-1', 'RO-1'), note('DN-2', 'RO-1', ordered_units=24)]
    receipts = [receipt('DN-1', 'GR-1', accepted_units=30),
                receipt('DN-2', 'GR-2', accepted_units=24)]
    result = evaluate(notes, receipts, as_of=12, forecasts=forecast(7.0),
                      stock_rows=[stock_row()], wait_days=7)
    recomputed = result['recomputed']
    assert recomputed['recomputed_orders'] == ['RO-1']
    assert recomputed['order_count'] == 1


def test_over_delivery_is_quarantined_not_silently_absorbed():
    result = evaluate([note(ordered_units=48)], [receipt(accepted_units=52)], as_of=12)
    settled, = result['records']
    assert settled['over_delivered_units'] == 4
    assert settled['backorder_units'] == 0
    assert 'OVER_DELIVERY' in settled['reason']


def test_acceptance_without_a_delivery_note_is_quarantined_and_never_hits_stock():
    orphan = receipt(name='DN-UNKNOWN', voucher='GR-X', accepted_units=5)
    result = evaluate([note()], [orphan], as_of=12, stock_rows=[stock_row()])
    assert [row['receipt'] for row in result['orphans']] == ['GR-X']
    balance = acceptance_balance(result)
    # 隔离凭证不进入合格总量，守恒校验直接失败以提示人工核对
    assert balance['quarantined_orphan_documents'] == 1
    assert balance['accepted_pieces_total'] == 0
    assert balance['conservation_ok'] is False
    # 现货未被无单验收抬高
    req, = result['recomputed']['requests']
    assert req['on_hand'] == 10 and req['accepted_units'] == 0


def test_conservation_balance_for_partial_mixed_and_rejected_delivery():
    result = evaluate(
        [note(ordered_units=60, pack=12)],
        [receipt(voucher='GR-1', unit='case', pack=12, accepted_units=2, rejected_units=1),
         receipt(voucher='GR-2', unit='piece', pack=12, accepted_units=20, rejected_units=4)],
        as_of=12,
    )
    balance = acceptance_balance(result)
    assert balance['conservation_ok'] is True
    ledger, = balance['acceptance_ledgers']
    assert ledger['accepted'] == 44 and ledger['backorder'] == 16
    assert ledger['rejected'] == 16
    assert balance['recompute_ok'] is None  # 未提供库存快照时不评价重算


def test_field_errors_are_isolated_by_line_and_do_not_abort_the_batch():
    bad_note = dict(note()); bad_note['pack'] = 0
    bad_receipt = dict(receipt()); bad_receipt['unit'] = 'pallet'
    good_notes, good_receipts, errors = validate([bad_note, note('DN-9')],
                                                 [bad_receipt, receipt(voucher='GR-9')])
    assert [item.note for item in good_notes] == ['DN-9']
    assert [item.receipt for item in good_receipts] == ['GR-9']
    assert {error['code'] for error in errors} >= {'OUT_OF_RANGE', 'UNSUPPORTED_COUNTING_UNIT'}


def test_empty_acceptance_document_is_rejected():
    with pytest.raises(InvalidRow) as info:
        parse_receipt(receipt(accepted_units=0, rejected_units=0))
    assert info.value.code == 'EMPTY_ACCEPTANCE'


def test_invalid_wait_window_is_rejected():
    with pytest.raises(ValueError, match='INVALID_BACKORDER_WAIT_WINDOW'):
        algorithm.backorder_policy([], [], wait_days=0)


def ceil_units(value, pack):
    return -(-value // pack)
