from datetime import datetime


def in_year(orders, year):
    start, end = datetime(year, 1, 1), datetime(year, 12, 31)
    return [o for o in orders if start <= o["at"] <= end]


def in_month(orders, year, month):
    start = datetime(year, month, 1)
    end = datetime(year + month // 12, month % 12 + 1, 1)
    return [o for o in orders if start <= o["at"] < end]


def in_quarter(orders, year, quarter):
    start, end = datetime(year, 3 * quarter - 2, 1), datetime(year, 3 * quarter, 30)
    return [o for o in orders if start <= o["at"] <= end]
