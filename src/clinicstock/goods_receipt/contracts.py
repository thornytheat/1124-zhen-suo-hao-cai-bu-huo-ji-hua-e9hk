from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


class InvalidRow(ValueError):
    def __init__(self, field: str, code: str):
        super().__init__(f'{field}: {code}')
        self.field = field
        self.code = code


def integer(row: Mapping, key: str, low: int, high: int, field: str) -> int:
    value = row.get(key)
    if type(value) is not int:
        raise InvalidRow(field, 'EXPECTED_INTEGER')
    if not low <= value <= high:
        raise InvalidRow(field, 'OUT_OF_RANGE')
    return value


def text(row: Mapping, key: str, field: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise InvalidRow(field, 'EXPECTED_NONEMPTY_TEXT')
    if len(value.strip()) > 80:
        raise InvalidRow(field, 'TEXT_TOO_LONG')
    return value.strip()


@dataclass(frozen=True, slots=True)
class DeliveryNote:
    """供应商送货单：记录下单（承诺）数量，验收前不构成任何可用库存。"""
    note: str
    order_ref: str
    sku: str
    store: str
    pack: int
    case_cost: int
    ordered_units: int
    due_day: int


@dataclass(frozen=True, slots=True)
class GoodsReceipt:
    """到货验收凭证：只有验收合格（accepted）的件数才允许转入现货。"""
    note: str
    sku: str
    store: str
    receipt: str
    day: int
    posted: int
    revision: int
    unit: str
    pack: int
    accepted_units: int
    rejected_units: int


def parse_note(values: Mapping[str, Any]) -> DeliveryNote:
    if not isinstance(values, Mapping):
        raise InvalidRow('goods_receipt.note', 'EXPECTED_OBJECT')
    return DeliveryNote(
        note=text(values, 'note', 'goods_receipt.note.note'),
        order_ref=text(values, 'order_ref', 'goods_receipt.note.order_ref'),
        sku=text(values, 'sku', 'goods_receipt.note.sku'),
        store=text(values, 'store', 'goods_receipt.note.store'),
        pack=integer(values, 'pack', 1, 1000, 'goods_receipt.note.pack'),
        case_cost=integer(values, 'case_cost', 1, 100000, 'goods_receipt.note.case_cost'),
        ordered_units=integer(values, 'ordered_units', 1, 100000, 'goods_receipt.note.ordered_units'),
        due_day=integer(values, 'due_day', 0, 10000000, 'goods_receipt.note.due_day'),
    )


def parse_receipt(values: Mapping[str, Any]) -> GoodsReceipt:
    if not isinstance(values, Mapping):
        raise InvalidRow('goods_receipt.receipt', 'EXPECTED_OBJECT')
    receipt = GoodsReceipt(
        note=text(values, 'note', 'goods_receipt.receipt.note'),
        sku=text(values, 'sku', 'goods_receipt.receipt.sku'),
        store=text(values, 'store', 'goods_receipt.receipt.store'),
        receipt=text(values, 'receipt', 'goods_receipt.receipt.receipt'),
        day=integer(values, 'day', 0, 10000000, 'goods_receipt.receipt.day'),
        posted=integer(values, 'posted', 0, 10000000, 'goods_receipt.receipt.posted'),
        revision=integer(values, 'revision', 1, 99, 'goods_receipt.receipt.revision'),
        unit=text(values, 'unit', 'goods_receipt.receipt.unit'),
        pack=integer(values, 'pack', 1, 1000, 'goods_receipt.receipt.pack'),
        accepted_units=integer(values, 'accepted_units', 0, 100000, 'goods_receipt.receipt.accepted_units'),
        rejected_units=integer(values, 'rejected_units', 0, 100000, 'goods_receipt.receipt.rejected_units'),
    )
    if receipt.unit not in ('piece', 'case'):
        raise InvalidRow('goods_receipt.receipt.unit', 'UNSUPPORTED_COUNTING_UNIT')
    if receipt.accepted_units == 0 and receipt.rejected_units == 0:
        raise InvalidRow('goods_receipt.receipt.accepted_units', 'EMPTY_ACCEPTANCE')
    return receipt
