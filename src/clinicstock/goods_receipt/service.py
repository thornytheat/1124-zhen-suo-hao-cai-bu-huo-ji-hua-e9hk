from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from typing import Any

from .algorithm import backorder_policy, recompute_replenishment, settle_delivery_notes
from .contracts import (
    DeliveryNote,
    GoodsReceipt,
    InvalidRow,
    parse_note,
    parse_receipt,
)


@dataclass(frozen=True, slots=True)
class RowRejection:
    line: int
    field: str
    code: str


def _validate(rows, parser, label):
    accepted, rejected = [], []
    for line, raw in enumerate(rows, 1):
        try:
            accepted.append(parser(raw))
        except InvalidRow as issue:
            rejected.append(RowRejection(line, issue.field, issue.code))
    return accepted, rejected


def validate(notes: Iterable[Mapping[str, Any]], receipts: Iterable[Mapping[str, Any]]):
    good_notes, bad_notes = _validate(notes, parse_note, 'note')
    good_receipts, bad_receipts = _validate(receipts, parse_receipt, 'receipt')
    return good_notes, good_receipts, [asdict(item) for item in bad_notes + bad_receipts]


def evaluate(notes: Iterable[Mapping[str, Any]], receipts: Iterable[Mapping[str, Any]],
             *, as_of: int, forecasts=None, stock_rows=None, wait_days: int = 7,
             horizon: int = 7) -> dict:
    """送货验收主入口：逐行隔离字段错误，返回结算、欠交处置与重算证据。"""
    good_notes, good_receipts, errors = validate(notes, receipts)
    settled, posting, orphans = settle_delivery_notes(good_notes, good_receipts, as_of=as_of)
    policies = backorder_policy(settled, forecasts or [], wait_days=wait_days, horizon=horizon)
    recomputed = None
    if stock_rows is not None:
        recomputed = recompute_replenishment(stock_rows, settled, policies, as_of=as_of)
    return {
        'records': settled,
        'posting': posting,
        'orphans': orphans,
        'policies': policies,
        'recomputed': recomputed,
        'accepted_count': len(good_receipts),
        'note_count': len(good_notes),
        'rejected_count': len(errors),
        'errors': errors,
    }


from .acceptance_ledger import acceptance_balance
