"""Async REST adapter for POST /v1/systemone. One shared httpx client."""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol, TypeVar

import httpx
from loguru import logger
from pydantic import ValidationError

from app.config import Settings, get_settings
from app.integrations.jev.exceptions import (
    JevAuthError,
    JevError,
    JevInvalidResponse,
    JevRateLimited,
    JevTimeout,
    JevUnavailable,
)
from app.integrations.jev.models import (
    JevCandidate,
    JevProviderResponse,
    JevRequestSkuResponse,
)
from app.integrations.jev.prompts import (
    BINDING_AMBIGUOUS,
    BINDING_NONE,
    build_batch_questions,
    build_batch_state,
    build_questions,
    build_request_sku_questions,
    build_request_sku_state,
    build_state,
)

_MAX_RESPONSE_BYTES = 256_000
_RETRY_STATUSES = {408, 429, 500, 502, 503, 504}

_T = TypeVar("_T")


class JevClientProtocol(Protocol):
    async def classify_supplier_message(
        self,
        *,
        message_text: str,
        candidates: Sequence[JevCandidate],
        correlation_id: str,
    ) -> JevProviderResponse:
        ...

    async def classify_request_sku_line(
        self,
        *,
        client_line: str,
        candidates: Sequence[dict[str, str]],
        correlation_id: str,
    ) -> JevRequestSkuResponse:
        ...


def _decimal_map(raw: object) -> dict[str, Decimal]:
    if not isinstance(raw, dict):
        raise JevInvalidResponse()
    parsed: dict[str, Decimal] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            raise JevInvalidResponse()
        try:
            parsed[key] = Decimal(str(value))
        except (InvalidOperation, ValueError):
            raise JevInvalidResponse() from None
    return parsed


