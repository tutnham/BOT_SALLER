import { useEffect, useState } from "react"

import { GlassActionButton, GlassButton, GlassCard, GlassSlideToConfirm } from "@/components/liquid-glass"
import { createOrder, errorText, loadCatalog, loadProduct } from "@/lib/api"
import { addLine, changeQty, MAX_QTY, readCart, writeCart } from "@/lib/cart"
import { formatRub, sum } from "@/lib/money"
import { bootTelegram, closeBot } from "@/lib/telegram"
import type { CartLine, CatalogItem, Product, Variant } from "@/lib/types"

const FAMILY: Record<string, string> = {
  iphone: "iPhone",
  ipad: "iPad",
  apple_watch: "Watch",
  airpods: "AirPods",
  macbook: "Mac",
  samsung: "Samsung",
  other: "Ещё",
}

const fieldClass =
  "rounded-2xl bg-black/30 px-4 py-3 text-base text-white outline-none focus-visible:ring-2 focus-visible:ring-white/70 focus-visible:ring-offset-2 focus-visible:ring-offset-[#0b1020]"

type Screen = "catalog" | "product" | "cart" | "checkout" | "done"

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

function generationLabel(title: string, familyCode: string): string {
  const prefix = FAMILY[familyCode] ?? familyCode
  const trimmed = title.trim()
  if (!prefix) return trimmed
  const lower = trimmed.toLowerCase()
  const head = prefix.toLowerCase()
  if (lower === head) return trimmed
  if (lower.startsWith(`${head} `)) return trimmed.slice(prefix.length).trim()
  return trimmed
}

function ProductScreen({
  product,
  sku,
  setSku,
  lineFull,
  cartCount,
  onBack,
  onOpenCart,
  onAdd,
}: {
  product: Product
  sku: string
  setSku: (sku: string) => void
  lineFull: boolean
  cartCount: number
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
  const ofMemory = memory
    ? ofColor.filter((variant) => (variant.storage ?? "") === memory)
    : ofColor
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
    const opts = uniqueStorages(
      product.variants.filter((variant) => (variant.color ?? "") === color),
    )
    setMemory(opts[0] ?? "")
  }, [color, product.id, product.variants])

  if (!chosen) {
    return (
      <div className="mx-auto flex min-h-dvh w-full max-w-lg flex-col gap-4 px-4 py-4">
        <GlassButton size="md" material="tinted" className="w-fit bg-white text-neutral-900" onClick={onBack}>
          Назад
        </GlassButton>
        <p className="text-sm text-white/80">У этой карточки нет вариантов.</p>
      </div>
    )
  }
  const lineTotal = sum([{ price: chosen.price, qty }])
  return (
    <div className="mx-auto flex min-h-dvh w-full max-w-lg flex-col gap-4 px-4 py-4">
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
                    (variant) =>
                      variant.sim === current?.sim && variant.region === current?.region,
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
                    (variant) =>
                      variant.sim === current?.sim && variant.region === current?.region,
                  ) ??
                  rows[0]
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

function variantLabel(variant: Product["variants"][number]): string {
  if (variant.label) return variant.label
  const text = [variant.storage, variant.region, variant.sim].filter(Boolean).join(" ")
  return text || "Базовая"
}

function orderKey(): string {
  const stored = sessionStorage.getItem("shop-order-key")
  if (stored) return stored
  const key = crypto.randomUUID().replace(/-/g, "")
  sessionStorage.setItem("shop-order-key", key)
  return key
}

