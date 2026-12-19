import { GlassButton, GlassCard } from "@/components/liquid-glass"
import { gridClass, type ShopLayout } from "@/lib/layout"
import { formatRub } from "@/lib/money"
import type { CatalogItem, FamilyTile } from "@/lib/types"

const FAMILY: Record<string, string> = {
  iphone: "iPhone",
  ipad: "iPad",
  apple_watch: "Watch",
  airpods: "AirPods",
  macbook: "Mac",
  samsung: "Samsung",
  other: "Ещё",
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

export function CatalogScreen({
  layout,
  catalogFamily,
  families,
  items,
  catalogLoading,
  catalogError,
  notice,
  cartCount,
  openingId,
  staff,
  onReload,
  onOpenFamily,
  onBackFamilies,
  onOpenProduct,
  onOpenCart,
  onOpenStaff,
}: {
  layout: ShopLayout
  catalogFamily: string | null
  families: FamilyTile[]
  items: CatalogItem[]
  catalogLoading: boolean
  catalogError: string
  notice: string
  cartCount: number
  openingId: number | null
  staff: boolean
  onReload: () => void
  onOpenFamily: (code: string) => void
  onBackFamilies: () => void
  onOpenProduct: (id: number) => void
  onOpenCart: () => void
  onOpenStaff: () => void
}) {
  const familyLabel =
    families.find((tile) => tile.code === catalogFamily)?.label ??
    (catalogFamily ? (FAMILY[catalogFamily] ?? catalogFamily) : "")
  return (
    <div
      className={`mx-auto flex min-h-dvh w-full ${layout.shellClass} flex-col gap-4`}
      style={layout.padStyle}
    >
      <header className="flex shrink-0 items-center gap-3">
        <h1 className="text-xl font-semibold">Витрина</h1>
        {staff && (
          <GlassButton size="md" material="tinted" className="bg-white text-neutral-900" onClick={onOpenStaff}>
            Товары
          </GlassButton>
        )}
        <GlassButton
          size="md"
          material="tinted"
          className="ml-auto bg-white text-neutral-900"
          onClick={onOpenCart}
        >
          Корзина{cartCount ? ` ${cartCount}` : ""}
        </GlassButton>
      </header>
      {catalogError && (
        <div role="alert" className="flex shrink-0 flex-col gap-2 rounded-2xl bg-red-950/60 px-4 py-3 text-sm text-red-200">
          <p>{catalogError}</p>
          <GlassButton size="sm" material="tinted" className="w-fit bg-white text-neutral-900" onClick={onReload}>
            Повторить
          </GlassButton>
        </div>
      )}
      {notice && !catalogError && <p className="shrink-0 text-sm text-white/80">{notice}</p>}
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-y-contain pb-6">
        {catalogFamily == null ? (
          <div className="flex flex-col gap-3 pt-2">
            <p className="text-center text-sm text-white/80">Выберите модель</p>
            {catalogLoading && (
              <div className={gridClass(layout.cols)}>
                {[0, 1, 2, 3].map((key) => (
                  <div key={key} className="h-36 animate-pulse rounded-3xl bg-white/15" />
                ))}
              </div>
            )}
            {!catalogLoading && families.length === 0 && !catalogError && (
              <p className="text-center text-sm text-white/80">Карточки появятся, когда у позиций будет фото.</p>
            )}
            {!catalogLoading && families.length > 0 && (
              <div className={gridClass(layout.cols)}>
                {families.map((tile) => (
                  <GlassCard
                    key={tile.code}
                    role="button"
                    tabIndex={0}
                    aria-label={tile.label}
                    className="flex cursor-pointer flex-col gap-2 p-3"
                    onClick={() => onOpenFamily(tile.code)}
                    onKeyDown={(event) => {
                      if (event.key === "Enter") onOpenFamily(tile.code)
                    }}
                  >
                    <img
                      src={tile.image_url}
                      alt=""
                      loading="lazy"
                      className="aspect-square h-auto w-full rounded-2xl object-cover"
                    />
                    <p className="text-center text-sm font-semibold leading-tight">{tile.label}</p>
                  </GlassCard>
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
              onClick={onBackFamilies}
            >
              Назад
            </GlassButton>
            <p className="text-sm text-white/80">{familyLabel} · выберите поколение</p>
            {items.length === 0 && !catalogError && !catalogLoading && (
              <p className="text-sm text-white/80">В этой категории пока нет карточек.</p>
            )}
            <div className={gridClass(layout.cols)}>
              {items.map((item) => (
                <GlassCard
                  key={item.id}
                  role="button"
                  tabIndex={openingId === item.id ? -1 : 0}
                  aria-busy={openingId === item.id || undefined}
                  aria-label={item.title}
                  className={`relative flex cursor-pointer flex-col gap-2 p-3 ${openingId === item.id ? "pointer-events-none opacity-70" : ""}`}
                  onClick={() => onOpenProduct(item.id)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") onOpenProduct(item.id)
                  }}
                >
                  {openingId === item.id && (
                    <span
                      aria-hidden
                      className="absolute top-3 right-3 size-5 animate-spin rounded-full border-2 border-white/30 border-t-white"
                    />
                  )}
                  <img src={item.image_url} alt="" loading="lazy" className="h-auto w-full rounded-2xl" />
                  <p className="text-sm font-semibold leading-tight">{generationLabel(item.title, item.family)}</p>
                  <p className="text-sm tabular-nums">от {formatRub(item.price_min)}</p>
                </GlassCard>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
