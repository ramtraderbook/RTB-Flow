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
  // Isolate localStorage between tests. Components now persist state there
  // (e.g. the Robustness panel stores the active job_id for reattach-after-F5);
  // without a clear, a job_id written by one test would leak into the next
  // test's mount and fire an unexpected reattach fetch.
  try {
    localStorage.clear()
  } catch {
    /* jsdom without storage — ignore */
  }
})
