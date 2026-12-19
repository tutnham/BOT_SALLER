import { useEffect, useState } from "react"

import { telegramApp } from "./telegram"

export type ShopLayout = {
  platform: string
  width: number
  cols: 2 | 3 | 4
  shellClass: string
  padStyle: { paddingTop: string; paddingBottom: string; paddingLeft: string; paddingRight: string }
}

const DESKTOP = new Set(["tdesktop", "macos", "linux", "unigram"])

function inset(value: number | undefined): number {
  return typeof value === "number" && value > 0 ? value : 0
}

function readLayout(): ShopLayout {
  const app = telegramApp()
  const platform = app?.platform || "unknown"
  const width = window.innerWidth
  const desktop = DESKTOP.has(platform) || width >= 960
  const cols: 2 | 3 | 4 = width < 420 ? 2 : width < 800 ? 3 : desktop ? 4 : 3
  const safe = app?.safeAreaInset
  const content = app?.contentSafeAreaInset
  return {
    platform,
    width,
    cols,
    shellClass: desktop || width >= 800 ? "max-w-5xl" : "max-w-lg",
    padStyle: {
      paddingTop: `${12 + inset(safe?.top) + inset(content?.top)}px`,
      paddingBottom: `${16 + inset(safe?.bottom) + inset(content?.bottom)}px`,
      paddingLeft: `${16 + inset(safe?.left) + inset(content?.left)}px`,
      paddingRight: `${16 + inset(safe?.right) + inset(content?.right)}px`,
    },
  }
}

export function useShopLayout(): ShopLayout {
  const [layout, setLayout] = useState<ShopLayout>(() => readLayout())
  useEffect(() => {
    const sync = () => setLayout(readLayout())
    window.addEventListener("resize", sync)
    const app = telegramApp()
    app?.onEvent?.("viewportChanged", sync)
    app?.onEvent?.("safeAreaChanged", sync)
    app?.onEvent?.("contentSafeAreaChanged", sync)
    sync()
    return () => {
      window.removeEventListener("resize", sync)
      app?.offEvent?.("viewportChanged", sync)
      app?.offEvent?.("safeAreaChanged", sync)
      app?.offEvent?.("contentSafeAreaChanged", sync)
    }
  }, [])
  return layout
}

export function gridClass(cols: 2 | 3 | 4): string {
  if (cols === 4) return "grid grid-cols-4 gap-3"
  if (cols === 3) return "grid grid-cols-3 gap-3"
  return "grid grid-cols-2 gap-3"
}
