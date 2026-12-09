from __future__ import annotations

import html as html_lib
import re
from typing import Any


def extract_champion_stock(
    markdown_report: str,
    watchlist_stocks: list[dict[str, Any]] | None = None,
) -> str:
    if not markdown_report:
        return "無明確首選"

    lines = markdown_report.splitlines()
    for line in lines:
        clean = line.replace("**", "").replace("[", "").replace("]", "").strip()
        if "首選冠軍" in clean:
            match = re.search(r"首選冠軍\s*[：:]\s*([0-9]{4,6}\s*[^\s（\(\|\n\-—]+)", clean)
            if match and match.group(1):
                return match.group(1).strip()[:22]

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [
                c.replace("**", "").replace("[", "").replace("]", "").strip()
                for c in stripped.split("|")[1:-1]
            ]
            if len(cells) >= 2 and cells[0] == "1" and cells[1]:
                rank1 = re.split(r"[（\(]", cells[1])[0].strip()
                if rank1:
                    return rank1[:22]

    if watchlist_stocks:
        for stock in watchlist_stocks:
            code = str(stock.get("code", "")).strip()
            name = str(stock.get("name", "")).strip()
            if code and code in markdown_report:
                return f"{code} {name}".strip()[:20]

    return "無明確首選"


def _format_inline_md(text: str) -> str:
    escaped = html_lib.escape(text, quote=True)
    return re.sub(r"\*\*(.*?)\*\*", r'<strong style="color: #111827;">\1</strong>', escaped)


def render_email_html(
    markdown_report: str,
    report_url: str,
    model_used: str = "gemini-4-hydrogen",
) -> str:
    lines = markdown_report.splitlines()
    parts: list[str] = [
        '<div style="font-family: -apple-system, BlinkMacSystemFont, \'Segoe UI\', Roboto, '
        '\'Microsoft JhengHei\', sans-serif; color: #1f2937; line-height: 1.65; '
        'max-width: 1000px; margin: 0 auto; padding: 16px;">'
    ]
    in_table = False
    in_list = False

    for raw_line in lines:
        line = raw_line.strip()

        if line.startswith("|") and line.endswith("|"):
            if in_list:
                parts.append("</ul>")
                in_list = False
            if re.sub(r"[\|\-\:\s]", "", line) == "":
                continue
            cells = [_format_inline_md(c.strip()) for c in line.split("|")[1:-1]]
            if not in_table:
                parts.append(
                    '<table style="width: 100%; border-collapse: collapse; margin: 14px 0; font-size: 13px;">'
                )
                parts.append('<thead><tr style="background-color: #1e3a8a; color: #ffffff;">')
                for c in cells:
                    parts.append(
                        f'<th style="padding: 8px 10px; border: 1px solid #d1d5db; text-align: left;">{c}</th>'
                    )
                parts.append("</tr></thead><tbody>")
                in_table = True
            else:
                parts.append('<tr style="background-color: #ffffff;">')
                for c in cells:
                    parts.append(
                        f'<td style="padding: 8px 10px; border: 1px solid #d1d5db;">{c}</td>'
                    )
                parts.append("</tr>")
            continue
        elif in_table:
            parts.append("</tbody></table>")
            in_table = False

        if line.startswith("* ") or line.startswith("- "):
            if not in_list:
                parts.append('<ul style="padding-left: 20px; margin: 8px 0;">')
                in_list = True
            parts.append(f'<li style="margin-bottom: 6px;">{_format_inline_md(line[2:])}</li>')
            continue
        elif in_list:
            parts.append("</ul>")
            in_list = False

        if line.startswith("### "):
            parts.append(
                '<h3 style="color: #1e3a8a; border-bottom: 2px solid #e5e7eb; padding-bottom: 4px; '
                f'margin-top: 22px; margin-bottom: 10px; font-size: 16px;">{_format_inline_md(line[4:])}</h3>'
            )
        elif line.startswith("📊"):
            parts.append(
                '<div style="background-color: #eff6ff; border-left: 4px solid #2563eb; '
                'padding: 12px 16px; font-size: 17px; font-weight: bold; color: #1e40af; '
                f'margin-bottom: 16px;">{_format_inline_md(line)}</div>'
            )
        elif line == "---":
            parts.append('<hr style="border: none; border-top: 1px solid #e5e7eb; margin: 16px 0;">')
        elif line == "":
            parts.append('<div style="height: 6px;"></div>')
        else:
            parts.append(f'<p style="margin: 6px 0;">{_format_inline_md(line)}</p>')

    if in_table:
        parts.append("</tbody></table>")
    if in_list:
        parts.append("</ul>")

    safe_url = html_lib.escape(report_url, quote=True)
    safe_model = html_lib.escape(model_used, quote=True)
    parts.append('<hr style="border: none; border-top: 1px solid #e5e7eb; margin: 24px 0 12px 0;">')
    parts.append(
        f'<p style="font-size: 12px; color: #6b7280;">此報告由台股盤後量化分析系統 × {safe_model} 自動生成。'
        f'<a href="{safe_url}" style="color: #2563eb;">點此開啟本機網頁檢視完整紀錄</a></p>'
    )
    parts.append("</div>")
    return "".join(parts)


