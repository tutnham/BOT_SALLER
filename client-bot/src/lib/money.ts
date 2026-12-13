function cents(value: string): number {
  const [whole, fraction = ""] = value.split(".")
  const sign = whole.startsWith("-") ? -1 : 1
  const digits = whole.replace("-", "") || "0"
  return sign * (Number(digits) * 100 + Number((fraction + "00").slice(0, 2)))
}

export function formatRub(value: string): string {
  const amount = cents(value) / 100
  return new Intl.NumberFormat("ru-RU", {
    style: "currency",
    currency: "RUB",
    maximumFractionDigits: Number.isInteger(amount) ? 0 : 2,
  }).format(amount)
}

export function multiply(price: string, qty: number): string {
  return (cents(price) * qty / 100).toFixed(2)
}

export function sum(lines: { price: string; qty: number }[]): string {
  const total = lines.reduce((acc, line) => acc + cents(line.price) * line.qty, 0)
  return (total / 100).toFixed(2)
}
