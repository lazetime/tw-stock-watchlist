from __future__ import annotations

import logging
import smtplib
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from app.config import Settings
from app.constants import now_taipei_str
from app.fetchers.http_client import AsyncHttpClient

logger = logging.getLogger(__name__)


def _send_smtp_message(
    settings: Settings,
    subject: str,
    plain_text: str,
    html_body: str | None = None,
) -> tuple[bool, str]:
    sender = settings.gmail_sender.strip()
    password = settings.gmail_app_password.strip()
    recipients = settings.gmail_recipient_list

    if not sender or not password or not recipients:
        return False, "skipped:missing_credentials"

    try:
        if html_body is not None:
            msg: MIMEMultipart | MIMEText = MIMEMultipart("alternative")
            msg.attach(MIMEText(plain_text, "plain", "utf-8"))
            msg.attach(MIMEText(html_body, "html", "utf-8"))
        else:
            msg = MIMEText(plain_text, "plain", "utf-8")

        msg["Subject"] = str(Header(subject, "utf-8"))
        msg["From"] = sender
        msg["To"] = ", ".join(recipients)

        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
            smtp.login(sender, password)
            smtp.sendmail(sender, recipients, msg.as_string())
        return True, "sent"
    except Exception as exc:
        logger.error("Gmail SMTP 發送失敗：%s", exc)
        return False, f"failed:{exc}"


def send_gmail_report(
    settings: Settings,
    analysis_date: str,
    champion_stock: str,
    total_count: int,
    markdown_report: str,
    html_body: str,
) -> tuple[bool, str]:
    subject = f"📊 [台股盤後] {analysis_date} 🏆首選：{champion_stock} (共{total_count}檔評比)"
    return _send_smtp_message(settings, subject, markdown_report, html_body)


def send_gmail_failure_alert(
    settings: Settings,
    trade_date: str,
    stage: str,
    error_message: str,
) -> tuple[bool, str]:
    subject = f"⚠️ [台股盤後異常] {trade_date} 階段 {stage} 執行失敗"
    body = (
        f"台股盤後量化系統執行發生異常\n"
        f"交易日：{trade_date}\n"
        f"失敗階段：{stage}\n"
        f"發生時間：{now_taipei_str()}\n"
        f"錯誤訊息：\n{error_message}\n\n"
        f"請開啟本機網頁後台檢視執行紀錄並手動補跑：{settings.app_base_url}"
    )
    return _send_smtp_message(settings, subject, body, html_body=None)


async def send_line_push(
    client: AsyncHttpClient,
    token: str,
    user_id: str,
    message_text: str,
) -> tuple[bool, str]:
    clean_token = (token or "").strip()
    clean_uid = (user_id or "").strip()
    if not clean_token or not clean_uid:
        return False, "skipped:missing_credentials"

    safe_text = (
        (message_text[:4800] + "\n...(內容過長已截斷)")
        if len(message_text) > 4800
        else message_text
    )
    payload = {
        "to": clean_uid,
        "messages": [{"type": "text", "text": safe_text}],
    }
    status_code, resp_body = await client.post_json(
        "https://api.line.me/v2/bot/message/push",
        json_body=payload,
        headers={"Authorization": f"Bearer {clean_token}"},
        timeout=20.0,
        retries=2,
    )
    if status_code == 200:
        return True, "sent"
    logger.error("LINE Push 失敗 (HTTP %s): %s", status_code, resp_body)
    return False, f"failed:HTTP {status_code}: {str(resp_body)[:160]}"


async def test_notification_channels(
    settings: Settings,
    client: AsyncHttpClient,
) -> dict[str, str]:
    now_str = now_taipei_str()
    results: dict[str, str] = {}

    ok_gmail, gmail_detail = _send_smtp_message(
        settings,
        f"✅ [系統連線測試] 台股盤後量化系統 Gmail 通道測試 ({now_str})",
        f"Gmail 通道連線成功！\n測試時間：{now_str}\n網頁後台：{settings.app_base_url}",
    )
    if ok_gmail:
        results["gmail"] = f"✅ 成功（已寄至 {', '.join(settings.gmail_recipient_list)}）"
    elif gmail_detail.startswith("skipped"):
        results["gmail"] = "⚠️ 略過：尚未於 .env 設定 Gmail 帳號或應用程式密碼"
    else:
        results["gmail"] = f"❌ 失敗：{gmail_detail}"

    ok_line, line_detail = await send_line_push(
        client,
        settings.line_channel_access_token,
        settings.line_user_id,
        f"✅【LINE 推播通道連線成功】\n⏰ 時間：{now_str}\n🔗 後台：{settings.app_base_url}",
    )
    if ok_line:
        results["line"] = "✅ 成功"
    elif line_detail.startswith("skipped"):
        results["line"] = "⚠️ 略過：尚未於 .env 設定 LINE Token 或 User ID"
    else:
        results["line"] = f"❌ 失敗：{line_detail}"

    return results


test_notification_channels.__test__ = False  # type: ignore[attr-defined]