def convert_markdown_to_line_digest_body(md_text: str) -> str:
    lines = md_text.splitlines()
    out_lines: list[str] = []
    current_section = 0
    table_row_count = 0
    omitted_rows = 0
    in_mops_sublist = False

    for raw_line in lines:
        line = raw_line.strip()
        if line.startswith("📊") or line == "---":
            continue

        if line.startswith("### "):
            if current_section == 3 and omitted_rows > 0:
                out_lines.append(
                    f"  ...（第 6～{5 + omitted_rows} 名共 {omitted_rows} 檔評比已折疊，詳見 Gmail 總表）"
                )
                omitted_rows = 0
            title_text = line[4:].replace("**", "").strip()
            in_mops_sublist = False
            if title_text.startswith("1."):
                current_section = 1
                out_lines.append(f"\n【{title_text}】")
            elif title_text.startswith("2."):
                current_section = 2
                out_lines.append(f"\n【{title_text}】")
            elif title_text.startswith("3."):
                current_section = 3
                out_lines.append("\n【3. 量化評比前 5 強精選】")
            elif title_text.startswith("4."):
                current_section = 4
                out_lines.append("\n【4. 觀察股當日重大訊息掃描】")
            else:
                current_section = 99
                out_lines.append(f"\n【{title_text}】")
            continue

        if current_section == 3 and line.startswith("|") and line.endswith("|"):
            if re.sub(r"[\|\-\:\s]", "", line) == "":
                continue
            cells = [c.replace("**", "").strip() for c in line.split("|")[1:-1]]
            if not cells or cells[0] == "排名":
                continue

            table_row_count += 1
            if table_row_count <= 5:
                def cell(idx: int) -> str:
                    return cells[idx] if idx < len(cells) else ""

                rank = cell(0) or str(table_row_count)
                stock = cell(1)
                source = cell(2)
                pe_info = cell(4)
                price = cell(5)
                bias = cell(6)
                streak = cell(7)
                ratio = cell(8)
                grade = cell(10)
                note = cell(11)
                out_lines.append(
                    f"#{rank} {stock} [{source}] 【{grade}】\n"
                    f"  • 價位：{price}（乖離 {bias}）｜PE：{pe_info}\n"
                    f"  • 投信：{streak}｜{ratio}\n"
                    f"  • 診斷：{note}"
                )
            else:
                omitted_rows += 1
            continue

        if current_section == 3 and omitted_rows > 0 and not line.startswith("|"):
            out_lines.append(
                f"  ...（第 6～{5 + omitted_rows} 名共 {omitted_rows} 檔評比已折疊，詳見 Gmail 總表）"
            )
            omitted_rows = 0

        if current_section == 4:
            if "避雷警示" in line:
                in_mops_sublist = False
                continue
            if "重大訊息掃描" in line:
                in_mops_sublist = True
            elif not in_mops_sublist:
                continue

        clean_line = line.replace("**", "")
        if clean_line.startswith("* "):
            clean_line = "• " + clean_line[2:]
        out_lines.append(clean_line)

    if omitted_rows > 0:
        out_lines.append(
            f"  ...（第 6～{5 + omitted_rows} 名共 {omitted_rows} 檔評比已折疊，詳見 Gmail 總表）"
        )

    joined = "\n".join(out_lines)
    return re.sub(r"\n{3,}", "\n\n", joined).strip()


def render_line_digest(
    analysis_date: str,
    champion_stock: str,
    total_count: int,
    markdown_report: str,
    report_url: str,
) -> str:
    header = (
        f"📊【台股盤後量化精華快報】 {analysis_date}\n"
        f"🏆 今日首選冠軍：{champion_stock}（共 {total_count} 檔評比）\n"
        "━━━━━━━━━━━━━━━━\n\n"
    )
    footer = (
        "\n\n━━━━━━━━━━━━━━━━\n"
        f"📄 完整 {total_count} 檔明細與避雷清單已寄至 Gmail\n"
        f"🔗 本機報表：{report_url}"
    )
    suffix_note = "\n...(其餘明細請見 Gmail 完整報告)"
    digest_body = convert_markdown_to_line_digest_body(markdown_report)

    max_body_len = 4500 - len(header) - len(footer)
    if len(digest_body) > max_body_len:
        cut_len = max(0, max_body_len - len(suffix_note))
        safe_body = digest_body[:cut_len] + suffix_note
    else:
        safe_body = digest_body
    return header + safe_body + footer
