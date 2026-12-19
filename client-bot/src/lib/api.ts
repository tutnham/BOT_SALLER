import type { Catalog, OrderResult, Product, StaffProduct } from "./types"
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
  staff_only: "Недостаточно прав",
  price_locked: "Цену карточки из прайса здесь не меняют",
  bad_title: "Название от 2 до 80 символов",
  bad_price: "Не разобрал цену",
  bad_family: "Неизвестная категория",
  bad_photo: "Нужно фото JPEG, PNG или WebP до 8 МБ",
  rate_limited: "Слишком много запросов. Подождите",
}

export function errorText(error: unknown): string {
  const code = error instanceof Error ? error.message : ""
  return ERRORS[code] ?? "Не получилось. Повторите ещё раз"
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers)
  const data = initData()
  if (data) headers.set("X-Telegram-Init-Data", data)
  const body = init?.body
  if (body && !(body instanceof Blob) && !(body instanceof ArrayBuffer) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json")
  }
  const response = await fetch(path, { ...init, headers })
  if (!response.ok) {
    let detail = ""
    try {
      const payload = (await response.json()) as { detail?: unknown }
      if (typeof payload.detail === "string") detail = payload.detail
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

export function loadStaffMe(): Promise<{ staff: boolean }> {
  return request<{ staff: boolean }>("/api/staff/me")
}

export function loadStaffProducts(): Promise<{ items: StaffProduct[] }> {
  return request<{ items: StaffProduct[] }>("/api/staff/products")
}

export function createStaffProduct(body: {
  title: string
  family: string
  price: string
}): Promise<StaffProduct> {
  return request<StaffProduct>("/api/staff/products", { method: "POST", body: JSON.stringify(body) })
}

export function patchStaffProduct(
  id: number,
  body: { title?: string; family?: string; price?: string; hidden?: boolean },
): Promise<StaffProduct> {
  return request<StaffProduct>(`/api/staff/products/${id}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  })
}

export function uploadStaffPhoto(id: number, file: Blob, color = ""): Promise<StaffProduct> {
  const query = color ? `?color=${encodeURIComponent(color)}` : ""
  return request<StaffProduct>(`/api/staff/products/${id}/photo${query}`, {
    method: "POST",
    body: file,
    headers: { "Content-Type": file.type || "image/jpeg" },
  })
}
