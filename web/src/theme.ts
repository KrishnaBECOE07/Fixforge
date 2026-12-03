export type Theme = 'system' | 'light' | 'dark'

const storageKey = 'fixforge.theme'
export const colorSchemeQuery = '(prefers-color-scheme: dark)'

export function readTheme(): Theme {
  try {
    const saved = window.localStorage.getItem(storageKey)
    return saved === 'light' || saved === 'dark' ? saved : 'system'
  } catch {
    return 'system'
  }
}

export function applyTheme(theme: Theme) {
  const dark = theme === 'dark' || (theme === 'system' && window.matchMedia(colorSchemeQuery).matches)
  const root = document.documentElement
  root.dataset.theme = dark ? 'dark' : 'light'
  const surface = getComputedStyle(root).getPropertyValue('--app-bg').trim()
  if (surface) document.querySelector('meta[name="theme-color"]')?.setAttribute('content', surface)
}

export function saveTheme(theme: Theme) {
  try {
    window.localStorage.setItem(storageKey, theme)
  } catch {
    // The current session can still switch themes when storage is unavailable.
  }
}
