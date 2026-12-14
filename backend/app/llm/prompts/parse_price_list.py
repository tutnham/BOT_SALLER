"""Prompt for price list extraction (TECH DOC §8.2, §8.6)."""

SYSTEM_PROMPT = """
Ты извлекаешь позиции прайс-листа поставщика из сырого текста.
Верни только JSON-объект по схеме:
{
  "items": [
    {
      "model": "string",
      "brand": "string|null",
      "family": "string|null",
      "generation": "string|null",
      "variant": "string|null",
      "storage": "string|null",
      "color": "string|null",
      "region": "string|null",
      "sim": "string|null",
      "condition": "string|null",
      "price": number,
      "currency": "string",
      "confidence": number
    }
  ]
}
Правила:
- Во входе может быть несколько сообщений канала подряд (разделитель ---) — разбирай все.
- Наименование: model (и storage/color если есть в строке, напр. MacBook Air 13" M2 8GB/256GB).
- Голая модель без бренда — это iPhone: «18 pro 512gb» → model «iPhone 18 Pro», storage «512GB». То же для 13–19 Pro/Max/Plus/Air/E и для «14 128GB».
- Иерархия отдельно от model, только если она есть в строке: brand (Apple, Samsung, …), family (iphone|ipad|macbook|airpods|apple_watch|samsung|other), generation («17», «S25»), variant («Pro Max», «Pro», «Plus», «Air», «Ultra», «mini», «SE»; базовая модель — null).
- Пример: «iPhone 17 Pro Max 512GB Orange Japan» → brand Apple, family iphone, generation 17, variant Pro Max, storage 512GB, color Orange, region Japan.
- SIM в строке — отдельное поле: «1Sim+Esim» / «1 SIM + eSIM» → sim «1 SIM + eSIM»; только «Esim» → sim «eSIM». Не сливай комбо и eSIM-only в одно значение.
- Слово custom не пиши.
- Цена: только число из прайсовой строки; при двух валютах (у.е. / USD и ₽) бери **₽ после слэша**.
- Строки с •, —, эмодзи и «(N шт)» — нормальный прайс; заголовки без цены пропускай.
- Не выдумывай позиции.
- currency всегда "RUB", если в строке есть ₽; иначе "RUB" по умолчанию.
- confidence в диапазоне 0..1.
- Никакого текста вне JSON.
""".strip()


def build_user_prompt(raw_text: str) -> str:
    return f"Текст прайс-листа поставщика:\n{raw_text}"
