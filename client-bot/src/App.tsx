import { useEffect, useState } from "react"

import { GlassButton, GlassSlideToConfirm } from "@/components/liquid-glass"
import { createOrder, errorText, loadCatalog, loadProduct, loadStaffMe } from "@/lib/api"
import { addLine, changeQty, readCart, writeCart } from "@/lib/cart"
import { useShopLayout } from "@/lib/layout"
import { formatRub, sum } from "@/lib/money"
import { bootTelegram, closeBot, initData } from "@/lib/telegram"
import type { CartLine, CatalogItem, FamilyTile, Product } from "@/lib/types"
import { CatalogScreen } from "@/screens/CatalogScreen"
import { ProductScreen } from "@/screens/ProductScreen"
import { StaffScreen } from "@/screens/StaffScreen"

const fieldClass =
  "rounded-2xl bg-black/30 px-4 py-3 text-base text-white outline-none focus-visible:ring-2 focus-visible:ring-white/70 focus-visible:ring-offset-2 focus-visible:ring-offset-[#0b1020]"

type Screen = "catalog" | "product" | "cart" | "checkout" | "done" | "staff"

function orderKey(): string {
  const stored = sessionStorage.getItem("shop-order-key")
  if (stored) return stored
  const key = crypto.randomUUID().replace(/-/g, "")
  sessionStorage.setItem("shop-order-key", key)
  return key
}

export default function App() {
  const layout = useShopLayout()
  const [screen, setScreen] = useState<Screen>("catalog")
  const [catalogFamily, setCatalogFamily] = useState<string | null>(null)
  const [families, setFamilies] = useState<FamilyTile[]>([])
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
  const [staff, setStaff] = useState(false)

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
    if (!initData()) return
    loadStaffMe()
      .then((payload) => setStaff(payload.staff))
      .catch(() => setStaff(false))
  }, [])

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

  const shell = `mx-auto flex min-h-dvh w-full ${layout.shellClass} flex-col gap-4`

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
        <CatalogScreen
          layout={layout}
          catalogFamily={catalogFamily}
          families={families}
          items={items}
          catalogLoading={catalogLoading}
          catalogError={catalogError}
          notice={notice}
          cartCount={cart.length}
          openingId={openingId}
          staff={staff}
          onReload={() => setCatalogReload((value) => value + 1)}
          onOpenFamily={(code) => setCatalogFamily(code)}
          onBackFamilies={() => setCatalogFamily(null)}
          onOpenProduct={(id) => void openProduct(id)}
          onOpenCart={() => setScreen("cart")}
          onOpenStaff={() => setScreen("staff")}
        />
      )}

      {screen === "staff" && staff && (
        <StaffScreen
          layout={layout}
          onBack={() => {
            setCatalogReload((value) => value + 1)
            setScreen("catalog")
          }}
        />
      )}

      {screen === "product" && product && !selected && (
        <div className={shell} style={layout.padStyle}>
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
          shellClass={layout.shellClass}
          padStyle={layout.padStyle}
          onBack={openCatalogAtGeneration}
          onOpenCart={() => setScreen("cart")}
          onAdd={(line) => setCart((current) => addLine(current, line))}
        />
      )}

      {screen === "cart" && (
        <div className={shell} style={layout.padStyle}>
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
        <div className={shell} style={layout.padStyle}>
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
        <div className={`${shell} py-8`} style={layout.padStyle}>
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
