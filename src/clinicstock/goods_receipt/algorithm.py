from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict
from math import ceil


# ---------------------------------------------------------------------------
# 验收过账：同一验收凭证（同库点同凭证号）重试不得重复入库，修订按高版本生效
# ---------------------------------------------------------------------------

def _acceptance_key(row):
    return row.store, row.receipt


def _accepted_in_pieces(row):
    multiplier = row.pack if row.unit == 'case' else 1
    return row.accepted_units * multiplier, row.rejected_units * multiplier


def post_acceptances(receipts, *, as_of):
    """把验收凭证过账为入库记录。

    只有 ``posted <= as_of`` 且 ``day <= as_of`` 的凭证才生效；晚到凭证单独留证，
    不会进入当前周期库存。同一凭证重试（同修订）只入库一次；更高修订整体替换旧版本；
    同修订内容冲突时挂起（CHALLENGED_ACCEPTANCE），不入库等待人工裁决。
    """
    grouped = defaultdict(list)
    result = []
    for row in receipts:
        if row.posted > as_of or row.day > as_of:
            result.append(asdict(row) | {
                'reason': 'NOT_POSTED_AT_SNAPSHOT', 'posted_state': 'PENDING',
                'accepted_pieces': None, 'rejected_pieces': None, 'duplicate': False,
                'superseded': 0, 'counting_units': [row.unit],
            })
            continue
        if row.posted < row.day:
            result.append(asdict(row) | {
                'reason': 'POSTED_BEFORE_OCCURRENCE', 'posted_state': 'REJECTED',
                'accepted_pieces': None, 'rejected_pieces': None, 'duplicate': False,
                'superseded': 0, 'counting_units': [row.unit],
            })
            continue
        grouped[_acceptance_key(row)].append(row)

    for (store, receipt), rows in grouped.items():
        top_revision = max(item.revision for item in rows)
        winners = [item for item in rows if item.revision == top_revision]
        superseded = len(rows) - len(winners)
        distinct = {
            (item.note, item.sku, item.store, item.unit, item.accepted_units,
             item.rejected_units, item.day)
            for item in winners
        }
        if len(distinct) > 1:
            chosen = min(winners, key=lambda item: (
                item.posted, item.note, item.sku, item.day,
                item.accepted_units, item.rejected_units, item.unit))
            accepted_pieces = rejected_pieces = None
            state, reason = 'REJECTED', 'CHALLENGED_ACCEPTANCE'
            duplicates = len(winners) - 1
        else:
            chosen = winners[0]
            accepted_pieces, rejected_pieces = _accepted_in_pieces(chosen)
            duplicates = len(winners) - 1
            if duplicates:
                state, reason = 'POSTED', 'DUPLICATE_RETRY_IGNORED'
            else:
                state, reason = 'POSTED', 'ACCEPTED'
        result.append(asdict(chosen) | {
            'reason': reason, 'posted_state': state,
            'accepted_pieces': accepted_pieces, 'rejected_pieces': rejected_pieces,
            'duplicate': duplicates > 0, 'superseded': superseded,
            'counting_units': [chosen.unit],
        })
    return sorted(result, key=lambda row: (row['day'], row['store'], row['sku'],
                                           row['note'], row['receipt'], row['reason']))


def _posted_index(posting):
    index = defaultdict(list)
    for row in posting:
        if row['posted_state'] == 'POSTED':
            index[row['note']].append(row)
    return index


# ---------------------------------------------------------------------------
# 送货单结算：合格件数转现货，未到件数留作欠交，整箱散件混送/晚到/短装单独留证
# ---------------------------------------------------------------------------

def settle_delivery_notes(notes, receipts, *, as_of):
    posting = post_acceptances(receipts, as_of=as_of)
    posted = _posted_index(posting)
    known_notes = {note.note for note in notes}
    # 找不到送货单的验收凭证不得进入任何现货账户，隔离留证等待人工核对
    orphans = sorted(
        (row for row in posting
         if row['posted_state'] == 'POSTED' and row['note'] not in known_notes),
        key=lambda row: (row['store'], row['receipt']),
    )
    settled = []
    for note in notes:
        rows = [row for row in posted.get(note.note, []) if row['note'] in known_notes]
        accepted = sum(row['accepted_pieces'] for row in rows)
        rejected = sum(row['rejected_pieces'] for row in rows)
        backorder = max(0, note.ordered_units - accepted)
        over_delivered = max(0, accepted - note.ordered_units)
        # 同一张送货单可能分多次验收，整箱与散件混送要跨验收凭证识别
        units = sorted({unit for row in rows for unit in row['counting_units']})
        mixed = len(units) > 1
        first_day = min((row['day'] for row in rows), default=None)
        late = first_day is not None and first_day > note.due_day
        if accepted == 0:
            state = 'AWAITING_DELIVERY'
        elif backorder > 0:
            state = 'SHORT_SHIPPED'
        elif late:
            state = 'LATE_COMPLETE'
        else:
            state = 'COMPLETE'
        reasons = []
        if backorder > 0:
            reasons.append('BACKORDER_OPEN')
        if rejected > 0:
            reasons.append('REJECTED_ON_INSPECTION')
        if mixed:
            reasons.append('MIXED_CASE_AND_PIECE')
        if late:
            reasons.append('LATE_DELIVERY')
        if over_delivered:
            reasons.append('OVER_DELIVERY')
        if not reasons:
            reasons.append('DELIVERY_CLOSED')
        settled.append({
            'note': note.note, 'order_ref': note.order_ref, 'sku': note.sku, 'store': note.store,
            'pack': note.pack, 'case_cost': note.case_cost,
            'ordered_units': note.ordered_units, 'due_day': note.due_day,
            'received_day': first_day, 'accepted_units': accepted, 'rejected_units': rejected,
            'backorder_units': backorder, 'over_delivered_units': over_delivered,
            'counting_units': units, 'mixed_delivery': mixed, 'late_delivery': late,
            'state': state, 'reason': '+'.join(reasons),
        })
    return (
        sorted(settled, key=lambda row: (row['store'], row['sku'], row['note'])),
        posting,
        orphans,
    )


