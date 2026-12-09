from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import quote

from app.constants import GEMINI_SYSTEM_INSTRUCTION
from app.fetchers.http_client import AsyncHttpClient, FetchError

logger = logging.getLogger(__name__)

_VALID_KEYWORDS = ("hydrogen", "neon", "argon", "carbon", "flash", "pro")
_EXCLUDED_KEYWORDS = ("image", "audio", "tts", "live")


class GeminiError(Exception):
    """Raised when all Gemini models fail to generate a report."""


def _model_priority_score(name: str) -> int:
    if "hydrogen" in name:
        return 12
    if "flash" in name and "lite" not in name:
        return 10
    if any(kw in name for kw in ("neon", "pro", "argon")):
        return 7
    return 4


async def fetch_available_models(client: AsyncHttpClient, api_key: str) -> list[str]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models?key={quote(api_key, safe='')}"
    try:
        data = await client.get_json(url, timeout=15.0, retries=2)
    except FetchError as exc:
        logger.warning("動態取得 Gemini 模型清單失敗：%s", exc)
        return []

    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        return []

    names: list[str] = []
    for m in data["models"]:
        if not isinstance(m, dict):
            continue
        methods = m.get("supportedGenerationMethods") or []
        if "generateContent" not in methods:
            continue
        name = str(m.get("name", "")).replace("models/", "").strip()
        if not name:
            continue
        if any(kw in name for kw in _VALID_KEYWORDS) and not any(ex in name for ex in _EXCLUDED_KEYWORDS):
            names.append(name)

    names.sort(key=_model_priority_score, reverse=True)
    return names


async def generate_report_with_fallback(
    client: AsyncHttpClient,
    api_key: str,
    primary_models: list[str],
    payload_json: str,
    timeout_s: float = 120.0,
    retry_delay_s: float = 3.0,
) -> tuple[str, str]:
    if not api_key or not api_key.strip():
        raise GeminiError("尚未設定 GEMINI_API_KEY")

    dynamic_models = await fetch_available_models(client, api_key)
    seen: set[str] = set()
    all_models: list[str] = []
    for m in [*primary_models, *dynamic_models]:
        if m and m not in seen:
            seen.add(m)
            all_models.append(m)

    if not all_models:
        raise GeminiError("無可用的 Gemini 模型")

    request_body: dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": GEMINI_SYSTEM_INSTRUCTION}]},
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "text": (
                            "請依據以下今日大盤（含近 5 日法人、融資增減與融資維持率）"
                            "與雙軌觀察股（核心觀察＋全市場海選＋個股本益比與產業合理性＋當日重大訊息）"
                            "的盤後量化數據，進行橫向評比並選出首選標的：\n"
                            f"<market_data>\n{payload_json}\n</market_data>"
                        )
                    }
                ],
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": 6500,
        },
    }

    last_error = ""
    primary_set = set(primary_models)

    for model_name in all_models:
        endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
            f"?key={quote(api_key, safe='')}"
        )
        max_attempts = 3 if model_name in primary_set else 2
        for attempt in range(1, max_attempts + 1):
            logger.info("呼叫 Gemini 模型 [%s]（第 %d/%d 次）", model_name, attempt, max_attempts)
            status_code, resp_data = await client.post_json(
                endpoint,
                json_body=request_body,
                timeout=timeout_s,
                retries=1,
            )
            if status_code == 200 and isinstance(resp_data, dict):
                candidates = resp_data.get("candidates") or []
                if candidates and isinstance(candidates[0], dict):
                    parts = ((candidates[0].get("content") or {}).get("parts")) or []
                    if parts and isinstance(parts[0], dict) and parts[0].get("text"):
                        output_text = str(parts[0]["text"]).strip()
                        if output_text:
                            logger.info("Gemini 模型 [%s] 成功產出報告", model_name)
                            return output_text, model_name

            snippet = str(resp_data)[:240]
            last_error = f"[{model_name}] HTTP {status_code}: {snippet}"
            logger.warning("Gemini 呼叫失敗 -> %s", last_error)

            if status_code in (0, 429, 500, 502, 503, 504):
                if attempt < max_attempts:
                    await asyncio.sleep(retry_delay_s * attempt)
                    continue
            break

    raise GeminiError(f"所有可用模型皆呼叫失敗，最後錯誤訊息：{last_error}")
