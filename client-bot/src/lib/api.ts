import type { Catalog, OrderResult, Product } from "./types"
import { initData } from "./telegram"

const ERRORS: Record<string, string> = {
  bad_phone: "Проверьте телефон",
  bad_name: "Введите имя",
  bad_comment: "Комментарий слишком длинный",
  bad_items: "Корзина пуста",
  bad_qty: "Количество от 1 до 20",
  unknown_product: "Товар не найден",
  unavailable: "Товар уже не в продаже",
  price_changed: "Цена изменилась. Откройте товар ещё раз",
  invalid_init_data: "Откройте витрину из Telegram",
  bad_idempotency_key: "Повторите оформление",
}

export function errorText(error: unknown): string {
  const code = error instanceof Error ? error.message : ""
  return ERRORS[code] ?? "Не получилось. Повторите ещё раз"
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers)
  const data = initData()
  if (data) headers.set("X-Telegram-Init-Data", data)
  if (init?.body) headers.set("Content-Type", "application/json")
  const response = await fetch(path, { ...init, headers })
  if (!response.ok) {
    let detail = ""
    try {
      const body = (await response.json()) as { detail?: unknown }
      if (typeof body.detail === "string") detail = body.detail
    } catch {
      detail = ""
    }
    throw new Error(detail || "request_failed")
  }
  return (await response.json()) as T
}

export function loadCatalog(family?: string): Promise<Catalog> {
  const query = family ? `?family=${encodeURIComponent(family)}` : ""
  return request<Catalog>(`/api/catalog${query}`)
}

export function loadProduct(id: number): Promise<Product> {
  return request<Product>(`/api/products/${id}`)
}

export function createOrder(body: {
  idempotency_key: string
  name: string
  phone: string
  comment: string
  items: { product_id: number; sku_key: string; qty: number }[]
}): Promise<OrderResult> {
  return request<OrderResult>("/api/orders", { method: "POST", body: JSON.stringify(body) })
}
