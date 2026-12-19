import { useEffect, useState } from "react"

import { GlassButton } from "@/components/liquid-glass"
import {
  createStaffProduct,
  errorText,
  loadStaffProducts,
  patchStaffProduct,
  uploadStaffPhoto,
} from "@/lib/api"
import type { ShopLayout } from "@/lib/layout"
import { formatRub } from "@/lib/money"
import type { StaffProduct } from "@/lib/types"

const fieldClass =
  "rounded-2xl bg-black/30 px-4 py-3 text-base text-white outline-none focus-visible:ring-2 focus-visible:ring-white/70 focus-visible:ring-offset-2 focus-visible:ring-offset-[#0b1020]"

const FAMILIES: { code: string; label: string }[] = [
  { code: "own", label: "Отдельная кнопка" },
  { code: "iphone", label: "iPhone" },
  { code: "ipad", label: "iPad" },
  { code: "apple_watch", label: "Watch" },
  { code: "airpods", label: "AirPods" },
  { code: "macbook", label: "Mac" },
  { code: "samsung", label: "Samsung" },
  { code: "other", label: "Прочее" },
]

export function StaffScreen({
  layout,
  onBack,
}: {
  layout: ShopLayout
  onBack: () => void
}) {
  const [items, setItems] = useState<StaffProduct[]>([])
  const [error, setError] = useState("")
  const [title, setTitle] = useState("")
  const [price, setPrice] = useState("")
  const [family, setFamily] = useState("own")
  const [busyId, setBusyId] = useState<number | null>(null)

  async function reload() {
    const payload = await loadStaffProducts()
    setItems(payload.items)
  }

  useEffect(() => {
    reload().catch((caught: unknown) => setError(errorText(caught)))
  }, [])

  async function run(id: number | null, work: () => Promise<void>) {
    setBusyId(id)
    setError("")
    try {
      await work()
      await reload()
    } catch (caught) {
      setError(errorText(caught))
    } finally {
      setBusyId(null)
    }
  }

  return (
    <div
      className={`mx-auto flex min-h-dvh w-full ${layout.shellClass} flex-col gap-4`}
      style={layout.padStyle}
    >
      <GlassButton size="md" material="tinted" className="w-fit bg-white text-neutral-900" onClick={onBack}>
        Назад
      </GlassButton>
      <h1 className="text-2xl font-semibold">Товары</h1>
      {error && <p className="text-sm text-red-200">{error}</p>}
      <div className="flex flex-col gap-2 rounded-2xl bg-black/30 p-4">
        <p className="font-semibold">Добавить товар</p>
        <input className={fieldClass} placeholder="Название" value={title} onChange={(event) => setTitle(event.target.value)} />
        <input className={fieldClass} placeholder="Цена" inputMode="decimal" value={price} onChange={(event) => setPrice(event.target.value)} />
        <select className={fieldClass} value={family} onChange={(event) => setFamily(event.target.value)}>
          {FAMILIES.map((item) => (
            <option key={item.code} value={item.code}>
              {item.label}
            </option>
          ))}
        </select>
        <GlassButton
          size="md"
          material="tinted"
          className="bg-white text-neutral-900"
          disabled={busyId != null}
          onClick={() =>
            void run(0, async () => {
              await createStaffProduct({ title, family, price })
              setTitle("")
              setPrice("")
            })
          }
        >
          Создать
        </GlassButton>
      </div>
      <ul className="flex flex-col gap-3">
        {items.map((item) => (
          <li key={item.id} className="flex flex-col gap-2 rounded-2xl bg-black/30 p-4">
            <p className="font-semibold">
              {item.title}
              {item.hidden ? " · скрыт" : ""}
              {!item.published ? " · нет фото" : ""}
            </p>
            <p className="text-sm tabular-nums">{formatRub(item.price_min)}</p>
            {item.manual && (
              <GlassButton
                size="sm"
                material="tinted"
                className="w-fit bg-white text-neutral-900"
                disabled={busyId != null}
                onClick={() => {
                  const nextTitle = window.prompt("Название", item.title)
                  const nextPrice = window.prompt("Цена", item.price_min)
                  if (!nextTitle || !nextPrice) return
                  void run(item.id, async () => {
                    await patchStaffProduct(item.id, { title: nextTitle, price: nextPrice })
                  })
                }}
              >
                Изменить
              </GlassButton>
            )}
            <label className="text-sm text-white/80">
              Фото
              <input
                type="file"
                accept="image/jpeg,image/png,image/webp"
                className="mt-1 block w-full text-sm"
                disabled={busyId != null}
                onChange={(event) => {
                  const file = event.target.files?.[0]
                  event.target.value = ""
                  if (!file) return
                  void run(item.id, async () => {
                    await uploadStaffPhoto(item.id, file, item.colors[0] ?? "")
                  })
                }}
              />
            </label>
            <GlassButton
              size="sm"
              material="tinted"
              className="w-fit bg-white text-neutral-900"
              disabled={busyId != null}
              onClick={() =>
                void run(item.id, async () => {
                  await patchStaffProduct(item.id, { hidden: !item.hidden })
                })
              }
            >
              {item.hidden ? "Показать" : "Скрыть"}
            </GlassButton>
          </li>
        ))}
      </ul>
    </div>
  )
}
