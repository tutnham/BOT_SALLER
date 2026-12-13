"""Почему утренний прайс пуст: причины и громкий алерт.

Джоб ``morning-price`` завершался со ``status="ok"``, когда из парсера не пришло
ничего, поэтому в 11:00 в боте была тишина без единого сообщения об ошибке.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppSetting
from app.services import app_settings_service
from app.services.alert_service import notify_operators
from app.telegram.client import TelegramClientProtocol
from app.templates.messages_ru import render_template

if TYPE_CHECKING:
    from app.db.models import Request
    from app.services.price_service import IngestStats, ParseStats

ALERT_DEDUPE_WINDOW = timedelta(minutes=20)
_ALERT_KEY_PREFIX = "morning_price_alert:"
# Экран «Парсер» показывает только свежие причины, иначе список превратится в архив.
_SCREEN_ALERT_WINDOW = timedelta(hours=24)
_SCREEN_ALERT_LIMIT = 5
_PRICE_SANITY_PREFIX = "price_sanity:"
_PRICE_LOOKUP_MISS_PREFIX = "price_lookup_miss:"

# Токены classify_parser_error → коды причин.
_FAULT_REASONS = {
    "url_missing": "parser_url_missing",
    "token_missing": "parser_token_missing",
    "auth": "parser_auth",
    "unreachable": "parser_unreachable",
    "http_error": "parser_http_error",
    "bad_response": "parser_bad_response",
    "unknown": "parser_error",
}

REASONS: dict[str, str] = {
    "parser_url_missing": "PARSER_API_URL не задан — обращения к парсеру не было",
    "parser_token_missing": "PARSER_API_TOKEN пуст — парсер отвечает 401",
    "parser_auth": "парсер отклонил токен (PARSER_API_TOKEN должен равняться API_AUTH_TOKEN)",
    "parser_unreachable": "парсер не отвечает по PARSER_API_URL — проверь хост и порт 8000",
    "parser_http_error": "парсер вернул ошибку HTTP",
    "parser_bad_response": "парсер вернул не разобраннный ответ",
    "parser_error": "парсер вернул непредвиденную ошибку",
    "no_bound_channels": "ни один активный поставщик не привязан к каналу прайса",
    "price_channels_unbound": (
        "канал добавлен в парсер, но не привязан к поставщику — его цены не участвуют"
    ),
    "channel_data_stale": "канал привязан, но свежих постов сегодня не было",
    "non_rub_prices_dropped": "цены каналов не в RUB — в прайс они не попадают",
    "posts_empty": "парсер не отдал ни одного поста — канал пуст или завис в pending",
    "posts_without_text": "все посты канала без текста (фото/PDF) — такой прайс не разбирается",
    "llm_not_configured": "LLM не настроен — прайс из текста канала не извлечь",
    "all_low_confidence": "все цены отброшены как low_confidence",
    "all_dropped_by_markup": "цены есть, но фиксированной наценки нет ни у одного товара",
    "unparsed_backlog": "текст канала есть, но цены из него не извлечены",
    "llm_skipped_price_like_posts": (
        "в постах есть числа как цены, LLM их не отдал — строки взяты резервным парсером без LLM"
    ),
    "no_prices_today": "за сегодня нет цен, которые можно собрать в прайс",
    "backfill_incomplete": "забор полной истории канала не завершился — прайс не собран",
    "bot_sources_unbound": "бот поставщика не привязан к поставщику в backend",
    "bot_no_snapshot_today": "сегодня снимка ленты бота нет",
    "bot_snapshot_stale": "снимок бота старый: дата сообщения не сегодня",
    "bot_incomplete": "снимок бота неполный",
    "bot_ambiguous": "снимок бота неоднозначный, нужен оператор",
    "bot_ingest_failed": "снимок бота не записался",
    "bot_disabled_without_consent": "источник без согласия поставщика включать нельзя",
    "bot_click_denied": "клик запрещён: нет разрешения, кнопка в запрете или нет транспорта",
    "bot_business_window_expired": "окно ответа business истекло, повтора нет",
    "bot_collect_timeout": "сбор по клику не завершился, клик не повторяем",
    "business_window_expired": "в этом чате не было входящего около 24 часов",
    "business_connection_revoked": "бизнес-подключение клиента выключено",
    "business_rights_missing": "у бизнес-подключения нет права отвечать",
    "business_not_included": "чат бота не привязан к бизнес-подключению",
    "bot_deleted": "сообщение бота удалено, цена снята",
    "bot_deleted_after_publish": "сообщение бота удалено после публикации клиенту, цену не снимали",
    "sku_unparsable": (
        "позиция не распознана (нет модели/памяти) — ключ не построен; "
        "для не-iPhone выбирайте товар через «Новый запрос»"
    ),
    "no_approved_price_list": "нет утверждённого прайса — утренний черновик не утверждён",
    "price_list_stale": "прайс старше лимита PRICE_LIST_MAX_AGE_HOURS — цену клиенту не даём",
    "sku_not_in_price_list": "этого SKU нет в утверждённом прайсе",
    "sku_no_purchase_source": "позиция есть в прайсе, но закуп для неё не записан",
    "partial_price_drop": (
        "часть товаров из каналов не попала в черновик — проверьте наценки"
    ),
}


@dataclass(frozen=True)
class Reason:
    """Код причины + человеческая строка для алерта и экрана «Парсер»."""

    code: str
    detail: str = ""
    text: str = ""

    def line(self) -> str:
        if self.text:
            return self.text
        base = REASONS.get(self.code, self.code)
        return f"• {base} ({self.detail})" if self.detail else f"• {base}"

    def plain(self) -> str:
        if self.text:
            return self.text
        base = REASONS.get(self.code, self.code)
        return f"{base} ({self.detail})" if self.detail else base


def format_reason_lines(reasons: list[Reason]) -> str:
    return "\n".join(reason.line() for reason in reasons) or "• причина не определена"


async def last_alert_codes(session: AsyncSession) -> list[str]:
    """Коды причин, о которых предупреждали в последние сутки (для экрана «Парсер»)."""
    result = await session.execute(
        select(AppSetting.key, AppSetting.value).where(
            AppSetting.key.startswith(_ALERT_KEY_PREFIX)
        )
    )
    now = datetime.now(UTC)
    fresh: list[tuple[str, datetime]] = []
    for key, value in result.all():
        try:
            sent_at = datetime.fromisoformat(value)
        except ValueError:
            continue
        if sent_at.tzinfo is None:
            sent_at = sent_at.replace(tzinfo=UTC)
        if now - sent_at < _SCREEN_ALERT_WINDOW:
            fresh.append((key.removeprefix(_ALERT_KEY_PREFIX), sent_at))
    fresh.sort(key=lambda item: item[1], reverse=True)
    return [code for code, _sent_at in fresh]


def format_last_alert_lines(codes: list[str]) -> str:
    return "\n".join(f"• {REASONS.get(code, code)}" for code in codes[:_SCREEN_ALERT_LIMIT])


def diagnose_morning_price(
    *,
    stats: IngestStats,
    draft_items: int,
    aggregated_items: int,
    llm_configured: bool,
    unparsed_raw: int,
    low_confidence: int,
    confidence_threshold: float,
    unbound_channels: int = 0,
    stale_channels: int = 0,
    non_rub_items: int = 0,
) -> list[Reason]:
    """Чистая функция: почему черновика нет."""
    if draft_items > 0:
        return []

    reasons: list[Reason] = []
    for fault in dict.fromkeys(stats.faults):
        reasons.append(Reason(_FAULT_REASONS.get(fault, "parser_error"), fault))

    if stats.channels_checked == 0:
        reasons.append(Reason("no_bound_channels"))
    elif not stats.faults and stats.posts_seen == 0:
        reasons.append(Reason("posts_empty"))
    elif stats.posts_without_text and stats.posts_without_text == stats.posts_seen:
        reasons.append(Reason("posts_without_text", f"{stats.posts_seen} шт."))

    if unbound_channels:
        reasons.append(Reason("price_channels_unbound", f"каналов: {unbound_channels}"))
    if stats.channels_checked and stale_channels == stats.channels_checked and not stats.faults:
        # При сломанном заборе «нет свежих постов» — шум: причину уже назвал сбой.
        reasons.append(Reason("channel_data_stale", f"каналов: {stale_channels}"))

    if not llm_configured and unparsed_raw > 0:
        reasons.append(Reason("llm_not_configured", f"ждут разбора: {unparsed_raw}"))
    if aggregated_items == 0 and low_confidence > 0:
        reasons.append(
            Reason("all_low_confidence", f"{low_confidence} строк, порог {confidence_threshold}")
        )
    if aggregated_items == 0 and non_rub_items > 0:
        reasons.append(Reason("non_rub_prices_dropped", f"{non_rub_items} строк не в RUB"))
    if aggregated_items > 0 and draft_items == 0:
        reasons.append(Reason("all_dropped_by_markup", f"товаров в агрегате: {aggregated_items}"))

    if not reasons:
        if unparsed_raw > 0:
            reasons.append(Reason("unparsed_backlog", f"ждут разбора: {unparsed_raw}"))
        else:
            reasons.append(Reason("no_prices_today"))

    return reasons


def diagnose_partial_drop(
    *,
    aggregated_items: int,
    draft_items: int,
    ratio: float,
) -> Reason | None:
    """Чистая функция: заметная доля товаров выпала из черновика на наценках."""
    if aggregated_items <= 0 or draft_items <= 0:
        return None
    dropped = aggregated_items - draft_items
    if dropped <= 0:
        return None
    share = dropped / aggregated_items
    if share < ratio:
        return None
    return Reason(
        "partial_price_drop",
        f"потеряно {dropped} из {aggregated_items} ({share:.0%})",
    )


def classify_price_lookup_miss(
    *,
    has_sku_key: bool,
    draft_found: bool,
    draft_age_hours: float | None,
    max_age_hours: int,
    sku_in_draft: bool,
    has_purchase_source: bool,
) -> Reason | None:
    """Чистая функция: почему мгновенная цена из прайса не нашлась."""
    if not has_sku_key:
        return Reason("sku_unparsable")
    if not draft_found:
        return Reason("no_approved_price_list")
    if draft_age_hours is not None and draft_age_hours > max_age_hours:
        return Reason(
            "price_list_stale",
            f"утверждён {draft_age_hours:.0f} ч назад, лимит {max_age_hours} ч",
        )
    if not sku_in_draft:
        return Reason("sku_not_in_price_list")
    if not has_purchase_source:
        return Reason("sku_no_purchase_source")
    return None


async def _alert_is_fresh(session: AsyncSession, code: str) -> bool:
    """Алерт по этой причине уже уходил в пределах окна дедупликации."""
    raw = await app_settings_service.get_setting(session, f"{_ALERT_KEY_PREFIX}{code}")
    if raw is None:
        return False
    try:
        sent_at = datetime.fromisoformat(raw)
    except ValueError:
        logger.warning("Malformed alert dedupe stamp for {}: {}", code, raw)
        return False
    if sent_at.tzinfo is None:
        sent_at = sent_at.replace(tzinfo=UTC)
    return datetime.now(UTC) - sent_at < ALERT_DEDUPE_WINDOW


async def alert_morning_price(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    reasons: list[Reason],
) -> bool:
    """Отправить причины операторам и владельцам. Возвращает True, если письмо ушло."""
    return await alert_reasons(session, telegram, reasons)


async def alert_reasons(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    reasons: list[Reason],
    *,
    template: str = "alert_morning_price_empty",
) -> bool:
    """Алерт по кодам причин с дедупликацией в окне ALERT_DEDUPE_WINDOW.

    Отметки хранятся с общим префиксом, поэтому все причины видны на экране
    «Парсер» через ``last_alert_codes``.
    """

    pending = [
        reason for reason in reasons if not await _alert_is_fresh(session, reason.code)
    ]
    if not pending:
        return False

    delivered = await notify_operators(
        session,
        render_template(template, reason_block=format_reason_lines(pending)),
        telegram=telegram,
    )
    if delivered < 1:
        return False
    stamp = datetime.now(UTC).isoformat()
    for reason in pending:
        await app_settings_service.set_setting(
            session,
            f"{_ALERT_KEY_PREFIX}{reason.code}",
            stamp,
        )
    await session.flush()
    return True


async def record_price_sanity_counters(session: AsyncSession, stats: ParseStats) -> None:
    """Дневные счётчики price_sanity:<date>:<code> — копятся за день."""

    for code, value in (
        ("llm_skipped_price_like_posts", stats.llm_empty_with_tokens),
        ("regex_fallback_rows", stats.regex_fallback_rows),
    ):
        if value <= 0:
            continue
        await _increment_daily_counter(session, _PRICE_SANITY_PREFIX, code, value)
    await session.flush()


async def _increment_daily_counter(
    session: AsyncSession,
    prefix: str,
    code: str,
    add: int,
) -> None:
    key = f"{prefix}{datetime.now(UTC).date().isoformat()}:{code}"
    raw = await app_settings_service.get_setting(session, key)
    try:
        current = int(raw or 0)
    except ValueError:
        current = 0
    await app_settings_service.set_setting(session, key, str(current + add))


async def daily_counter_counts(session: AsyncSession, prefix: str) -> dict[str, int]:
    """Счётчики вида ``prefix:<date>:<code>`` за сегодня."""

    full_prefix = f"{prefix}{datetime.now(UTC).date().isoformat()}:"
    result = await session.execute(
        select(AppSetting.key, AppSetting.value).where(AppSetting.key.startswith(full_prefix))
    )
    counts: dict[str, int] = {}
    for key, value in result.all():
        try:
            counts[key.removeprefix(full_prefix)] = int(value or 0)
        except ValueError:
            continue
    return counts


async def price_sanity_counts(session: AsyncSession) -> dict[str, int]:
    """Сегодняшние счётчики деградации разбора для экрана «Парсер»."""

    return await daily_counter_counts(session, _PRICE_SANITY_PREFIX)


async def price_lookup_miss_counts(session: AsyncSession) -> dict[str, int]:
    """Сегодняшние промахи мгновенной цены по кодам причин."""

    return await daily_counter_counts(session, _PRICE_LOOKUP_MISS_PREFIX)


async def record_lookup_misses(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    misses: Sequence[tuple[Request, Reason]],
) -> None:
    """Счётчики промахов мгновенной цены + дедуп-алерт операторам по коду.

    Сотруднику подробности уходит отдельно (карточка/сводка); здесь только
    дневной счётчик по коду причины и один алерт на код в окне дедупликации.
    """
    if not misses:
        return

    counted: dict[str, int] = {}
    for _obj, reason in misses:
        counted[reason.code] = counted.get(reason.code, 0) + 1
    from app.services.telemetry import record_price_lookup_miss

    for code, add in counted.items():
        await _increment_daily_counter(session, _PRICE_LOOKUP_MISS_PREFIX, code, add)
        for _ in range(add):
            record_price_lookup_miss(code)
    await session.flush()

    await alert_reasons(
        session,
        telegram,
        [Reason(code, f"заявок: {add}") for code, add in counted.items()],
        template="alert_lookup_miss",
    )
