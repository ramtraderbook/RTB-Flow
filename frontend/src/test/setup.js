/**
 * Setup global para Vitest — corre antes de cada test file.
 *
 * - Extiende expect con matchers de @testing-library/jest-dom (toBeInTheDocument, etc.)
 * - Cleanup automático del DOM entre tests
 */
import '@testing-library/jest-dom/vitest'
import { afterEach } from 'vitest'
import { cleanup } from '@testing-library/react'

afterEach(() => {
  cleanup()
})
