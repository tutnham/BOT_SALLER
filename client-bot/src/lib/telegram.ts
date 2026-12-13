type TelegramWebApp = {
  initData: string
  ready: () => void
  expand: () => void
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
