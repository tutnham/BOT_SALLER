from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Только таблицы shop_*. Прайс backend читаем сырым SQL, в metadata его нет."""