export default function App() {
  const [screen, setScreen] = useState<Screen>("catalog")
  const [catalogFamily, setCatalogFamily] = useState<string | null>(null)
  const [families, setFamilies] = useState<string[]>([])
  const [items, setItems] = useState<CatalogItem[]>([])
  const [catalogLoading, setCatalogLoading] = useState(true)
  const [catalogError, setCatalogError] = useState("")
  const [catalogReload, setCatalogReload] = useState(0)
  const [openingId, setOpeningId] = useState<number | null>(null)
  const [product, setProduct] = useState<Product | null>(null)
  const [sku, setSku] = useState("")
  const [cart, setCart] = useState<CartLine[]>(() => readCart())
  const [notice, setNotice] = useState("")
  const [name, setName] = useState("")
  const [phone, setPhone] = useState("")
  const [comment, setComment] = useState("")
  const [orderId, setOrderId] = useState<number | null>(null)
  const [orderTotal, setOrderTotal] = useState("")

  useEffect(() => {
    bootTelegram()
  }, [])

  useEffect(() => {
    writeCart(cart)
  }, [cart])

  useEffect(() => {
    setNotice("")
    setCatalogError("")
  }, [screen])

  useEffect(() => {
    let cancelled = false
    setCatalogLoading(true)
    loadCatalog(catalogFamily ?? undefined)
      .then((catalog) => {
        if (cancelled) return
        if (catalog.families.length > 0) setFamilies(catalog.families)
        setItems(catalog.items)
        setCatalogError("")
      })
      .catch((error: unknown) => {
        if (!cancelled) setCatalogError(errorText(error))
      })
      .finally(() => {
        if (!cancelled) setCatalogLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [catalogReload, catalogFamily])

  const generationItems = catalogFamily == null ? [] : items

  async function openProduct(id: number) {
    if (openingId != null) return
    setOpeningId(id)
    setNotice("")
    try {
      const next = await loadProduct(id)
      setProduct(next)
      setSku(next.variants[0]?.sku_key ?? "")
      setScreen("product")
    } catch (error) {
      setNotice(errorText(error))
    } finally {
      setOpeningId(null)
    }
  }

  function openCatalogAtGeneration() {
    setScreen("catalog")
  }

  function openCatalogAtModel() {
    setCatalogFamily(null)
    setScreen("catalog")
  }

  const selected = product?.variants.find((item) => item.sku_key === sku) ?? product?.variants[0]
  const lineFull =
    selected != null &&
    cart.length >= 20 &&
    !cart.some((line) => line.productId === product?.id && line.skuKey === selected.sku_key)
  const checkoutReady = name.trim().length >= 2 && phone.replace(/\D/g, "").length >= 10 && cart.length > 0

  const checkoutHint =
    checkoutReady || cart.length === 0
      ? null
      : (() => {
          const parts: string[] = []
          if (name.trim().length < 2) parts.push("укажите имя (от 2 символов)")
          if (phone.replace(/\D/g, "").length < 10) parts.push("укажите телефон (от 10 цифр)")
          return parts.length ? `Чтобы оформить: ${parts.join(", ")}.` : null
        })()

  return (
    <main className="relative min-h-dvh text-white">
      <div aria-hidden className="pointer-events-none absolute inset-0 -z-10 overflow-hidden bg-[#0b1020]">
        <span className="absolute -top-24 -left-16 size-72 rounded-full bg-[#22d3ee]/40 blur-[100px]" />
        <span className="absolute top-24 right-0 size-64 rounded-full bg-[#a855f7]/40 blur-[100px]" />
        <span className="absolute bottom-0 left-10 size-80 rounded-full bg-[#ec4899]/40 blur-[100px]" />
        <span className="absolute -right-10 bottom-24 size-56 rounded-full bg-[#1d4ed8]/40 blur-[100px]" />
        <span className="absolute inset-0 bg-[#0b1020]/70" />
      </div>

      {screen === "catalog" && (
        <div className="mx-auto flex min-h-dvh w-full max-w-lg flex-col gap-4 px-4 py-4">
          <header className="flex shrink-0 items-center gap-3">
            <h1 className="text-xl font-semibold">Витрина</h1>
            <GlassButton
              size="md"
              material="tinted"
              className="ml-auto bg-white text-neutral-900"
              onClick={() => setScreen("cart")}
            >
              Корзина{cart.length ? ` ${cart.length}` : ""}
            </GlassButton>
          </header>
          {catalogError && (
            <div
              role="alert"
              className="flex shrink-0 flex-col gap-2 rounded-2xl bg-red-950/60 px-4 py-3 text-sm text-red-200"
            >
              <p>{catalogError}</p>
              <GlassButton
                size="sm"
                material="tinted"
                className="w-fit bg-white text-neutral-900"
                onClick={() => setCatalogReload((value) => value + 1)}
              >
                Повторить
              </GlassButton>
            </div>
          )}
          {notice && !catalogError && <p className="shrink-0 text-sm text-white/80">{notice}</p>}
          <div className="min-h-0 flex-1 overflow-y-auto overscroll-y-contain pb-6">
            {catalogFamily == null ? (
              <div className="flex flex-col items-center gap-3 pt-2">
                <p className="text-center text-sm text-white/80">Выберите модель</p>
                {catalogLoading && (
                  <div className="flex w-full max-w-xs flex-col gap-3">
                    {[0, 1, 2, 3].map((key) => (
                      <div key={key} className="h-12 w-full animate-pulse rounded-full bg-white/15" />
                    ))}
                  </div>
                )}
                {!catalogLoading && families.length === 0 && !catalogError && (
                  <p className="text-center text-sm text-white/80">
                    Карточки появятся, когда у позиций будет фото.
                  </p>
                )}
                {!catalogLoading && (
                  <div className="flex w-full max-w-xs flex-col items-stretch gap-3">
                    {families.map((code) => (
                      <GlassButton
                        key={code}
                        size="lg"
                        material="tinted"
                        className="w-full bg-white text-neutral-900"
                        onClick={() => setCatalogFamily(code)}
                      >
                        {FAMILY[code] ?? code}
                      </GlassButton>
                    ))}
                  </div>
                )}
              </div>
            ) : (
              <div className="flex flex-col gap-4">
                <GlassButton
                  size="md"
                  material="tinted"
                  className="w-fit bg-white text-neutral-900"
                  onClick={() => setCatalogFamily(null)}
                >
                  Назад
                </GlassButton>
                <p className="text-sm text-white/80">
                  {FAMILY[catalogFamily] ?? catalogFamily} · выберите поколение
                </p>
                {generationItems.length === 0 && !catalogError && !catalogLoading && (
                  <p className="text-sm text-white/80">В этой категории пока нет карточек.</p>
                )}
                <div className="grid grid-cols-2 gap-3">
                  {generationItems.map((item) => (
                    <GlassCard
                      key={item.id}
                      role="button"
                      tabIndex={openingId === item.id ? -1 : 0}
                      aria-busy={openingId === item.id || undefined}
                      aria-label={item.title}
                      className={`relative flex cursor-pointer flex-col gap-2 p-3 ${openingId === item.id ? "pointer-events-none opacity-70" : ""}`}
                      onClick={() => void openProduct(item.id)}
                      onKeyDown={(event) => {
                        if (event.key === "Enter") void openProduct(item.id)
                      }}
                    >
                      {openingId === item.id && (
                        <span
                          aria-hidden
                          className="absolute top-3 right-3 size-5 animate-spin rounded-full border-2 border-white/30 border-t-white"
                        />
                      )}
                      <img src={item.image_url} alt="" className="h-auto w-full rounded-2xl" />
                      <p className="text-sm font-semibold leading-tight">
                        {generationLabel(item.title, item.family)}
                      </p>
                      <p className="text-sm tabular-nums">от {formatRub(item.price_min)}</p>
                    </GlassCard>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {screen === "product" && product && !selected && (
        <div className="mx-auto flex min-h-dvh w-full max-w-lg flex-col gap-4 px-4 py-4">
          <GlassButton
            size="md"
            material="tinted"
            className="w-fit bg-white text-neutral-900"
            onClick={openCatalogAtGeneration}
          >
            Назад
          </GlassButton>
          <p className="text-sm text-white/80">У этой карточки нет вариантов.</p>
        </div>
      )}

      {screen === "product" && product && selected && (
        <ProductScreen
          product={product}
          sku={sku}
          setSku={setSku}
          lineFull={lineFull}
          cartCount={cart.length}
          onBack={openCatalogAtGeneration}
          onOpenCart={() => setScreen("cart")}
          onAdd={(line) => setCart((current) => addLine(current, line))}
        />
      )}

      {screen === "cart" && (
        <div className="mx-auto flex min-h-dvh w-full max-w-lg flex-col gap-4 px-4 py-4">
          <GlassButton size="md" material="tinted" className="w-fit bg-white text-neutral-900" onClick={openCatalogAtModel}>
            Назад
          </GlassButton>
          <h1 className="text-2xl font-semibold">Корзина</h1>
          {cart.length === 0 && <p className="text-sm text-white/80">Пока пусто.</p>}
          <ul className="flex flex-col gap-3">
            {cart.map((line) => (
              <li key={`${line.productId}:${line.skuKey}`} className="rounded-2xl bg-black/30 p-4">
                <p className="font-semibold">{line.title}</p>
                <p className="text-sm text-white/70">{line.label}</p>
                <div className="mt-3 flex items-center gap-2">
                  <GlassButton
                    size="sm"
                    aria-label="Меньше"
                    material="tinted"
                    className="bg-white text-neutral-900"
                    onClick={() => setCart((current) => changeQty(current, line.productId, line.skuKey, line.qty - 1))}
                  >
                    −
                  </GlassButton>
                  <span className="w-6 text-center tabular-nums">{line.qty}</span>
                  <GlassButton
                    size="sm"
                    aria-label="Больше"
                    material="tinted"
                    className="bg-white text-neutral-900"
                    onClick={() => setCart((current) => changeQty(current, line.productId, line.skuKey, line.qty + 1))}
                  >
                    +
                  </GlassButton>
                  <GlassButton
                    size="sm"
                    aria-label="Удалить"
                    material="tinted"
                    className="bg-white text-neutral-900"
                    onClick={() => setCart((current) => changeQty(current, line.productId, line.skuKey, 0))}
                  >
                    Удалить
                  </GlassButton>
                  <span className="ml-auto tabular-nums">
                    {formatRub(sum([{ price: line.price, qty: line.qty }]))}
                  </span>
                </div>
              </li>
            ))}
          </ul>
          {cart.length > 0 && (
            <>
              <p className="text-lg font-semibold tabular-nums">Итого {formatRub(sum(cart))}</p>
              <GlassButton
                size="lg"
                material="tinted"
                className="bg-neutral-900 text-white"
                onClick={() => setScreen("checkout")}
              >
                К оформлению
              </GlassButton>
            </>
          )}
        </div>
      )}

      {screen === "checkout" && (
        <div className="mx-auto flex min-h-dvh w-full max-w-lg flex-col gap-4 px-4 py-4">
          <GlassButton size="md" material="tinted" className="w-fit bg-white text-neutral-900" onClick={() => setScreen("cart")}>
            Назад
          </GlassButton>
          <h1 className="text-2xl font-semibold">Заказ</h1>
          <label className="flex flex-col gap-1 text-sm">
            Имя
            <input value={name} onChange={(event) => setName(event.target.value)} className={fieldClass} autoComplete="name" />
          </label>
          <label className="flex flex-col gap-1 text-sm">
            Телефон
            <input
              value={phone}
              onChange={(event) => setPhone(event.target.value)}
              className={fieldClass}
              inputMode="tel"
              autoComplete="tel"
            />
          </label>
          <label className="flex flex-col gap-1 text-sm">
            Комментарий
            <textarea value={comment} onChange={(event) => setComment(event.target.value)} className={`min-h-24 ${fieldClass}`} />
          </label>
          <div className="flex flex-col gap-2 rounded-2xl bg-black/30 p-4 text-sm">
            <p className="font-semibold">Состав заказа</p>
            <ul className="flex flex-col gap-2">
              {cart.map((line) => (
                <li key={`${line.productId}:${line.skuKey}`} className="flex flex-col gap-0.5 border-b border-white/10 pb-2 last:border-0 last:pb-0">
                  <span className="font-medium">{line.title}</span>
                  <span className="text-white/70">{line.label}</span>
                  <span className="tabular-nums">
                    {line.qty} × {formatRub(line.price)} = {formatRub(sum([{ price: line.price, qty: line.qty }]))}
                  </span>
                </li>
              ))}
            </ul>
            <p className="pt-1 text-base font-semibold tabular-nums">Итого {formatRub(sum(cart))}</p>
          </div>
          {notice && <p className="text-sm text-white/80">{notice}</p>}
          <GlassSlideToConfirm
            size="md"
            className="w-full"
            fillClassName="bg-neutral-900 text-white"
            disabled={!checkoutReady}
            pendingLabel="Отправляю"
            successLabel="Отправлено"
            errorLabel="Не вышло, сдвиньте ещё раз"
            onConfirm={async () => {
              const result = await createOrder({
                idempotency_key: orderKey(),
                name,
                phone,
                comment,
                items: cart.map((line) => ({
                  product_id: line.productId,
                  sku_key: line.skuKey,
                  qty: line.qty,
                })),
              })
              sessionStorage.removeItem("shop-order-key")
              setCart([])
              setOrderId(result.id)
              setOrderTotal(result.total)
              setScreen("done")
            }}
            onConfirmError={(error) => setNotice(errorText(error))}
          >
            Оформить заказ
          </GlassSlideToConfirm>
          {checkoutHint && <p className="text-sm text-white/80">{checkoutHint}</p>}
        </div>
      )}

      {screen === "done" && (
        <div className="mx-auto flex min-h-dvh w-full max-w-lg flex-col gap-4 px-4 py-8">
          <h1 className="text-2xl font-semibold">Заказ #{orderId} сохранён</h1>
          <p className="text-white/80">
            Сумма {orderTotal ? formatRub(orderTotal) : ""}. Бот в этот чат статус не пишет.
          </p>
          <GlassButton size="lg" material="tinted" className="bg-white text-neutral-900" onClick={() => closeBot()}>
            Открыть бота
          </GlassButton>
          <GlassButton size="lg" material="tinted" className="bg-white text-neutral-900" onClick={openCatalogAtModel}>
            В каталог
          </GlassButton>
        </div>
      )}
    </main>
  )
}