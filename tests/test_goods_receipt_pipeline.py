"""送货验收接入补货工作台的端到端守恒与分账验证。"""
from clinicstock.pipeline import read_warehouse, run, SNAPSHOT
from clinicstock import goods_receipt


def _delivery_stage(result):
    return result['stages'][-1]


def test_delivery_acceptance_is_the_seventh_workbench_stage():
    result = run()
    assert _delivery_stage(result)['title'] == '送货验收'
    assert len(result['stages']) == 7


def test_only_accepted_pieces_enter_on_hand_undelivered_remain_backorder():
    result = run()
    balance = result['reconciliation']['acceptance_balance']
    assert balance['conservation_ok'] is True
    assert balance['recompute_ok'] is True
    # 合格件数全部进入现货；仍有欠交挂在送货单上，没有被当成已定库存
    assert balance['accepted_pieces_total'] > 0
    assert balance['open_backorder_pieces'] > 0
    # 重算后各品项现货增量之和恰好等于验收合格总量，欠交不混入现货
    data = read_warehouse()
    recomputed = goods_receipt.evaluate(
        data['delivery_notes'], data['goods_receipts'], as_of=SNAPSHOT,
        forecasts=[], stock_rows=data['stock'])['recomputed']
    assert sum(row['accepted_units'] for row in recomputed['requests']) == \
        balance['accepted_pieces_total']


def test_goods_inbound_never_counts_as_clinical_consumption():
    # 验收环节临床消耗恒为 0：入库不进入下周期用量基数，避免虚高用量导致多买
    result = run()
    balance = result['reconciliation']['acceptance_balance']
    assert balance['clinical_consumption_pieces'] == 0
    # 领用流水口径不受送货验收影响，仍只统计 issue/return
    receipt_balance = result['reconciliation']['receipt_balance']
    assert receipt_balance['balance_ok'] is True


def test_duplicate_acceptance_retry_posts_inbound_only_once():
    data = read_warehouse()
    result = goods_receipt.evaluate(
        data['delivery_notes'], data['goods_receipts'], as_of=SNAPSHOT,
        forecasts=[], stock_rows=data['stock'])
    gr06 = [row for row in result['posting'] if row['note'] == 'DN-06']
    assert len(gr06) == 1
    assert gr06[0]['duplicate'] is True
    dn06 = [n for n in data['delivery_notes'] if n['note'] == 'DN-06'][0]
    assert gr06[0]['accepted_pieces'] == dn06['ordered_units']
    balance = goods_receipt.acceptance_balance(result)
    assert balance['duplicate_retry_documents'] >= 1
    # 过账凭证数等于去重后的验收凭证号数量，重试没有产生第二张入库凭证
    posted_vouchers = {
        (row['store'], row['receipt'])
        for row in result['posting'] if row['posted_state'] == 'POSTED'
    }
    assert balance['posted_acceptance_documents'] == len(posted_vouchers)


def test_reorder_backorder_is_excluded_so_same_batch_cannot_double_occupy():
    data = read_warehouse()
    result = run()
    stage = _delivery_stage(result)
    # 端到端：转新单的欠交在重算请求中从在途供给剔除
    recomputed = goods_receipt.evaluate(
        data['delivery_notes'], data['goods_receipts'], as_of=SNAPSHOT,
        forecasts=[], stock_rows=data['stock'])['recomputed']
    for row in recomputed['requests']:
        # 在途 = 仍等待的欠交；转新单的欠交被完全剔除，杜绝同一批货重复占用
        assert row['inbound'] == row['open_backorder_units'] - row['reorder_excluded_units']
    assert recomputed['duplicate_order_lines'] == 0


def test_late_delivery_recomputes_original_order_without_new_order_line():
    data = read_warehouse()
    recomputed = goods_receipt.evaluate(
        data['delivery_notes'], data['goods_receipts'], as_of=SNAPSHOT,
        forecasts=[], stock_rows=data['stock'])['recomputed']
    # DN-01、DN-09 晚到；重算只回到原补货单，不产生重复单据
    assert 'DN-01' in recomputed['late_notes'] and 'DN-09' in recomputed['late_notes']
    assert recomputed['order_count'] == len(set(recomputed['recomputed_orders']))
    assert recomputed['duplicate_order_lines'] == 0


def test_snapshot_is_deterministic_across_runs():
    first = run(3)
    second = run(3)
    assert first['metrics'] == second['metrics']
    assert first['rows'] == second['rows']
