/**
 * PersistentWallsTable — cobertura del panel de muros persistentes.
 *
 * El componente no tenia ningun test, asi que un error de sintaxis o un cambio
 * de copy pasaban sin que nada avisara. Se agrego al cambiar la semantica del
 * panel (2026-08-03): la lista dejo de ser un test de significancia ("qty media
 * >= 3x el promedio", inalcanzable sobre datos promediados en el tiempo) y paso
 * a ser un RANKING de los niveles mas pesados y sostenidos. La copia tenia que
 * dejar de prometer "muros significativos", porque figurar en la lista ya no
 * implica destacarse del resto.
 */
import { describe, it, expect, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import useStore from '../hooks/useStore'
import PersistentWallsTable from './PersistentWallsTable'

/** Poblar el store como lo hace el backend via WS. */
function setDepth(overrides = {}) {
  useStore.setState({
    indicators: {
      depth: {
        persistent_analysis_quality: 'HIGH',
        persistent_bid_walls_count: 3,
        persistent_ask_walls_count: 2,
        ...overrides,
      },
    },
  })
}

describe('PersistentWallsTable', () => {
  beforeEach(() => {
    useStore.setState({ indicators: {} })
  })

  it('renders without crashing with an empty store', () => {
    render(<PersistentWallsTable />)
    expect(screen.getByText(/Muros Persistentes/)).toBeInTheDocument()
  })

  it('shows the accumulating-data state when there is no analysis yet', () => {
    render(<PersistentWallsTable />)
    expect(screen.getByText(/Acumulando datos/)).toBeInTheDocument()
  })

  it('renders the table once the analysis has data', () => {
    setDepth()
    render(<PersistentWallsTable />)
    expect(screen.getByText('Fuerza')).toBeInTheDocument()
    expect(screen.getByText('Persist.')).toBeInTheDocument()
  })

  it('no longer promises a significance test in its empty-range copy', () => {
    // Hay analisis (calidad HIGH) pero ningun nivel en la banda: es el estado
    // donde vivia la copia vieja "Sin muros significativos en rango +-3%".
    setDepth({ persistent_bid_walls_count: 0, persistent_ask_walls_count: 0 })
    render(<PersistentWallsTable />)

    expect(document.body.textContent).not.toContain('significativos')
    expect(screen.getByText(/Sin niveles sostenidos/)).toBeInTheDocument()
  })
})
