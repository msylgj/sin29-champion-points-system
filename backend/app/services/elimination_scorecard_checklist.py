"""将个人淘汰赛分靶结果写成一组一表、无表头的 XLSX 核对表。"""
from io import BytesIO

from openpyxl import Workbook


ROUND_COLUMNS = ("1/64", "1/32", "1/16", "1/8", "1/4", "1/2", "bronze", "gold")


def _target_cell(target: str | None) -> int | str:
    if target is None:
        return 0
    # 分靶服务返回文字标签；仅独立靶号转为 Excel 数值。
    return int(target) if target.isdecimal() else target


def build_elimination_scorecard_checklist(cards: list[dict[str, str]]) -> bytes:
    """按分靶服务返回的排位顺序写入名次、两个空栏、八个轮次。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "手卡核对表"
    for rank, card in enumerate(cards, start=1):
        sheet.append((rank, None, None, *(_target_cell(card.get(key)) for key in ROUND_COLUMNS)))

    with BytesIO() as output:
        workbook.save(output)
        return output.getvalue()