class HttpJevClient:
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        timeout = httpx.Timeout(
            self._settings.jev_timeout_seconds,
            connect=min(1.0, self._settings.jev_timeout_seconds),
        )
        self._http = httpx.AsyncClient(timeout=timeout, transport=transport)
        self._semaphore = asyncio.Semaphore(max(1, self._settings.jev_max_concurrency))

    async def aclose(self) -> None:
        await self._http.aclose()

    async def classify_supplier_message(
        self,
        *,
        message_text: str,
        candidates: Sequence[JevCandidate],
        correlation_id: str,
    ) -> JevProviderResponse:
        del correlation_id  # local only; not sent to the provider
        settings = self._settings
        candidate_list = list(candidates)
        questions: dict[str, Any] = build_questions(candidate_list)
        payload: dict[str, Any] = {
            "state": build_state(message_text, candidate_list),
            "model": settings.jev_model,
            "questions": questions,
        }
        binding_question = questions["binding"]
        if not isinstance(binding_question, dict):
            raise JevInvalidResponse()
        criteria = binding_question.get("criteria")
        if not isinstance(criteria, dict):
            raise JevInvalidResponse()
        allowed_binding = {str(key) for key in criteria}
        return await self._post_with_retries(
            payload,
            lambda data: _parse_success(data, allowed_binding),
        )

    async def classify_supplier_lines(
        self,
        *,
        lines: Mapping[int, str],
        candidates: Sequence[JevCandidate],
        correlation_id: str,
    ) -> dict[int, JevProviderResponse | JevInvalidResponse]:
        """One request for many lines: shared candidate state, per-line questions.

        A malformed answer for one line is returned as ``JevInvalidResponse``
        for that line only; other lines keep their answers. Transport errors
        raise for the whole chunk, like the single-message call.
        """
        del correlation_id  # local only; not sent to the provider
        settings = self._settings
        candidate_list = list(candidates)
        line_nos = list(lines.keys())
        questions = build_batch_questions(line_nos, candidate_list)
        payload: dict[str, Any] = {
            "state": build_batch_state(lines, candidate_list),
            "model": settings.jev_model,
            "questions": questions,
        }
        first_binding = questions[f"binding_line_{line_nos[0]}"]
        criteria = first_binding.get("criteria")
        if not isinstance(criteria, dict):
            raise JevInvalidResponse()
        allowed_binding = {str(key) for key in criteria}
        return await self._post_with_retries(
            payload,
            lambda data: _parse_batch_success(
                data, line_nos, allowed_binding, settings.jev_price_threshold
            ),
        )

    async def classify_request_sku_line(
        self,
        *,
        client_line: str,
        candidates: Sequence[dict[str, str]],
        correlation_id: str,
    ) -> JevRequestSkuResponse:
        del correlation_id
        settings = self._settings
        sku_keys = [str(row["sku_key"]) for row in candidates if row.get("sku_key")]
        if not sku_keys:
            raise JevInvalidResponse()
        questions = build_request_sku_questions(list(candidates))
        payload: dict[str, Any] = {
            "state": build_request_sku_state(client_line=client_line, candidates=candidates),
            "model": settings.jev_model,
            "questions": questions,
        }
        allowed = set(sku_keys) | {BINDING_NONE, BINDING_AMBIGUOUS}
        return await self._post_with_retries(
            payload,
            lambda data: _parse_request_sku_success(data, allowed),
        )

    async def _post_with_retries(
        self,
        payload: dict[str, Any],
        parse: Callable[[object], _T],
    ) -> _T:
        settings = self._settings
        url = f"{settings.jev_api_base_url.rstrip('/')}/v1/systemone"
        headers = {
            "Authorization": f"Bearer {settings.jev_api_key or ''}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        attempts = settings.jev_max_retries + 1
        last_error: JevError = JevUnavailable()
        for attempt in range(attempts):
            # Слот только на сам POST: пауза между повторами не занимает concurrency.
            async with self._semaphore:
                try:
                    response = await self._http.post(url, json=payload, headers=headers)
                except httpx.TimeoutException:
                    last_error = JevTimeout()
                except httpx.HTTPError:
                    last_error = JevUnavailable()
                else:
                    mapped = self._map_status(response, parse)
                    if not isinstance(mapped, JevError):
                        return mapped
                    last_error = mapped
                    if not _should_retry(last_error):
                        raise last_error from None
            if attempt + 1 < attempts and _should_retry(last_error):
                await asyncio.sleep(_backoff(attempt))
                continue
            raise last_error from None
        raise last_error from None

    def _map_status(
        self,
        response: httpx.Response,
        parse: Callable[[object], _T],
    ) -> _T | JevError:
        status = response.status_code
        if status in {401, 403}:
            return JevAuthError()
        if status == 429:
            return JevRateLimited()
        if status == 422:
            return JevInvalidResponse()
        if status in _RETRY_STATUSES or status >= 500:
            return JevUnavailable()
        if status >= 400:
            return JevInvalidResponse()
        content_type = response.headers.get("content-type", "")
        if "application/json" not in content_type.lower():
            return JevInvalidResponse()
        if len(response.content) > _MAX_RESPONSE_BYTES:
            return JevInvalidResponse("jev_response_too_large")
        try:
            data = response.json()
        except json.JSONDecodeError:
            return JevInvalidResponse()
        try:
            return parse(data)
        except JevInvalidResponse as exc:
            return exc


def _should_retry(error: JevError) -> bool:
    return isinstance(error, JevTimeout | JevRateLimited | JevUnavailable)


def _backoff(attempt: int) -> float:
    base = min(1.0, 0.05 * (2**attempt))
    jitter = float(random.uniform(0, 0.05))
    return float(base) + jitter


def _optional_noul(raw: object) -> Decimal | None:
    """Missing companion noul stays unset. A present but broken one is an invalid response."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or "noul" not in raw:
        raise JevInvalidResponse()
    try:
        return Decimal(str(raw.get("noul")))
    except (InvalidOperation, ValueError):
        raise JevInvalidResponse() from None


def _parse_success(data: object, allowed_binding: set[str]) -> JevProviderResponse:
    if not isinstance(data, dict):
        raise JevInvalidResponse()
    model = data.get("model")
    answers = data.get("answers")
    if not isinstance(model, str) or not model or not isinstance(answers, dict):
        raise JevInvalidResponse()
    message = answers.get("message_type")
    price = answers.get("is_price")
    binding = answers.get("binding")
    if not isinstance(message, dict) or not isinstance(price, dict) or not isinstance(binding, dict):
        raise JevInvalidResponse()
    choice = message.get("choice")
    noul = price.get("noul")
    matches_listed_order = _optional_noul(answers.get("matches_listed_order"))
    binding_choice = binding.get("choice")
    probabilities = binding.get("probabilities")
    confidence = binding.get("confidence")
    if choice not in {"price_offer", "not_price", "ambiguous"}:
        raise JevInvalidResponse()
    if not isinstance(binding_choice, str) or binding_choice not in allowed_binding:
        raise JevInvalidResponse()
    try:
        price_probability = Decimal(str(noul))
        binding_confidence = Decimal(str(confidence))
    except (InvalidOperation, ValueError):
        raise JevInvalidResponse() from None
    prob_map = _decimal_map(probabilities)
    usage_obj = data.get("usage")
    usage: dict[str, Any] = usage_obj if isinstance(usage_obj, dict) else {}
    input_tokens = usage.get("input_tokens")
    output_tokens = usage.get("output_tokens")
    try:
        return JevProviderResponse(
            model=model,
            message_choice=str(choice),
            price_probability=price_probability,
            binding_choice=binding_choice,
            binding_probabilities=prob_map,
            binding_confidence=binding_confidence,
            matches_listed_order=matches_listed_order,
            input_tokens=_token_count(input_tokens),
            output_tokens=_token_count(output_tokens),
        )
    except ValidationError:
        raise JevInvalidResponse() from None


def _usage_token_pair(usage: object) -> tuple[int | None, int | None]:
    """Целые токены провайдера. Дробные и прочие формы не записываем."""
    if not isinstance(usage, dict):
        return None, None
    raw_input = usage.get("input_tokens")
    raw_output = usage.get("output_tokens")
    return _token_count(raw_input), _token_count(raw_output)


def _token_count(raw: object) -> int | None:
    # bool is an int subclass; a JSON true must not become 1 token.
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw


def _parse_request_sku_success(data: object, allowed_binding: set[str]) -> JevRequestSkuResponse:
    if not isinstance(data, dict):
        raise JevInvalidResponse()
    model = data.get("model")
    answers = data.get("answers")
    if not isinstance(model, str) or not model or not isinstance(answers, dict):
        raise JevInvalidResponse()
    price = answers.get("is_price_request")
    binding = answers.get("sku_binding")
    if not isinstance(price, dict) or not isinstance(binding, dict):
        raise JevInvalidResponse()
    binding_choice = binding.get("choice")
    probabilities = binding.get("probabilities")
    confidence = binding.get("confidence")
    allowed_binding = allowed_binding | {BINDING_NONE, BINDING_AMBIGUOUS}
    if not isinstance(binding_choice, str) or binding_choice not in allowed_binding:
        raise JevInvalidResponse()
    try:
        price_probability = Decimal(str(price.get("noul")))
        binding_confidence = Decimal(str(confidence))
    except (InvalidOperation, ValueError, AttributeError):
        raise JevInvalidResponse() from None
    prob_map = _decimal_map(probabilities)
    input_tokens, output_tokens = _usage_token_pair(data.get("usage"))
    try:
        return JevRequestSkuResponse(
            model=model,
            price_request_probability=price_probability,
            binding_choice=binding_choice,
            binding_probabilities=prob_map,
            binding_confidence=binding_confidence,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
    except ValidationError:
        raise JevInvalidResponse() from None


def _derive_message_choice(price_probability: Decimal, price_threshold: Decimal) -> str:
    """Batch contract has no message_type choice; the noul is authoritative.

    Mirrors the application gate: low noul reads not_price, high reads
    price_offer, the unsettled band stays ambiguous (review in code).
    """
    if price_probability <= Decimal("1") - price_threshold:
        return "not_price"
    if price_probability >= price_threshold:
        return "price_offer"
    return "ambiguous"


def _parse_batch_line(
    answers: dict[str, Any],
    line_no: int,
    allowed_binding: set[str],
    model: str,
    price_threshold: Decimal,
) -> JevProviderResponse:
    price = answers.get(f"is_price_line_{line_no}")
    binding = answers.get(f"binding_line_{line_no}")
    if not isinstance(price, dict) or not isinstance(binding, dict):
        raise JevInvalidResponse()
    matches_listed_order = _optional_noul(answers.get(f"matches_listed_order_line_{line_no}"))
    binding_choice = binding.get("choice")
    probabilities = binding.get("probabilities")
    confidence = binding.get("confidence")
    if not isinstance(binding_choice, str) or binding_choice not in allowed_binding:
        raise JevInvalidResponse()
    try:
        price_probability = Decimal(str(price.get("noul")))
        binding_confidence = Decimal(str(confidence))
    except (InvalidOperation, ValueError):
        raise JevInvalidResponse() from None
    prob_map = _decimal_map(probabilities)
    try:
        return JevProviderResponse(
            model=model,
            message_choice=_derive_message_choice(price_probability, price_threshold),
            price_probability=price_probability,
            binding_choice=binding_choice,
            binding_probabilities=prob_map,
            binding_confidence=binding_confidence,
            matches_listed_order=matches_listed_order,
        )
    except ValidationError:
        raise JevInvalidResponse() from None


def _parse_batch_success(
    data: object,
    line_nos: Sequence[int],
    allowed_binding: set[str],
    price_threshold: Decimal,
) -> dict[int, JevProviderResponse | JevInvalidResponse]:
    if not isinstance(data, dict):
        raise JevInvalidResponse()
    model = data.get("model")
    answers = data.get("answers")
    if not isinstance(model, str) or not model or not isinstance(answers, dict):
        raise JevInvalidResponse()
    input_tokens, output_tokens = _usage_token_pair(data.get("usage"))
    if input_tokens is not None or output_tokens is not None:
        logger.info(
            "jev_batch_usage lines={} input_tokens={} output_tokens={}",
            len(line_nos),
            input_tokens,
            output_tokens,
        )
    result: dict[int, JevProviderResponse | JevInvalidResponse] = {}
    for line_no in line_nos:
        try:
            result[line_no] = _parse_batch_line(
                answers, line_no, allowed_binding, model, price_threshold
            )
        except JevInvalidResponse as exc:
            result[line_no] = exc
    # Один раз на чанк, на первую разобранную строку: сумма по строкам не умножает usage.
    for line_no in line_nos:
        parsed = result[line_no]
        if isinstance(parsed, JevProviderResponse):
            result[line_no] = parsed.model_copy(
                update={"input_tokens": input_tokens, "output_tokens": output_tokens}
            )
            break
    return result


_client: JevClientProtocol | None = None


def get_jev_client() -> JevClientProtocol:
    global _client
    if _client is None:
        _client = HttpJevClient()
    return _client


def set_jev_client(client: JevClientProtocol | None) -> None:
    global _client
    _client = client


async def close_jev_client() -> None:
    global _client
    current = _client
    _client = None
    if isinstance(current, HttpJevClient):
        await current.aclose()
