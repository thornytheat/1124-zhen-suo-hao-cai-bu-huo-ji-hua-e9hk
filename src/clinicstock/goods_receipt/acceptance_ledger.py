from collections import Counter, defaultdict


def acceptance_balance(evaluated):
    """送货验收守恒核对：合格件数、欠交与在途占用必须可逐单勾稽。

    入库件数只来自验收合格件数，与门诊领用流水完全分账，互不进入对方的用量基数。
    """
    posted_documents = set()
    duplicate_posts = 0
    accepted_total = 0
    rejected_total = 0
    orphan_keys = {(row['store'], row['receipt']) for row in evaluated.get('orphans', [])}
    by_account = defaultdict(lambda: {
        'ordered': 0, 'accepted': 0, 'rejected': 0, 'backorder': 0,
        'over_delivered': 0, 'notes': 0,
    })

    for row in evaluated['posting']:
        if row['posted_state'] == 'POSTED':
            document = row['store'], row['receipt']
            if document in posted_documents:
                raise ValueError('DOUBLE_POSTED_ACCEPTANCE')
            posted_documents.add(document)
            if row['duplicate']:
                duplicate_posts += 1
            # 无送货单可勾稽的验收凭证被隔离，不计入可转现货的合格总量
            if document in orphan_keys:
                continue
            accepted_total += row['accepted_pieces']
            rejected_total += row['rejected_pieces']

    conservation_ok = True
    note_states = Counter()
    for note in evaluated['records']:
        account = note['store'], note['sku']
        bucket = by_account[account]
        bucket['notes'] += 1
        bucket['ordered'] += note['ordered_units']
        bucket['accepted'] += note['accepted_units']
        bucket['rejected'] += note['rejected_units']
        bucket['backorder'] += note['backorder_units']
        bucket['over_delivered'] += note['over_delivered_units']
        note_states[note['state']] += 1
        # 合格 + 欠交 = 下单（无超送时），整箱散件混送不影响件数守恒
        expected_backorder = max(0, note['ordered_units'] - note['accepted_units'])
        if note['backorder_units'] != expected_backorder:
            conservation_ok = False

    ledgers = []
    for (store, sku), bucket in sorted(by_account.items()):
        ledgers.append({'store': store, 'sku': sku, **bucket,
                        'balance_ok': bucket['accepted'] + bucket['backorder']
                        == bucket['ordered'] + bucket['over_delivered']})
        if not ledgers[-1]['balance_ok']:
            conservation_ok = False

    recomputed = evaluated.get('recomputed')
    recompute_ok = None
    if recomputed is not None:
        # 重算后现货增量必须等于验收合格总量，且不产生重复单据行
        recompute_ok = (
            sum(row['accepted_units'] for row in recomputed['requests']) == accepted_total
            and recomputed['duplicate_order_lines'] == 0
        )

    return {
        'acceptance_ledgers': ledgers,
        'posted_acceptance_documents': len(posted_documents),
        'duplicate_retry_documents': duplicate_posts,
        'accepted_pieces_total': accepted_total,
        'rejected_pieces_total': rejected_total,
        'open_backorder_pieces': sum(row['backorder_units'] for row in evaluated['records']),
        'quarantined_orphan_documents': len(orphan_keys),
        'note_states': dict(note_states),
        'field_failures': evaluated['rejected_count'],
        'conservation_ok': conservation_ok and not orphan_keys,
        'recompute_ok': recompute_ok,
        # 入库与门诊领用分账：验收环节不产出任何临床消耗件数
        'clinical_consumption_pieces': 0,
    }