# ---------------------------------------------------------------------------
# 欠交处置：继续等还是转新单，取决于门诊用量能否撑到供应商补送
# ---------------------------------------------------------------------------

def daily_rate(forecast_total, horizon=7):
    if forecast_total is None:
        return None
    return forecast_total / horizon if horizon > 0 else None


def backorder_policy(settled, forecasts, *, wait_days=7, horizon=7):
    """对仍挂欠交的送货单给出 WAIT_BACKORDER / REORDER_NEW 决策。

    可用现货可支撑天数（runway）低于供应商补送等待窗 ``wait_days`` 时，门诊用量等不到，
    必须转新单，否则继续等欠交。等待会按整箱占用采购额度，转新单则释放该额度。
    没有可信预测（rate 为 None）时不臆造用量，默认继续等待并标记需人工核量。
    """
    if type(wait_days) is not int or wait_days < 1 or horizon < 1:
        raise ValueError('INVALID_BACKORDER_WAIT_WINDOW')
    forecast_lookup = {(row['store'], row['sku']): row.get('forecast_total') for row in forecasts}
    on_hand = defaultdict(int)
    for row in settled:
        on_hand[row['store'], row['sku']] += row['accepted_units']

    policies = []
    for row in settled:
        if row['backorder_units'] <= 0:
            continue
        rate = daily_rate(forecast_lookup.get((row['store'], row['sku'])), horizon)
        stock = on_hand[row['store'], row['sku']]
        if rate is None:
            decision, runway = 'WAIT_BACKORDER', None
            reason = 'FORECAST_UNAVAILABLE_MANUAL_REVIEW'
        elif rate <= 0:
            # 无可观测消耗，现货不会被用完：runway 视为无上限，用 null 表达以便严格 JSON 序列化
            decision, runway = 'WAIT_BACKORDER', None
            reason = 'NO_OBSERVED_CONSUMPTION'
        else:
            runway = stock / rate
            if runway < wait_days:
                decision, reason = 'REORDER_NEW', 'RUNWAY_SHORTER_THAN_WAIT'
            else:
                decision, reason = 'WAIT_BACKORDER', 'RUNWAY_COVERS_WAIT'
        waiting = decision == 'WAIT_BACKORDER'
        reserved_cases = ceil(row['backorder_units'] / row['pack']) if waiting else 0
        policies.append({
            'note': row['note'], 'order_ref': row['order_ref'], 'sku': row['sku'], 'store': row['store'],
            'backorder_units': row['backorder_units'], 'daily_demand_rate': rate,
            'available_on_hand': stock, 'runway_days': None if runway is None else round(runway, 2),
            'wait_days': wait_days, 'decision': decision, 'reason': reason,
            'reserved_cases': reserved_cases,
            'reserved_cost_cents': reserved_cases * row['case_cost'],
            'replacement_order_ref': (f'NR-{row["order_ref"]}' if not waiting else None),
        })
    return sorted(policies, key=lambda row: (row['store'], row['sku'], row['note']))


# ---------------------------------------------------------------------------
# 同单重算：晚到验收重算同一张补货单，转新单的欠交不得再次占用额度
# ---------------------------------------------------------------------------

def recompute_replenishment(stock_rows, settled, policies, *, as_of):
    """按验收后的真实现货重算补货请求。

    - 现货 ``on_hand`` 只累加本周期验收合格件数，未到欠交保留在送货单上；
    - 已决定转新单（REORDER_NEW）的欠交从在途供给中剔除，避免同一批货被重复占用；
    - 晚到验收改变的是原 ``order_ref`` 同一张补货单，不产生重复单据行。
    """
    accepted = defaultdict(int)
    outstanding = defaultdict(int)
    affected_orders = set()
    late_notes = []
    for row in settled:
        key = row['store'], row['sku']
        accepted[key] += row['accepted_units']
        outstanding[key] += row['backorder_units']
        affected_orders.add(row['order_ref'])
        if row['late_delivery']:
            late_notes.append(row['note'])

    excluded = defaultdict(int)
    for policy in policies:
        if policy['decision'] == 'REORDER_NEW':
            excluded[policy['store'], policy['sku']] += policy['backorder_units']

    requests = []
    for row in stock_rows:
        key = row['store'], row['sku']
        effective_inbound = max(0, outstanding[key] - excluded[key])
        requests.append({
            **row,
            'on_hand': row['on_hand'] + accepted[key],
            'inbound': effective_inbound,
            'accepted_units': accepted[key],
            'open_backorder_units': outstanding[key],
            'reorder_excluded_units': excluded[key],
            'source_orders': sorted(
                {note['order_ref'] for note in settled
                 if (note['store'], note['sku']) == key}),
        })
    recomputed_orders = sorted(affected_orders)
    return {
        'as_of': as_of,
        'requests': requests,
        'recomputed_orders': recomputed_orders,
        'late_notes': sorted(late_notes),
        'order_count': len(recomputed_orders),
        'duplicate_order_lines': 0,
    }
