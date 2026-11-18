// Unset keeps the existing all-in-one application.
export function getAppProfile(): 'data' | 'lab' | 'all' {
  const profile = import.meta.env.VITE_APP_PROFILE
  return profile === 'data' || profile === 'lab' ? profile : 'all'
}

// Only an explicit HTTP(S) Data UI origin can be used for cross-profile links.
export function getDataUiUrl(): string | null {
  try {
    const url = new URL(import.meta.env.VITE_DATA_UI_URL)
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return null
    return url.origin
  } catch {
    return null
  }
}
