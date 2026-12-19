type SafeArea = { top: number; bottom: number; left: number; right: number }

type TelegramWebApp = {
  initData: string
  platform?: string
  viewportStableHeight?: number
  safeAreaInset?: SafeArea
  contentSafeAreaInset?: SafeArea
  ready: () => void
  expand: () => void
  close: () => void
  onEvent?: (event: string, handler: () => void) => void
  offEvent?: (event: string, handler: () => void) => void
}

declare global {
  interface Window {
    Telegram?: { WebApp?: TelegramWebApp }
  }
}

export function initData(): string {
  return window.Telegram?.WebApp?.initData ?? ""
}

export function bootTelegram(): void {
  const app = window.Telegram?.WebApp
  app?.ready()
  app?.expand()
}

export function closeBot(): void {
  window.Telegram?.WebApp?.close()
}

export function telegramApp(): TelegramWebApp | undefined {
  return window.Telegram?.WebApp
}
