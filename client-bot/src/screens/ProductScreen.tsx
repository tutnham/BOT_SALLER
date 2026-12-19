import { useEffect, useState } from "react"

import { GlassActionButton, GlassButton } from "@/components/liquid-glass"
import { MAX_QTY } from "@/lib/cart"
import { formatRub, sum } from "@/lib/money"
import type { CartLine, Product, Variant } from "@/lib/types"

function uniqueColors(variants: Variant[]): string[] {
  const colors: string[] = []
  for (const variant of variants) {
    const color = variant.color ?? ""
    if (color && !colors.includes(color)) colors.push(color)
  }
  return colors
}

function uniqueStorages(variants: Variant[]): string[] {
  const storages: string[] = []
  for (const variant of variants) {
    const storage = variant.storage ?? ""
    if (storage && !storages.includes(storage)) storages.push(storage)
  }
  return storages
}

function simChoiceLabel(variant: Variant): string {
  const bits = [variant.sim, variant.region].filter(Boolean)
  if (bits.length) return bits.join(" · ")
  if (variant.label) return variant.label
  return "Стандарт"
}

function variantLabel(variant: Product["variants"][number]): string {
  if (variant.label) return variant.label
  const text = [variant.storage, variant.region, variant.sim].filter(Boolean).join(" ")
  return text || "Базовая"
}

