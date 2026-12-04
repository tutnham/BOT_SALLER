"""Исключения сервисов → HTTP. Тексты — те же, что показывает бот."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import NoReturn

from fastapi import HTTPException

from app.miniapp.labels import UI_TEXTS
from app.services import (
    admin_service,
    bargain_service,
    batch_request_service,
    dlq_service,
    publish_channel_service,
    recheck_service,
)
from app.services import deal_service as deal
from app.templates.messages_ru import render_template


def denied() -> NoReturn:
    raise HTTPException(status_code=403, detail=render_template("miniapp_access_denied"))


def bad_request(message: str) -> NoReturn:
    raise HTTPException(status_code=400, detail=message)


def upstream_unavailable() -> NoReturn:
    """Парсер недоступен: текст берём из labels, чтобы фраза жила в одном месте."""
    raise HTTPException(status_code=502, detail=UI_TEXTS["parser_unavailable"])


@contextmanager
def service_errors(
    *,
    request_id: int | None = None,
    supplier_id: int | None = None,
) -> Iterator[None]:
    """Один перевод исключений на все маршруты, чтобы не копировать фразы бота."""
    try:
        yield
    except deal.RequestNotFoundError as exc:
        raise _http(404, "request_not_found", request_id=request_id) from exc
    except deal.DealAlreadyExistsError as exc:
        raise _http(409, "deal_already_exists", request_id=request_id) from exc
    except deal.DealNoPriceSourceError as exc:
        raise _http(409, "deal_no_price_source", request_id=request_id) from exc
    except deal.RequestNotOpenError as exc:
        raise _http(409, "request_not_open", request_id=request_id) from exc
    except (deal.SupplierNotFoundError, admin_service.SupplierNotFoundError) as exc:
        raise _http(404, "supplier_not_found", supplier_id=supplier_id) from exc
    except admin_service.EmployeeNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Сотрудник не найден") from exc
    except bargain_service.BargainStatusError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except bargain_service.NoEligibleQuoteError as exc:
        raise _http(409, "bargain_no_quote", request_id=request_id) from exc
    except bargain_service.SupplierUnavailableError as exc:
        raise HTTPException(
            status_code=409, detail="Поставщик сейчас недоступен для отправки."
        ) from exc
    except recheck_service.InvalidRecheckHoursError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except batch_request_service.BatchVersionConflictError as exc:
        raise HTTPException(status_code=409, detail="Данные устарели. Обновите карточку.") from exc
    except batch_request_service.BatchNotEditableError as exc:
        raise HTTPException(
            status_code=409, detail="Пакет нельзя изменить в текущем статусе."
        ) from exc
    except dlq_service.ReplayNeedsConfirmation as exc:
        raise HTTPException(status_code=409, detail="Нужно подтверждение повтора.") from exc
    except admin_service.UnknownPendingChatError as exc:
        raise HTTPException(status_code=404, detail="Этого чата уже нет в новых.") from exc
    except admin_service.ChatConflictError as exc:
        role = _CHAT_ROLES.get(str(exc), str(exc))
        raise _http(409, "admin_chat_conflict", role=role) from exc
    except admin_service.DuplicateEmployeeTelegramIdError as exc:
        raise _http(
            409, "admin_employee_duplicate_telegram_id", telegram_id=_first_arg(exc)
        ) from exc
    except admin_service.EmployeeHasRequestsError as exc:
        raise _http(
            409,
            "admin_employee_has_requests",
            employee_id=exc.employee_id,
            count=exc.request_count,
        ) from exc
    except publish_channel_service.PublishChannelError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _http(status: int, template: str, **kwargs: object) -> HTTPException:
    return HTTPException(status_code=status, detail=render_template(template, **kwargs))


def _first_arg(exc: Exception) -> object:
    return exc.args[0] if exc.args else None


_CHAT_ROLES = {"client_group": "клиентская беседа", "supplier_chat": "чат поставщика"}
