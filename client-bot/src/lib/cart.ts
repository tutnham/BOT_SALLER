import type { CartLine } from "./types"

const KEY = "shop-cart-v1"
const MAX_LINES = 20
export const MAX_QTY = 20

export function readCart(): CartLine[] {
  try {
    const raw = localStorage.getItem(KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw) as CartLine[]
    return Array.isArray(parsed) ? parsed : []
  } catch {
    return []
  }
}

export function writeCart(lines: CartLine[]): void {
  localStorage.setItem(KEY, JSON.stringify(lines))
}

export function addLine(lines: CartLine[], line: CartLine): CartLine[] {
  const found = lines.find((item) => item.productId === line.productId && item.skuKey === line.skuKey)
  if (!found) {
    if (lines.length >= MAX_LINES) return lines
    return [...lines, { ...line, qty: Math.min(line.qty, MAX_QTY) }]
  }
  return lines.map((item) =>
    item === found ? { ...item, qty: Math.min(item.qty + line.qty, MAX_QTY), price: line.price } : item,
  )
}

export function changeQty(lines: CartLine[], productId: number, skuKey: string, qty: number): CartLine[] {
  if (qty < 1) return lines.filter((item) => item.productId !== productId || item.skuKey !== skuKey)
  return lines.map((item) =>
    item.productId === productId && item.skuKey === skuKey ? { ...item, qty: Math.min(qty, MAX_QTY) } : item,
  )
}
