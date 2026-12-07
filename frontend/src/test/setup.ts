import { cleanup } from '@testing-library/react'
import { afterEach, vi } from 'vitest'
import { setBrowserEmployee } from '../api'

afterEach(() => {
  cleanup()
  setBrowserEmployee(null)
  vi.unstubAllGlobals()
  localStorage.clear()
  sessionStorage.clear()
})