export function ProductScreen({
  product,
  sku,
  setSku,
  lineFull,
  cartCount,
  shellClass,
  padStyle,
  onBack,
  onOpenCart,
  onAdd,
}: {
  product: Product
  sku: string
  setSku: (sku: string) => void
  lineFull: boolean
  cartCount: number
  shellClass: string
  padStyle: { paddingTop: string; paddingBottom: string; paddingLeft: string; paddingRight: string }
  onBack: () => void
  onOpenCart: () => void
  onAdd: (line: CartLine) => void
}) {
  const colors = uniqueColors(product.variants)
  const [color, setColor] = useState(colors[0] ?? "")
  const [qty, setQty] = useState(1)
  const ofColor = product.variants.filter((variant) => (variant.color ?? "") === color)
  const storageOptions = uniqueStorages(ofColor)
  const [memory, setMemory] = useState(storageOptions[0] ?? "")
  const ofMemory = memory ? ofColor.filter((variant) => (variant.storage ?? "") === memory) : ofColor
  const simChoices = ofMemory
  const showSim = simChoices.length > 1
  const chosen =
    ofColor.find((variant) => variant.sku_key === sku) ??
    ofMemory[0] ??
    ofColor[0] ??
    product.variants.find((variant) => variant.sku_key === sku)
  const image = product.images?.find((item) => item.color === color)?.image_url ?? product.image_url
  const showStorage = storageOptions.length > 0

  useEffect(() => {
    setQty(1)
  }, [product.id])

  useEffect(() => {
    const opts = uniqueStorages(product.variants.filter((variant) => (variant.color ?? "") === color))
    setMemory(opts[0] ?? "")
  }, [color, product.id, product.variants])

  const shell = `mx-auto flex min-h-dvh w-full ${shellClass} flex-col gap-4`

  if (!chosen) {
    return (
      <div className={shell} style={padStyle}>
        <GlassButton size="md" material="tinted" className="w-fit bg-white text-neutral-900" onClick={onBack}>
          Назад
        </GlassButton>
        <p className="text-sm text-white/80">У этой карточки нет вариантов.</p>
      </div>
    )
  }
  const lineTotal = sum([{ price: chosen.price, qty }])
  return (
    <div className={shell} style={padStyle}>
      <div className="flex items-center gap-2">
        <GlassButton size="md" material="tinted" className="w-fit bg-white text-neutral-900" onClick={onBack}>
          Назад
        </GlassButton>
        <GlassButton
          size="md"
          material="tinted"
          className="ml-auto bg-white text-neutral-900"
          onClick={onOpenCart}
        >
          Корзина{cartCount ? ` ${cartCount}` : ""}
        </GlassButton>
      </div>
      <img src={image} alt="" className="h-auto w-full rounded-[28px]" />
      <h1 className="text-2xl font-semibold">{product.title}</h1>
      {colors.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {colors.map((item) => (
            <GlassButton
              key={item}
              size="md"
              material={item === color ? "tinted" : "clear"}
              className={item === color ? "bg-neutral-900 text-white" : undefined}
              onClick={() => {
                setColor(item)
                const rows = product.variants.filter((variant) => (variant.color ?? "") === item)
                const current = product.variants.find((variant) => variant.sku_key === sku)
                const storages = uniqueStorages(rows)
                const mem = storages.includes(current?.storage ?? "")
                  ? (current?.storage ?? storages[0])
                  : storages[0]
                const memRows = mem ? rows.filter((variant) => variant.storage === mem) : rows
                const next =
                  memRows.find(
                    (variant) => variant.sim === current?.sim && variant.region === current?.region,
                  ) ??
                  memRows[0] ??
                  rows[0]
                if (next) setSku(next.sku_key)
              }}
            >
              {item}
            </GlassButton>
          ))}
        </div>
      )}
      {showStorage && (
        <div className="flex flex-wrap gap-2">
          {storageOptions.map((item) => (
            <GlassButton
              key={item}
              size="md"
              material={item === memory ? "tinted" : "clear"}
              className={item === memory ? "bg-neutral-900 text-white" : undefined}
              onClick={() => {
                setMemory(item)
                const rows = ofColor.filter((variant) => (variant.storage ?? "") === item)
                const current = product.variants.find((variant) => variant.sku_key === sku)
                const next =
                  rows.find(
                    (variant) => variant.sim === current?.sim && variant.region === current?.region,
                  ) ?? rows[0]
                if (next) setSku(next.sku_key)
              }}
            >
              {item}
            </GlassButton>
          ))}
        </div>
      )}
      {showStorage && showSim && (
        <div className="flex flex-wrap gap-2">
          {simChoices.map((variant) => (
            <GlassButton
              key={variant.sku_key}
              size="md"
              material={variant.sku_key === chosen.sku_key ? "tinted" : "clear"}
              className={variant.sku_key === chosen.sku_key ? "bg-neutral-900 text-white" : undefined}
              onClick={() => setSku(variant.sku_key)}
            >
              {simChoiceLabel(variant)}
            </GlassButton>
          ))}
        </div>
      )}
      <div className="flex items-center gap-2">
        <span className="text-sm text-white/80">Количество</span>
        <GlassButton
          size="sm"
          aria-label="Меньше"
          material="tinted"
          className="bg-white text-neutral-900"
          disabled={qty <= 1}
          onClick={() => setQty((value) => Math.max(1, value - 1))}
        >
          −
        </GlassButton>
        <span className="w-6 text-center tabular-nums">{qty}</span>
        <GlassButton
          size="sm"
          aria-label="Больше"
          material="tinted"
          className="bg-white text-neutral-900"
          disabled={qty >= MAX_QTY}
          onClick={() => setQty((value) => Math.min(MAX_QTY, value + 1))}
        >
          +
        </GlassButton>
      </div>
      <p className="text-xl tabular-nums">
        {formatRub(chosen.price)} × {qty} = {formatRub(lineTotal)}
      </p>
      <GlassActionButton
        material="tinted"
        size="lg"
        className="bg-neutral-900 text-white"
        pendingLabel="Добавляю"
        successLabel="В корзине"
        onAction={() => {
          if (lineFull) return
          onAdd({
            productId: product.id,
            skuKey: chosen.sku_key,
            title: product.title,
            label: [color, variantLabel(chosen)].filter(Boolean).join(" "),
            price: chosen.price,
            qty,
          })
        }}
      >
        {lineFull ? "Не больше 20 позиций" : "В корзину"}
      </GlassActionButton>
    </div>
  )
}
