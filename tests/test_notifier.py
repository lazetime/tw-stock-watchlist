import json
from unittest.mock import MagicMock, patch

import httpx
import pytest
import respx

from app.config import Settings
from app.fetchers.http_client import AsyncHttpClient
from app.services.notifier import (
    send_gmail_failure_alert,
    send_gmail_report,
    send_line_push,
    test_notification_channels,
)


def test_gmail_smtp_report_and_failure_alert():
    settings = Settings(
        gmail_sender="sender@gmail.com",
        gmail_app_password="abcd efgh ijkl mnop",
        gmail_recipient="a@gmail.com, b@gmail.com",
    )
    mock_smtp = MagicMock()
    with patch("smtplib.SMTP_SSL") as smtp_cls:
        smtp_cls.return_value.__enter__.return_value = mock_smtp
        ok, status = send_gmail_report(
            settings, "2026-12-04", "6271 同欣電", 16, "# md", "<html>ok</html>"
        )
        assert ok is True and status == "sent"
        mock_smtp.login.assert_called_once_with("sender@gmail.com", "abcd efgh ijkl mnop")
        assert mock_smtp.sendmail.call_args[0][1] == ["a@gmail.com", "b@gmail.com"]

        ok2, status2 = send_gmail_failure_alert(settings, "2026-12-04", "fetch", "TWSE T86 503")
        assert ok2 is True and status2 == "sent"

    empty_settings = Settings(gmail_sender="", gmail_app_password="", gmail_recipient="")
    ok_skip, status_skip = send_gmail_report(
        empty_settings, "2026-12-04", "6271 同欣電", 16, "# md", "<html>ok</html>"
    )
    assert ok_skip is False and "skipped" in status_skip


@pytest.mark.asyncio
async def test_line_push_truncates_and_channel_tester():
    async with AsyncHttpClient(base_backoff=0.01) as client:
        ok_skip, status_skip = await send_line_push(client, "", "", "hello")
        assert ok_skip is False and "skipped" in status_skip

        with respx.mock:
            route = respx.post("https://api.line.me/v2/bot/message/push").mock(
                return_value=httpx.Response(200, json={})
            )
            ok, status = await send_line_push(client, "tok", "U123", "A" * 6000)
            assert ok is True and status == "sent"
            sent_body = json.loads(route.calls[0].request.content.decode("utf-8"))
            assert len(sent_body["messages"][0]["text"]) <= 4850

            settings = Settings(
                gmail_sender="sender@gmail.com",
                gmail_app_password="pw",
                gmail_recipient="sender@gmail.com",
                line_channel_access_token="tok",
                line_user_id="U123",
            )
            with patch("smtplib.SMTP_SSL") as smtp_cls:
                smtp_cls.return_value.__enter__.return_value = MagicMock()
                res = await test_notification_channels(settings, client)
            assert res["gmail"].startswith("✅")
            assert res["line"].startswith("✅")
