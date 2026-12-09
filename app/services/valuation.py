from __future__ import annotations

from typing import Any

from app.constants import MISSING_LABEL


def compute_industry_avg_pe(
    capitals_map: dict[str, dict[str, Any]],
    pe_map: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    industry_lists: dict[str, list[float]] = {}
    for code, info in capitals_map.items():
        ind = info.get("industry")
        pe_obj = pe_map.get(code)
        if not ind or not pe_obj:
            continue
        pe_val = pe_obj.get("pe")
        if pe_val is not None and 0 < float(pe_val) <= 150:
            industry_lists.setdefault(ind, []).append(float(pe_val))

    avg_map: dict[str, dict[str, Any]] = {}
    for ind, vals in industry_lists.items():
        if vals:
            avg_map[ind] = {
                "avg_pe": round(sum(vals) / len(vals), 2),
                "sample_count": len(vals),
            }
    return avg_map


def evaluate_stock_pe_reasonableness(
    pe_data: dict[str, Any] | None,
    industry_name: str,
    industry_avg_obj: dict[str, Any] | None,
) -> dict[str, Any]:
    ind = industry_name or MISSING_LABEL
    avg_pe = industry_avg_obj["avg_pe"] if (industry_avg_obj and industry_avg_obj.get("avg_pe")) else MISSING_LABEL

    if not pe_data or not pe_data.get("has_record"):
        return {
            "industry": ind,
            "stock_pe": MISSING_LABEL,
            "industry_avg_pe": avg_pe,
            "pe_ratio_vs_industry": MISSING_LABEL,
            "valuation_status": MISSING_LABEL,
        }

    stock_pe = pe_data.get("pe")
    if stock_pe is None or float(stock_pe) <= 0:
        res: dict[str, Any] = {
            "industry": ind,
            "stock_pe": "N/A (官方標註無PE/虧損)",
            "industry_avg_pe": avg_pe,
            "pe_ratio_vs_industry": "N/A",
            "valuation_status": "無本益比數據（需留意基本面轉機）",
        }
    elif not industry_avg_obj or not industry_avg_obj.get("avg_pe") or float(industry_avg_obj["avg_pe"]) <= 0:
        res = {
            "industry": ind,
            "stock_pe": float(stock_pe),
            "industry_avg_pe": MISSING_LABEL,
            "pe_ratio_vs_industry": MISSING_LABEL,
            "valuation_status": f"本益比 {stock_pe} 倍（同業基準不足）",
        }
    else:
        ratio = round(float(stock_pe) / float(industry_avg_obj["avg_pe"]), 2)
        if ratio < 0.85:
            status = f"低估/具安全邊際（低於同業均值的 {round((1 - ratio) * 100)}%）"
        elif ratio <= 1.25:
            status = "合理區間（貼近同業均值）"
        elif ratio <= 1.60:
            status = f"偏高/溢價反映成長（高於同業 {round((ratio - 1) * 100)}%）"
        else:
            status = f"高估/估值過熱警戒（大幅高於同業 {round((ratio - 1) * 100)}%）"
        res = {
            "industry": ind,
            "stock_pe": float(stock_pe),
            "industry_avg_pe": float(industry_avg_obj["avg_pe"]),
            "industry_sample_count": int(industry_avg_obj.get("sample_count", 0)),
            "pe_ratio_vs_industry": f"{ratio}x",
            "valuation_status": status,
        }

    res["pb_ratio"] = pe_data.get("pb") if pe_data.get("pb") is not None else MISSING_LABEL
    res["dividend_yield_pct"] = pe_data.get("yield_pct") or 0.0
    return res
