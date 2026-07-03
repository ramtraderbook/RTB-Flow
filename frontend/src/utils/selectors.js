// Utilidades de selección para acotar suscripciones de Zustand.

/**
 * Devuelve un objeto nuevo solo con las claves de `obj` que empiezan con
 * alguno de los prefijos dados. Determinística y pura — no muta `obj`.
 *
 * @param {Record<string, any> | null | undefined} obj - objeto fuente (ej. módulo de indicadores).
 * @param {string[]} prefixes - lista de prefijos a incluir.
 * @returns {Record<string, any>} objeto filtrado (o `{}` si no hay coincidencias / obj es null/undefined).
 */
export function pickByPrefix(obj, prefixes) {
  if (obj === null || obj === undefined) return {}
  if (!Array.isArray(prefixes) || prefixes.length === 0) return {}

  const result = {}
  for (const key of Object.keys(obj)) {
    if (prefixes.some((prefix) => key.startsWith(prefix))) {
      result[key] = obj[key]
    }
  }
  return result
}
