import { useState, useEffect } from 'react'
import { useGeneratorStore } from '../../hooks/useGenerator'
import { playGeneratorDoneSound, primeGeneratorDoneSound } from '../../utils/generatorSound'

// ── Estilos ───────────────────────────────────────────────────────────────────
const S = {
  wrap: {
    background: '#111827',
    border: '1px solid #1f2937',
    borderRadius: 8,
    padding: '12px 14px',
    fontFamily: 'monospace',
    fontSize: 12,
    color: '#e5e7eb',
  },
  title: { fontWeight: 'bold', color: '#f9fafb', fontSize: 13, marginBottom: 10 },
  label: { color: '#6b7280', marginBottom: 3, fontSize: 11 },
  input: {
    background: '#0f172a',
    border: '1px solid #374151',
    borderRadius: 4,
    color: '#e5e7eb',
    padding: '4px 8px',
    fontFamily: 'monospace',
    fontSize: 12,
    outline: 'none',
    width: '100%',
  },
  select: {
    background: '#0f172a',
    border: '1px solid #374151',
    borderRadius: 4,
    color: '#e5e7eb',
    padding: '4px 8px',
    fontFamily: 'monospace',
    fontSize: 12,
    outline: 'none',
    cursor: 'pointer',
    width: '100%',
  },
  row: { display: 'flex', gap: 8, marginBottom: 8, flexWrap: 'wrap' },
  col: { flex: 1, minWidth: 80 },
  section: {
    marginTop: 10,
    marginBottom: 6,
    color: '#9ca3af',
    fontSize: 11,
    borderBottom: '1px solid #1f2937',
    paddingBottom: 3,
    letterSpacing: '0.06em',
  },
  tab: (active) => ({
    padding: '5px 14px',
    borderRadius: '4px 4px 0 0',
    background: active ? '#1e293b' : 'transparent',
    color: active ? '#f9fafb' : '#6b7280',
    fontFamily: 'monospace',
    fontSize: 11,
    fontWeight: active ? 'bold' : 'normal',
    border: 'none',
    cursor: 'pointer',
    letterSpacing: '0.06em',
  }),
  chip: (active, color) => ({
    padding: '2px 8px',
    borderRadius: 4,
    border: `1px solid ${active ? (color || '#3b82f6') : '#374151'}`,
    background: active ? `${color || '#3b82f6'}22` : 'transparent',
    color: active ? (color || '#93c5fd') : '#6b7280',
    fontFamily: 'monospace',
    fontSize: 10,
    cursor: 'pointer',
    userSelect: 'none',
    whiteSpace: 'nowrap',
  }),
  toggle: (on) => ({
    width: 32,
    height: 16,
    borderRadius: 8,
    background: on ? '#22c55e' : '#374151',
    position: 'relative',
    cursor: 'pointer',
    transition: 'background 0.2s',
    flexShrink: 0,
  }),
  toggleThumb: (on) => ({
    width: 12,
    height: 12,
    borderRadius: '50%',
    background: '#fff',
    position: 'absolute',
    top: 2,
    left: on ? 18 : 2,
    transition: 'left 0.2s',
  }),
  btnRun: (disabled) => ({
    background: disabled ? '#1f2937' : '#2563eb',
    color: disabled ? '#4b5563' : '#fff',
    border: 'none',
    borderRadius: 6,
    padding: '8px 20px',
    fontFamily: 'monospace',
    fontSize: 13,
    fontWeight: 'bold',
    cursor: disabled ? 'not-allowed' : 'pointer',
    width: '100%',
    marginTop: 6,
    letterSpacing: '0.05em',
  }),
  btnStop: {
    background: '#7f1d1d',
    color: '#fca5a5',
    border: '1px solid #ef4444',
    borderRadius: 6,
    padding: '7px 20px',
    fontFamily: 'monospace',
    fontSize: 12,
    fontWeight: 'bold',
    cursor: 'pointer',
    width: '100%',
    marginTop: 6,
    letterSpacing: '0.05em',
  },
  textarea: {
    background: '#0f172a',
    border: '1px solid #374151',
    borderRadius: 4,
    color: '#e5e7eb',
    padding: '8px',
    fontFamily: 'monospace',
    fontSize: 11,
    outline: 'none',
    width: '100%',
    resize: 'vertical',
    lineHeight: 1.6,
    tabSize: 2,
  },
  checkRow: { display: 'flex', alignItems: 'center', gap: 6, marginBottom: 4 },
  checkBox: {
    width: 13,
    height: 13,
    cursor: 'pointer',
    accentColor: '#3b82f6',
  },
  checkBoxEmerald: {
    width: 13,
    height: 13,
    cursor: 'pointer',
    accentColor: '#34d399',
  },
  yamlError: {
    background: '#1c1917',
    border: '1px solid #7f1d1d',
    borderRadius: 4,
    padding: '6px 10px',
    color: '#fca5a5',
    fontSize: 11,
    marginTop: 4,
  },
}

// ── Chips multi-select ────────────────────────────────────────────────────────

function ChipSelect({ options, value, onChange, color }) {
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
      {options.map((opt) => {
        const isActive = value.includes(opt.value)
        return (
          <button
            key={opt.value}
            style={S.chip(isActive, color)}
            onClick={() => {
              if (isActive) {
                if (value.length === 1) return // al menos 1
                onChange(value.filter((v) => v !== opt.value))
              } else {
                onChange([...value, opt.value])
              }
            }}
          >
            {opt.label}
          </button>
        )
      })}
    </div>
  )
}

// ── Toggle ────────────────────────────────────────────────────────────────────

function Toggle({ value, onChange }) {
  return (
    <div style={S.toggle(value)} onClick={() => onChange(!value)}>
      <div style={S.toggleThumb(value)} />
    </div>
  )
}

function SoundNotificationControl({ enabled, onChange }) {
  return (
    <div
      style={{
        background: '#0f172a',
        border: `1px solid ${enabled ? '#22c55e' : '#374151'}`,
        borderRadius: 6,
        padding: '8px 10px',
        marginBottom: 8,
      }}
      title="Reproduce un aviso sonoro cuando termina un run AUTO, MANUAL o LLM."
    >
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10 }}>
        <div>
          <div style={{ color: enabled ? '#4ade80' : '#9ca3af', fontSize: 11, fontWeight: 'bold', letterSpacing: '0.04em' }}>
            NOTIFICACION SONORA: {enabled ? 'ON' : 'OFF'}
          </div>
          <div style={{ color: '#6b7280', fontSize: 10, marginTop: 2 }}>
            Aviso al terminar AUTO, MANUAL o LLM
          </div>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <button
            type="button"
            style={{
              background: 'transparent',
              border: '1px solid #374151',
              borderRadius: 4,
              color: '#9ca3af',
              padding: '2px 8px',
              fontFamily: 'monospace',
              fontSize: 10,
              cursor: 'pointer',
            }}
            onClick={() => {
              primeGeneratorDoneSound()
              playGeneratorDoneSound()
            }}
          >
            PROBAR
          </button>
          <Toggle
            value={enabled}
            onChange={(v) => {
              if (v) primeGeneratorDoneSound()
              onChange(v)
            }}
          />
        </div>
      </div>
    </div>
  )
}

// ── YAML placeholder ──────────────────────────────────────────────────────────

const YAML_PLACEHOLDER = `name: mi_estrategia
direction: LONG
allowed_market_modes:
  - TRENDING_BULLISH
  - RANGE
required_conditions:
  - module: orderflow
    indicator: delta_current
    operator: ">"
    value: 500
    timeframe: "5m"
  - module: depth
    indicator: dom_imbalance_pct
    operator: ">"
    value: 40
optional_conditions:
  min_required: 1
  conditions:
    - module: orderflow
      indicator: absorption_detected
      operator: "=="
      value: true
      description: absorcion detectada
stop_loss:
  type: fixed_pct
  value: 0.5
take_profit:
  type: rr_ratio
  value: 1.5
take_profit_2:
  type: rr_ratio
  value: 2.5
position_size:
  sizing_mode: convergence   # convergence | fixed_usd
  base_pct: 1.0
  per_extra_optional: 0.25
  max_pct: 2.5
  # Para fixed_usd usar:
  # sizing_mode: fixed_usd
  # fixed_usd_amount: 100.0
exit_config:
  trailing:
    type: breakeven
  tp1_close_pct: 100
  max_hold_seconds: 14400
  context_invalidation: false`

// ── YAML patch/parse utilities (sin dependencia externa) ─────────────────────
// Parseador mínimo: extrae valores de claves simples en cualquier nivel de indentación.
// Solo resuelve los campos que usamos en los overrides.

function yamlGetValue(content, key) {
  // Busca "key: valor" — devuelve el valor como string o null
  const re = new RegExp(`^\\s*${key}:\\s*(.+)$`, 'm')
  const m = content.match(re)
  if (!m) return null
  const raw = m[1].trim().replace(/^['"]|['"]$/g, '')
  return raw
}

function yamlGetBool(content, key, defaultVal = null) {
  const v = yamlGetValue(content, key)
  if (v === null) return defaultVal
  if (v === 'true') return true
  if (v === 'false') return false
  return defaultVal
}

function yamlGetNumber(content, key, defaultVal = null) {
  const v = yamlGetValue(content, key)
  if (v === null) return defaultVal
  const n = parseFloat(v)
  return isNaN(n) ? defaultVal : n
}

function yamlGetString(content, key, defaultVal = null) {
  const v = yamlGetValue(content, key)
  return v ?? defaultVal
}

function yamlGetTopLevelSection(content, section) {
  const re = new RegExp(`^${section}:[\\s\\S]*?(?=\\n\\w|$)`, 'm')
  const m = content.match(re)
  return m ? m[0] : ''
}

function yamlGetIndentedSection(content, section, indent = 2) {
  const spaces = ' '.repeat(indent)
  const re = new RegExp(`^${spaces}${section}:.*(?:\\n${spaces}  .*)*`, 'm')
  const m = content.match(re)
  return m ? m[0] : ''
}

// Reemplaza o agrega una sección completa al final del YAML
// section: nombre de la sección (ej. "exit_config")
// lines: string de las líneas de esa sección (con indentación correcta)
function yamlReplaceSection(content, section, lines) {
  // Intenta eliminar el bloque existente de esa sección
  // Un bloque comienza en ^section: y termina cuando aparece otra clave de primer nivel o EOF
  const blockRe = new RegExp(
    `^${section}:[\\s\\S]*?(?=\\n[\\w#]|$)`,
    'm'
  )
  if (blockRe.test(content)) {
    return content.replace(blockRe, lines)
  }
  // Si no existe la sección, agregarla al final
  return content.trimEnd() + '\n' + lines + '\n'
}

// Construye el bloque YAML de exit_config a partir de los overrides
function buildExitConfigBlock(ov) {
  const lines = ['exit_config:']
  // stop_loss dentro de exit_config (v2.0)
  lines.push(`  stop_loss:`)
  lines.push(`    type: pct_from_entry`)
  lines.push(`    value: ${ov.sl_pct}`)
  lines.push(`  tp1_rr: ${ov.tp1_rr}`)
  lines.push(`  tp1_close_pct: ${ov.tp1_close_pct}`)
  lines.push(`  trailing:`)
  lines.push(`    enabled: ${ov.trailing_enabled}`)
  if (ov.trailing_enabled) lines.push(`    type: ${ov.trailing_type}`)
  lines.push(`  context_invalidation: ${ov.context_invalidation}`)
  lines.push(`  exit_on_exhaustion: ${ov.exit_on_exhaustion}`)
  lines.push(`  max_hold_seconds: ${ov.max_hold_seconds}`)
  return lines.join('\n')
}

// Construye el bloque YAML de position_size a partir de los overrides
function buildPositionSizeBlock(ov) {
  const lines = ['position_size:']
  lines.push(`  sizing_mode: ${ov.sizing_mode}`)
  if (ov.sizing_mode === 'fixed_usd') {
    lines.push(`  fixed_usd_amount: ${ov.fixed_usd_amount}`)
  } else {
    lines.push(`  base_pct: ${ov.base_pct}`)
    lines.push(`  per_extra_optional: ${ov.per_extra_optional}`)
    lines.push(`  max_pct: ${ov.max_pct}`)
  }
  return lines.join('\n')
}

// Aplica los overrides al YAML y devuelve el YAML parchado
function patchYamlWithOverrides(yamlContent, ov) {
  let patched = yamlContent
  patched = yamlReplaceSection(patched, 'exit_config', buildExitConfigBlock(ov))
  patched = yamlReplaceSection(patched, 'position_size', buildPositionSizeBlock(ov))
  return patched
}

// Lee los campos de exit_config / position_size del YAML actual para pre-poblar los controles
function parseOverridesFromYaml(yamlContent) {
  if (!yamlContent.trim()) return null
  const exitConfig = yamlGetTopLevelSection(yamlContent, 'exit_config') || yamlContent
  const stopLoss = yamlGetIndentedSection(exitConfig, 'stop_loss', 2) || exitConfig
  const trailing = yamlGetIndentedSection(exitConfig, 'trailing', 2)
  const positionSize = yamlGetTopLevelSection(yamlContent, 'position_size') || yamlContent
  return {
    sl_pct: yamlGetNumber(stopLoss, 'value', 0.5),
    tp1_rr: yamlGetNumber(exitConfig, 'tp1_rr', 2.0),
    tp1_close_pct: yamlGetNumber(exitConfig, 'tp1_close_pct', 100),
    trailing_enabled: yamlGetBool(trailing, 'enabled', yamlGetString(exitConfig, 'trailing') === 'null' ? false : false),
    trailing_type: yamlGetString(trailing, 'type', 'breakeven'),
    context_invalidation: yamlGetBool(exitConfig, 'context_invalidation', false),
    exit_on_exhaustion: yamlGetBool(exitConfig, 'exit_on_exhaustion', false),
    max_hold_seconds: yamlGetNumber(exitConfig, 'max_hold_seconds', 14400),
    sizing_mode: yamlGetString(positionSize, 'sizing_mode', 'convergence'),
    base_pct: yamlGetNumber(positionSize, 'base_pct', 1.0),
    per_extra_optional: yamlGetNumber(positionSize, 'per_extra_optional', 0.25),
    max_pct: yamlGetNumber(positionSize, 'max_pct', 2.5),
    fixed_usd_amount: yamlGetNumber(positionSize, 'fixed_usd_amount', 100.0),
  }
}

// Defaults de los overrides manuales
const DEFAULT_MANUAL_OVERRIDES = {
  sl_pct: 0.5,
  tp1_rr: 2.0,
  tp1_close_pct: 100,
  trailing_enabled: true,
  trailing_type: 'breakeven',
  context_invalidation: false,
  exit_on_exhaustion: false,
  max_hold_seconds: 14400,
  sizing_mode: 'convergence',
  base_pct: 1.0,
  per_extra_optional: 0.25,
  max_pct: 2.5,
  fixed_usd_amount: 100.0,
}

// ── ManualOverridesSection ────────────────────────────────────────────────────

function ManualOverridesSection({ overridesEnabled, setOverridesEnabled, overrides, setOverrides, yamlContent }) {
  const set = (partial) => setOverrides((prev) => ({ ...prev, ...partial }))

  const handleLoadFromYaml = () => {
    const parsed = parseOverridesFromYaml(yamlContent)
    if (parsed) setOverrides({ ...DEFAULT_MANUAL_OVERRIDES, ...parsed })
  }

  const priorityActive = overridesEnabled

  return (
    <div style={{
      marginTop: 12,
      marginBottom: 4,
      border: `1px solid ${priorityActive ? '#f59e0b55' : '#1f2937'}`,
      borderRadius: 6,
      background: priorityActive ? '#1a1500' : 'transparent',
      padding: '10px 12px',
      transition: 'all 0.2s',
    }}>
      {/* Header + toggle */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 6 }}>
        <span style={{
          fontFamily: 'monospace',
          fontSize: 11,
          fontWeight: 'bold',
          color: priorityActive ? '#f59e0b' : '#9ca3af',
          letterSpacing: '0.08em',
        }}>
          OVERRIDES MANUALES
        </span>
        <label style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
          <input
            type="checkbox"
            style={{ accentColor: '#f59e0b', cursor: 'pointer', width: 13, height: 13 }}
            checked={overridesEnabled}
            onChange={(e) => setOverridesEnabled(e.target.checked)}
          />
          <span style={{ color: priorityActive ? '#f59e0b' : '#6b7280', fontFamily: 'monospace', fontSize: 11 }}>
            Aplicar overrides al YAML antes de correr
          </span>
        </label>
      </div>

      {/* Priority notice */}
      <div style={{
        background: priorityActive ? '#2a1800' : '#0f172a',
        border: `1px solid ${priorityActive ? '#f59e0b' : '#374151'}`,
        borderRadius: 4,
        padding: '5px 10px',
        marginBottom: 8,
        fontSize: 10,
        fontFamily: 'monospace',
        color: priorityActive ? '#fbbf24' : '#6b7280',
      }}>
        {priorityActive
          ? '⚡ Prioridad: UI Overrides. Antes de correr, estos valores reemplazan exit_config/position_size en el YAML enviado.'
          : '📄 Prioridad: YAML. Los campos de abajo no modifican el backtest.'}
      </div>

      {/* Controles — siempre visibles, disabled si override off */}
      <div style={{ opacity: overridesEnabled ? 1 : 0.45, pointerEvents: overridesEnabled ? 'auto' : 'none' }}>
        {/* SL + TP1 */}
        <div style={S.section}>SALIDA — EXITS</div>
        <div style={S.row}>
          <div style={S.col}>
            <div style={S.label}>SL %</div>
            <input type="number" step={0.1} min={0.1} style={S.input}
              value={overrides.sl_pct}
              onChange={(e) => set({ sl_pct: +e.target.value })} />
          </div>
          <div style={S.col}>
            <div style={S.label}>TP1 RR</div>
            <input type="number" step={0.1} min={0.5} style={S.input}
              value={overrides.tp1_rr}
              onChange={(e) => set({ tp1_rr: +e.target.value })} />
          </div>
          <div style={S.col}>
            <div style={S.label}>TP1 CLOSE %</div>
            <input type="number" step={5} min={1} max={100} style={S.input}
              value={overrides.tp1_close_pct}
              onChange={(e) => set({ tp1_close_pct: +e.target.value })} />
          </div>
          <div style={S.col}>
            <div style={S.label}>MAX HOLD (s)</div>
            <input type="number" step={300} min={60} style={S.input}
              value={overrides.max_hold_seconds}
              onChange={(e) => set({ max_hold_seconds: +e.target.value })} />
          </div>
        </div>

        {/* Trailing */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
          <Toggle value={overrides.trailing_enabled} onChange={(v) => set({ trailing_enabled: v })} />
          <span style={{ color: overrides.trailing_enabled ? '#e5e7eb' : '#6b7280', fontSize: 11, fontFamily: 'monospace' }}>
            Trailing
          </span>
          {overrides.trailing_enabled && (
            <select style={{ ...S.select, width: 'auto', marginLeft: 4 }}
              value={overrides.trailing_type}
              onChange={(e) => set({ trailing_type: e.target.value })}>
              <option value="structure">Structure (VPOC/swing)</option>
              <option value="percentage">Percentage</option>
              <option value="breakeven">Breakeven</option>
            </select>
          )}
        </div>

        {/* Context invalidation + Exhaustion */}
        <div style={S.row}>
          <div style={S.col}>
            <div style={S.label}>CTX INVALIDATION</div>
            <select style={S.select}
              value={overrides.context_invalidation ? 'allow' : 'deny'}
              onChange={(e) => set({ context_invalidation: e.target.value === 'allow' })}>
              <option value="deny">deny (false)</option>
              <option value="allow">allow (true)</option>
            </select>
          </div>
          <div style={S.col}>
            <div style={S.label}>EXHAUSTION EXIT</div>
            <select style={S.select}
              value={overrides.exit_on_exhaustion ? 'allow' : 'deny'}
              onChange={(e) => set({ exit_on_exhaustion: e.target.value === 'allow' })}>
              <option value="deny">deny (false)</option>
              <option value="allow">allow (true)</option>
            </select>
          </div>
        </div>

        {/* Position Sizing */}
        <div style={S.section}>POSITION SIZING</div>
        <div style={{ marginBottom: 8 }}>
          <div style={S.label}>MODO</div>
          <div style={{ display: 'flex', gap: 6 }}>
            {[
              { value: 'convergence', label: 'Convergencia (% capital)' },
              { value: 'fixed_usd', label: 'Monto fijo (USD)' },
            ].map((opt) => (
              <label key={opt.value} style={{ display: 'flex', alignItems: 'center', gap: 4, cursor: 'pointer' }}>
                <input
                  type="radio"
                  name="ov_sizing_mode"
                  style={{ accentColor: '#3b82f6', cursor: 'pointer' }}
                  checked={overrides.sizing_mode === opt.value}
                  onChange={() => set({ sizing_mode: opt.value })}
                />
                <span style={{ color: overrides.sizing_mode === opt.value ? '#93c5fd' : '#6b7280', fontSize: 11, fontFamily: 'monospace' }}>
                  {opt.label}
                </span>
              </label>
            ))}
          </div>
        </div>

        {overrides.sizing_mode === 'convergence' && (
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>BASE %</div>
              <input type="number" step={0.1} min={0.1} style={S.input}
                value={overrides.base_pct}
                onChange={(e) => set({ base_pct: +e.target.value })} />
            </div>
            <div style={S.col}>
              <div style={S.label}>+% EXTRA OPC</div>
              <input type="number" step={0.05} min={0} style={S.input}
                value={overrides.per_extra_optional}
                onChange={(e) => set({ per_extra_optional: +e.target.value })} />
            </div>
            <div style={S.col}>
              <div style={S.label}>MAX %</div>
              <input type="number" step={0.5} min={0.1} style={S.input}
                value={overrides.max_pct}
                onChange={(e) => set({ max_pct: +e.target.value })} />
            </div>
          </div>
        )}

        {overrides.sizing_mode === 'fixed_usd' && (
          <div style={S.row}>
            <div style={{ ...S.col, maxWidth: 160 }}>
              <div style={S.label}>MONTO FIJO (USDT)</div>
              <input type="number" step={10} min={1} style={S.input}
                value={overrides.fixed_usd_amount}
                onChange={(e) => set({ fixed_usd_amount: +e.target.value })} />
            </div>
          </div>
        )}
      </div>

      {/* Botón: Cargar desde YAML */}
      <button
        type="button"
        onClick={handleLoadFromYaml}
        title="Parsea el YAML actual y pre-popula estos controles con los valores de exit_config y position_size."
        style={{
          marginTop: 8,
          background: 'transparent',
          border: '1px solid #374151',
          borderRadius: 4,
          color: '#9ca3af',
          padding: '3px 10px',
          fontFamily: 'monospace',
          fontSize: 11,
          cursor: 'pointer',
        }}
      >
        ↓ Cargar desde YAML
      </button>
    </div>
  )
}

// ── Validacion local de YAML ──────────────────────────────────────────────────

function validateYaml(content) {
  const errors = []
  if (!content.trim()) return ['El YAML no puede estar vacio']
  if (!content.includes('name:')) errors.push('Falta campo: name')
  if (!content.includes('direction:')) errors.push('Falta campo: direction')

  // Schema-aware: acepta el formato nuevo (v2.0, usado por LLM Generator)
  // y el formato legacy (entry_conditions + take_profit top-level).
  // Backend strategy_loader.py:70-75 ya acepta ambos via backward compat.
  // Bug fix: antes el validator solo chequeaba el legacy, lo que rechazaba
  // los YAMLs producidos por el LLM Generator (v2.0).
  const hasV2Conditions = content.includes('required_conditions:')
  const hasLegacyConditions = content.includes('entry_conditions:')
  if (!hasV2Conditions && !hasLegacyConditions) {
    errors.push('Falta campo: required_conditions (o entry_conditions en formato legacy)')
  }

  // stop_loss: en v2.0 va dentro de exit_config; en legacy va top-level.
  // En ambos casos la palabra "stop_loss:" aparece en el YAML.
  if (!content.includes('stop_loss:')) errors.push('Falta campo: stop_loss')

  // take_profit: en v2.0 se usa tp1_rr dentro de exit_config (no take_profit
  // top-level). En legacy se usa take_profit:. Aceptamos cualquiera.
  const hasV2TP = content.includes('tp1_rr:') || content.includes('tp1_close_pct:')
  const hasLegacyTP = content.includes('take_profit:')
  if (!hasV2TP && !hasLegacyTP) {
    errors.push('Falta campo: tp1_rr (en exit_config) o take_profit (legacy)')
  }

  const lines = content.split('\n').filter((l) => l.trim() && !l.startsWith('#'))
  if (lines.length < 5) errors.push('YAML muy corto — parece incompleto')
  return errors
}

async function validateYamlForManualRun(content) {
  const localErrors = validateYaml(content)
  if (localErrors.length > 0) return localErrors

  try {
    const res = await fetch('/api/generator/validate-yaml', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ yaml_content: content }),
    })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) return [data.detail || `Error validando YAML (HTTP ${res.status})`]
    return [data.message || 'OK — YAML valido para run manual']
  } catch (err) {
    return [`No se pudo validar YAML contra backend: ${err.message}`]
  }
}

// ── Opciones ──────────────────────────────────────────────────────────────────

const TF_OPTIONS = [
  { value: '1m', label: '1m' },
  { value: '3m', label: '3m' },
  { value: '5m', label: '5m' },
  { value: '15m', label: '15m' },
  { value: '1h', label: '1h' },
  { value: '4h', label: '4h' },
]

const MM_OPTIONS = [
  { value: 'TRENDING_BULLISH', label: 'BULL' },
  { value: 'TRENDING_BEARISH', label: 'BEAR' },
  { value: 'RANGE', label: 'RANGE' },
  { value: 'TRANSITION', label: 'TRANS' },
]

// ── LLM Config Section ────────────────────────────────────────────────────────

const TF_TRIGGER_OPTIONS = [
  { value: '1m', label: '1m' },
  { value: '3m', label: '3m' },
  { value: '5m', label: '5m' },
  { value: '15m', label: '15m' },
  { value: '1h', label: '1h' },
]
const TF_CONTEXT_OPTIONS = [
  { value: '1h', label: '1h' },
  { value: '4h', label: '4h' },
  { value: '1D', label: '1D' },
]
const LLM_MODULE_OPTIONS = [
  { value: 'orderflow', label: 'Order Flow' },
  { value: 'general', label: 'General' },
  { value: 'depth', label: 'Depth' },
]

// Reusable Nautilus engine toggle — shown in AUTO/MANUAL and LLM modes so the
// selected backtest engine is always visible and switchable, not just in AUTO/MANUAL.
function NautilusEngineToggle({ value, onChange }) {
  return (
    <div
      data-testid="nautilus-toggle-row"
      style={{
        background: '#0f172a',
        border: `1px solid ${value ? '#f59e0b' : '#374151'}`,
        borderRadius: 6,
        padding: '8px 10px',
        marginBottom: 8,
        transition: 'border-color 0.2s',
      }}
      title="Evaluate strategies using the Nautilus engine (screening mode). Requires a pre-built Nautilus indicator cache."
    >
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10 }}>
        <div>
          <div style={{ color: value ? '#fbbf24' : '#9ca3af', fontSize: 11, fontWeight: 'bold', letterSpacing: '0.04em' }}>
            NAUTILUS ENGINE: {value ? 'ON' : 'OFF'}
          </div>
          <div style={{ color: '#6b7280', fontSize: 10, marginTop: 2 }}>
            {value
              ? 'Results tagged SCREENING — requires fresh replay to confirm edge'
              : 'Legacy engine active — depth/liq_* indicators supported, no Nautilus cache needed'}
          </div>
        </div>
        <Toggle value={value} onChange={onChange} />
      </div>
    </div>
  )
}

function LLMConfigSection({ useNautilus, setUseNautilus }) {
  const llm = useGeneratorStore((s) => s.config.llm)
  const setLLMConfig = useGeneratorStore((s) => s.setLLMConfig)
  const llmProviders = useGeneratorStore((s) => s.llmProviders)
  const llmModels = useGeneratorStore((s) => s.llmModels)
  const llmLoadingProviders = useGeneratorStore((s) => s.llmLoadingProviders)
  const llmLoadingModels = useGeneratorStore((s) => s.llmLoadingModels)
  const loadLLMProviders = useGeneratorStore((s) => s.loadLLMProviders)
  const loadLLMModels = useGeneratorStore((s) => s.loadLLMModels)
  const config = useGeneratorStore((s) => s.config)
  const setConfig = useGeneratorStore((s) => s.setConfig)

  const exitConstraints = llm.exit_constraints || {}
  const exitRange = (key, fallback, legacyKey = null) => {
    const value = exitConstraints[key] ?? (legacyKey ? exitConstraints[legacyKey] : undefined)
    return Array.isArray(value) ? value : fallback
  }
  const setExitConstraints = (partial) => {
    setLLMConfig({ exit_constraints: { ...exitConstraints, ...partial } })
  }
  const setExitRangeValue = (key, index, rawValue, fallback, legacyKey = null) => {
    const next = [...exitRange(key, fallback, legacyKey)]
    next[index] = Number(rawValue)
    setExitConstraints({ [key]: next })
  }
  const applyRecommendedLLMDefaults = () => {
    setLLMConfig({
      max_iterations: 5,
      initial_capital: 1000,
      leverage: 1,
      exit_constraints: {
        sl_range: [0.3, 1.5],
        tp1_range: [2.0, 3.5],
        tp2_range: [3.0, 5.0],
        trailing_types: ['breakeven'],
        max_hold_range: [7200, 28800],
        tp1_close_range: [100.0, 100.0],
        exit_on_exhaustion: 'deny',
        context_invalidation: 'deny',
      },
    })
  }

  // Rango de datos disponibles
  const [dataRange, setDataRange] = useState(null)

  // Cargar providers al montar si no tenemos
  useEffect(() => {
    if (llmProviders.length === 0) loadLLMProviders()
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // Cargar rango de datos disponibles al montar
  useEffect(() => {
    fetch('/api/generator/data-range')
      .then((r) => r.json())
      .then((d) => {
        if (!d.min_date || !d.max_date) return
        setDataRange(d)
        // Resetear fechas si están fuera del rango disponible
        const from = config.date_from
        const to = config.date_to
        const updates = {}
        if (from < d.min_date || from > d.max_date) updates.date_from = d.min_date
        if (to > d.max_date || to < d.min_date) updates.date_to = d.max_date
        if (Object.keys(updates).length > 0) setConfig(updates)
      })
      .catch(() => {/* silencioso si no hay backend */})
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // Cuando cambia provider, cargar sus modelos
  useEffect(() => {
    if (llm.provider) loadLLMModels(llm.provider)
  }, [llm.provider]) // eslint-disable-line react-hooks/exhaustive-deps

  const modelsForProvider = llmModels[llm.provider] || []

  const handleTriggerTF = (tf) => {
    const cur = llm.trigger_timeframes
    if (cur.includes(tf)) {
      if (cur.length === 1) return
      setLLMConfig({ trigger_timeframes: cur.filter((v) => v !== tf) })
    } else {
      setLLMConfig({ trigger_timeframes: [...cur, tf] })
    }
  }

  const handleContextTF = (tf) => {
    const cur = llm.context_timeframes
    if (cur.includes(tf)) {
      if (cur.length === 1) return
      setLLMConfig({ context_timeframes: cur.filter((v) => v !== tf) })
    } else {
      setLLMConfig({ context_timeframes: [...cur, tf] })
    }
  }

  const handleModule = (mod) => {
    const cur = llm.indicator_filters.modules
    if (cur.includes(mod)) {
      if (cur.length === 1) return
      setLLMConfig({ indicator_filters: { ...llm.indicator_filters, modules: cur.filter((v) => v !== mod) } })
    } else {
      setLLMConfig({ indicator_filters: { ...llm.indicator_filters, modules: [...cur, mod] } })
    }
  }

  // Arquetipos canónicos del backend (mantener sincronizado con
  // backend/generator/llm_designer/archetypes.py).
  const ARCHETYPE_OPTIONS = [
    { value: 'momentum_continuation', label: 'Momentum Continuation' },
    { value: 'mean_reversion_rejection', label: 'Mean Reversion / Rejection' },
    { value: 'breakout_confirmation', label: 'Breakout Confirmation' },
    { value: 'positioning_squeeze_continuation', label: 'Positioning Squeeze' },
  ]

  const handleArchetype = (name) => {
    const cur = Array.isArray(llm.enabled_archetypes) ? llm.enabled_archetypes : []
    // null = todos habilitados (default).
    if (cur.length === 0) {
      // Si arrancamos desde "todos", al cliquear uno pasamos a "solo ese" (modo selectivo).
      setLLMConfig({ enabled_archetypes: [name] })
      return
    }
    if (cur.includes(name)) {
      const next = cur.filter((v) => v !== name)
      // Si se vacía la lista, volvemos a null = todos.
      setLLMConfig({ enabled_archetypes: next.length > 0 ? next : null })
    } else {
      setLLMConfig({ enabled_archetypes: [...cur, name] })
    }
  }

  const archetypeIsActive = (name) => {
    const cur = Array.isArray(llm.enabled_archetypes) ? llm.enabled_archetypes : []
    // null/[] = todos habilitados → todos los chips activos.
    if (cur.length === 0) return true
    return cur.includes(name)
  }

  return (
    <div>
      {/* Engine selector — same toggle as AUTO/MANUAL so LLM runs can pick/see the engine */}
      <NautilusEngineToggle value={useNautilus} onChange={setUseNautilus} />
      {/* Provider + Model */}
      <div style={S.section}>MODELO LLM</div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>PROVIDER</div>
          <select
            style={S.select}
            value={llm.provider}
            onChange={(e) => setLLMConfig({ provider: e.target.value, model: null })}
            disabled={llmLoadingProviders}
          >
            {llmLoadingProviders && <option value="">Cargando...</option>}
            {llmProviders.length === 0 && !llmLoadingProviders && (
              <>
                <option value="anthropic">anthropic</option>
                <option value="openai">openai</option>
              </>
            )}
            {llmProviders.map((p) => (
              <option key={p} value={p}>{p}</option>
            ))}
          </select>
        </div>
        <div style={S.col}>
          <div style={S.label}>MODEL</div>
          <select
            style={S.select}
            value={llm.model || ''}
            onChange={(e) => setLLMConfig({ model: e.target.value || null })}
            disabled={llmLoadingModels}
          >
            <option value="">{llmLoadingModels ? 'Cargando...' : '— default —'}</option>
            {modelsForProvider.map((m) => (
              <option key={m} value={m}>{m}</option>
            ))}
          </select>
        </div>
      </div>

      {/* Avanzado: Temperature override (max_tokens es tuning interno, no expuesto) */}
      <div style={S.row}>
        <div style={{ ...S.col, flex: 1 }}>
          <label
            style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer', padding: '6px 0' }}
            title="Por defecto, el sistema ajusta la temperatura del LLM automáticamente según el progreso del run (exploración inicial → refinamiento → re-exploración si se estanca). Solo activá esto si sabés exactamente qué temperatura querés y por qué."
          >
            <input
              type="checkbox"
              checked={!!llm.temperature_override}
              onChange={(e) => setLLMConfig({ temperature_override: e.target.checked })}
              style={{ cursor: 'pointer' }}
            />
            <span style={{ ...S.label, marginBottom: 0 }}>OVERRIDE TEMPERATURA MANUAL</span>
          </label>
          <div style={{ color: '#6b7280', fontSize: 10, marginLeft: 22, marginTop: -2 }}>
            Default: temperatura adaptativa (proporcional al run).
            Exploración inicial 0.7 → refinamiento 0.3 → 0.8 si se estanca → 0.5 después del primer pass.
          </div>
        </div>
        {llm.temperature_override && (
          <div style={{ ...S.col, maxWidth: 130 }}>
            <div style={S.label}>TEMPERATURA</div>
            <input
              type="number" step={0.1} min={0} max={1}
              style={S.input}
              title="Rango seguro [0.0, 1.0] compatible con todos los modelos. 0.0 = determinista; 0.7 = creativo; 1.0 = máxima diversidad."
              value={llm.temperature}
              onChange={(e) => setLLMConfig({ temperature: +e.target.value })}
            />
          </div>
        )}
      </div>

      {/* Dirección + Backtest Mode */}
      <div style={S.section}>ESTRATEGIA</div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>DIRECCION</div>
          <div style={{ display: 'flex', gap: 6 }}>
            {['LONG', 'SHORT', 'BOTH'].map((d) => (
              <label key={d} style={{ display: 'flex', alignItems: 'center', gap: 3, cursor: 'pointer' }}>
                <input
                  type="radio"
                  name="llm_direction"
                  style={{ accentColor: d === 'LONG' ? '#22c55e' : d === 'SHORT' ? '#ef4444' : '#3b82f6', cursor: 'pointer' }}
                  checked={llm.direction === d}
                  onChange={() => setLLMConfig({ direction: d })}
                />
                <span style={{
                  color: llm.direction === d
                    ? (d === 'LONG' ? '#4ade80' : d === 'SHORT' ? '#f87171' : '#93c5fd')
                    : '#6b7280',
                  fontSize: 11,
                }}>
                  {d}
                </span>
              </label>
            ))}
          </div>
        </div>
        <div style={{ ...S.col, maxWidth: 100 }}>
          <div style={S.label}>MODO BACKTEST</div>
          <select
            style={S.select}
            value={llm.backtest_mode}
            onChange={(e) => setLLMConfig({ backtest_mode: e.target.value })}
          >
            <option value="fast">Fast</option>
            <option value="precise">Precise</option>
            <option value="full">Full</option>
          </select>
        </div>
      </div>

      {/* Trigger TFs */}
      <div style={{ marginBottom: 8 }}>
        <div style={S.label}>TIMEFRAMES TRIGGER</div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
          {TF_TRIGGER_OPTIONS.map(({ value, label }) => (
            <button
              key={value}
              style={S.chip(llm.trigger_timeframes.includes(value), '#34d399')}
              onClick={() => handleTriggerTF(value)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {/* Context TFs */}
      <div style={{ marginBottom: 8 }}>
        <div style={S.label}>TIMEFRAMES CONTEXTO</div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
          {TF_CONTEXT_OPTIONS.map(({ value, label }) => (
            <button
              key={value}
              style={S.chip(llm.context_timeframes.includes(value), '#a78bfa')}
              onClick={() => handleContextTF(value)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {/* Módulos */}
      <div style={{ marginBottom: 8 }}>
        <div style={S.label}>MODULOS DE INDICADORES</div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10 }}>
          {LLM_MODULE_OPTIONS.map(({ value, label }) => (
            <label key={value} style={S.checkRow}>
              <input
                type="checkbox"
                style={S.checkBox}
                checked={llm.indicator_filters.modules.includes(value)}
                onChange={() => handleModule(value)}
              />
              <span style={{ color: llm.indicator_filters.modules.includes(value) ? '#e5e7eb' : '#6b7280' }}>
                {label}
              </span>
            </label>
          ))}
        </div>
      </div>

      {/* Iteraciones + Targets */}
      <div style={S.section}>RANGO DE BACKTEST</div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>FECHA DESDE</div>
          <input
            type="date"
            style={S.input}
            value={config.date_from}
            min={dataRange?.min_date || undefined}
            max={dataRange?.max_date || undefined}
            onChange={(e) => setConfig({ date_from: e.target.value })}
          />
        </div>
        <div style={S.col}>
          <div style={S.label}>FECHA HASTA</div>
          <input
            type="date"
            style={S.input}
            value={config.date_to}
            min={dataRange?.min_date || undefined}
            max={dataRange?.max_date || undefined}
            onChange={(e) => setConfig({ date_to: e.target.value })}
          />
        </div>
      </div>
      {dataRange?.min_date && (
        <div style={{ color: '#6b7280', fontSize: 10, marginBottom: 8, marginTop: -4 }}>
          Data disponible: {dataRange.min_date} a {dataRange.max_date} ({dataRange.available_days} días)
        </div>
      )}

      <div style={S.section}>CONTROL DE RUN</div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>MAX ITERACIONES</div>
          <input
            type="number" step={5} min={1}
            style={S.input}
            title="Número máximo de estrategias que el LLM va a generar y backtestar en este run. Más alto = más tiempo y costo. Rango típico: 20–100. El run para antes si se alcanza TARGET PASADAS o se agota el budget."
            value={llm.max_iterations}
            onChange={(e) => setLLMConfig({ max_iterations: +e.target.value })}
          />
        </div>
        <div style={S.col}>
          <div style={S.label}>TARGET PASADAS</div>
          <input
            type="number" step={1} min={1}
            style={S.input}
            title="Cuántas estrategias deben pasar todos los fitness targets para dar el run por exitoso y detenerlo automáticamente. Más bajo = termina antes. Ejemplo: 3 significa &quot;encontrá 3 estrategias buenas y pará&quot;."
            value={llm.target_passed}
            onChange={(e) => setLLMConfig({ target_passed: +e.target.value })}
          />
        </div>
        <div style={S.col}>
          <div style={S.label}>MAX BUDGET USD</div>
          <input
            type="number" step={0.5} min={0.1}
            style={S.input}
            title="Límite de gasto en API del LLM para este run (en USD). El run se detiene si se supera este costo estimado. Más alto = más iteraciones posibles. Ejemplo: 2.0 USD alcanza para ~40–80 iteraciones con Claude Haiku."
            value={llm.max_budget_usd}
            onChange={(e) => setLLMConfig({ max_budget_usd: +e.target.value })}
          />
        </div>
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>MAX FALLOS CONSEC</div>
          <input
            type="number" step={1} min={1}
            style={S.input}
            title="Número máximo de fallos consecutivos (YAML inválido, backtest sin trades, error de parsing) antes de abortar el run. Evita gastar budget si el LLM está generando basura. Recomendado: 3–5."
            value={llm.max_consecutive_failures}
            onChange={(e) => setLLMConfig({ max_consecutive_failures: +e.target.value })}
          />
        </div>
        <div style={S.col}>
          <div style={S.label}>PATIENCE (iter)</div>
          <input
            type="number" step={1} min={1}
            style={S.input}
            title="Iteraciones sin mejora del mejor fitness score antes de abortar el run por estancamiento. Más alto = más tolerante al estancamiento. Recomendado: 10–20. Poner 0 o un número alto para desactivar."
            value={llm.no_improvement_patience}
            onChange={(e) => setLLMConfig({ no_improvement_patience: +e.target.value })}
          />
        </div>
      </div>

      {/* Arquetipos habilitados */}
      <div style={{ marginBottom: 8 }}>
        <div style={S.label}>ARQUETIPOS HABILITADOS</div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}
          title="Restringe el round-robin a un subset de arquetipos. Si seleccionás 1, el loop genera solo ese arquetipo. Si dejás todos activos (default), rota entre los 4. Los arquetipos sin candidatos en el catálogo filtrado se excluyen automáticamente.">
          {ARCHETYPE_OPTIONS.map(({ value, label }) => (
            <button
              key={value}
              type="button"
              style={S.chip(archetypeIsActive(value), '#fb923c')}
              onClick={() => handleArchetype(value)}
            >
              {label}
            </button>
          ))}
        </div>
        <div style={{ color: '#6b7280', fontSize: 10, marginTop: 2 }}>
          {Array.isArray(llm.enabled_archetypes) && llm.enabled_archetypes.length > 0
            ? `Round-robin restringido a ${llm.enabled_archetypes.length} arquetipo(s).`
            : 'Round-robin sobre todos los arquetipos canónicos (default).'}
        </div>
      </div>

      {/* Memoria de runs anteriores */}
      <div style={S.row}>
        <div style={{ ...S.col, flex: 1 }}>
          <div style={S.label}>MODO DE MEMORIA</div>
          <select
            style={S.select}
            value={llm.memory_mode ?? 'off'}
            onChange={(e) => {
              const mode = e.target.value
              // Sincronizar use_memory para compatibilidad backward
              setLLMConfig({ memory_mode: mode, use_memory: mode !== 'off' })
            }}
            title="Controla qué contexto histórico recibe el LLM. 'Sin memoria': no inyecta nada. 'Ganadoras': ejemplos de estrategias que pasaron fitness. 'Aprendizajes': lecciones agregadas (arquetipos, triggers, exits frecuentes). 'Ganadoras + aprendizajes': máximo contexto. El resultado de este run siempre se guarda en memoria si pasa fitness."
          >
            <option value="off">Sin memoria</option>
            <option value="winners">Ganadoras</option>
            <option value="lessons">Aprendizajes</option>
            <option value="both">Ganadoras + aprendizajes</option>
          </select>
          <div style={{ color: '#6b7280', fontSize: 10, marginTop: 3 }}>
            {(llm.memory_mode ?? 'off') === 'off' && 'El LLM no recibe contexto de runs anteriores.'}
            {(llm.memory_mode ?? 'off') === 'winners' && `Inyecta hasta ${llm.memory_top_n ?? 5} ganadoras (mejores por PF) como referencia.`}
            {(llm.memory_mode ?? 'off') === 'lessons' && 'Inyecta aprendizajes agregados: arquetipos, triggers y exits con edge histórico.'}
            {(llm.memory_mode ?? 'off') === 'both' && `Lecciones agregadas + hasta ${llm.memory_top_n ?? 5} ganadoras. Máximo contexto.`}
            {' '}El resultado de este run siempre se guarda en memoria si pasa fitness.
          </div>
        </div>
        {(llm.memory_mode ?? 'off') !== 'off' && (llm.memory_mode ?? 'off') !== 'lessons' && (
          <div style={{ ...S.col, maxWidth: 150 }}>
            <div style={S.label}>REFERENCIAS MÁX</div>
            <input
              type="number" step={1} min={1} max={20}
              style={S.input}
              title="Cap superior de cuántas estrategias ganadoras inyectar al prompt (las mejores por PF). Si la memoria tiene menos entradas, se inyectan todas. Más alto NO mejora resultados — los LLMs ignoran ejemplos después del 5°-7° por 'lost in the middle'. Rango útil: 3–7."
              value={llm.memory_top_n ?? 5}
              onChange={(e) => setLLMConfig({ memory_top_n: +e.target.value })}
            />
          </div>
        )}
      </div>

      {/* Fitness targets */}
      <div style={S.section}>FITNESS TARGETS</div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>MIN PF</div>
          <input type="number" step={0.1} style={S.input}
            title="Profit Factor mínimo aceptable: suma de ganancias / suma de pérdidas. PF &gt; 1 = rentable. PF &gt; 1.5 = bueno. PF &gt; 2 = excelente. Más alto = más estricto. Recomendado para scalping: 1.3–1.6."
            value={llm.fitness_targets.min_pf}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_pf: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <div style={S.label}>MAX DD %</div>
          <input type="number" step={1} style={S.input}
            title="Drawdown máximo permitido como porcentaje del capital. Mide la caída máxima desde un pico. Más bajo = más estricto. Recomendado: 10–20%. Un valor muy bajo puede descartar estrategias buenas por un mal período puntual."
            value={llm.fitness_targets.max_dd}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, max_dd: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <div style={S.label}>MIN TRADES</div>
          <input type="number" step={5} style={S.input}
            title="Número mínimo de operaciones que la estrategia debe ejecutar en el período de backtest. Evita aprobar estrategias con muy pocas muestras (no estadísticamente significativas). Recomendado: 30–100 según el rango de fechas."
            value={llm.fitness_targets.min_trades}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_trades: +e.target.value } })} />
        </div>
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>MIN WR %</div>
          <input type="number" step={1} style={S.input}
            title="Win rate mínimo: porcentaje de trades que cierran en ganancia. Más alto = más estricto. Ojo: un WR alto no implica rentabilidad si el avg loss es mucho mayor que el avg win. Recomendado: 40–55% para scalping con R:R ≥ 1.5."
            value={llm.fitness_targets.min_win_rate}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_win_rate: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <div style={S.label}>MAX CONSEC</div>
          <input type="number" style={S.input}
            title="Máximo de pérdidas consecutivas permitidas. Controla el riesgo psicológico y de drawdown en rachas malas. Más bajo = más estricto. Recomendado: 5–8. Valores muy bajos pueden descartar estrategias rentables por rachas normales."
            value={llm.fitness_targets.max_consec_loss}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, max_consec_loss: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <div style={S.label}>MAX STAG %</div>
          <input type="number" step={5} min={0} max={100} style={S.input}
            title="Porcentaje máximo del período de backtest donde la curva de equity está estancada (sin nuevos máximos). Evita estrategias que ganan en ráfagas pero pasan meses sin avanzar. Más bajo = más estricto. Recomendado: 20–40%."
            value={llm.fitness_targets.max_stagnation ?? 30}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, max_stagnation: +e.target.value } })} />
        </div>
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>MIN AVG PNL $</div>
          <input type="number" step={0.1} style={S.input}
            title="PnL promedio mínimo por trade en USD (ganancia neta promedio por operación). Filtra estrategias que son &quot;rentables&quot; pero con ganancias tan pequeñas que no cubren slippage real ni el esfuerzo. Ej: 0.5 = cada trade debe ganar en promedio al menos $0,50. Poner 0 para desactivar."
            value={llm.fitness_targets.min_avg_pnl ?? 0.2}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_avg_pnl: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <div style={S.label}>MIN PAYOUT</div>
          <input type="number" step={0.1} min={0} style={S.input}
            title="Ratio avg_win / avg_loss mínimo. Mide cuánto gana un trade ganador en relación a cuánto pierde un trade perdedor. Payout &gt; 1 = gano más de lo que pierdo en promedio. Poner 0 para desactivar. Recomendado: 1.2–1.8 para scalping."
            value={llm.fitness_targets.min_payout ?? 1.2}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_payout: +e.target.value } })} />
        </div>
        <div style={S.col} />
      </div>

      {/* Exit constraints avanzados */}
      <div style={S.section}>SALIDAS AVANZADAS — LLM</div>
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, alignItems: 'flex-start', marginBottom: 8 }}>
        <div style={{ color: '#6b7280', fontSize: 11, lineHeight: 1.5 }}>
          Defaults permisivos para exploración: dan espacio al trade sin volver a TP basura ni cierres prematuros.
          <br />
          <span style={{ color: '#9ca3af' }}>max_hold</span> es el tiempo máximo en posición: si no toca SL/TP antes, se cierra por tiempo.
        </div>
        <button
          type="button"
          onClick={applyRecommendedLLMDefaults}
          title="Restaura defaults recomendados para runs LLM: 5 iteraciones, capital 1000, leverage 1, TP1>=2, max_hold 2h-8h."
          style={{
            background: '#0f172a',
            border: '1px solid #3b82f6',
            borderRadius: 4,
            color: '#93c5fd',
            padding: '4px 10px',
            fontFamily: 'monospace',
            fontSize: 11,
            cursor: 'pointer',
            whiteSpace: 'nowrap',
          }}
        >
          APLICAR DEFAULTS
        </button>
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>SL MIN %</div>
          <input type="number" step={0.1} min={0.1} style={S.input}
            title="Stop loss mínimo permitido para el LLM. Más bajo = trades más ajustados; demasiado bajo aumenta stop-outs por ruido."
            value={exitRange('sl_range', [0.3, 1.5], 'sl_range_pct')[0]}
            onChange={(e) => setExitRangeValue('sl_range', 0, e.target.value, [0.3, 1.5], 'sl_range_pct')} />
        </div>
        <div style={S.col}>
          <div style={S.label}>SL MAX %</div>
          <input type="number" step={0.1} min={0.1} style={S.input}
            title="Stop loss máximo permitido para el LLM. Default 1.5% para no matar setups por ruido en fast mode."
            value={exitRange('sl_range', [0.3, 1.5], 'sl_range_pct')[1]}
            onChange={(e) => setExitRangeValue('sl_range', 1, e.target.value, [0.3, 1.5], 'sl_range_pct')} />
        </div>
        <div style={S.col}>
          <div style={S.label}>TP1 RR MIN</div>
          <input type="number" step={0.1} min={1} style={S.input}
            title="RR mínimo para TP1. Default 2.0: evita estrategias con edge aparente que no sobreviven fees/slippage."
            value={exitRange('tp1_range', [2.0, 3.5], 'tp_rr_range')[0]}
            onChange={(e) => setExitRangeValue('tp1_range', 0, e.target.value, [2.0, 3.5], 'tp_rr_range')} />
        </div>
        <div style={S.col}>
          <div style={S.label}>TP1 RR MAX</div>
          <input type="number" step={0.1} min={1} style={S.input}
            title="RR máximo para TP1. Default 3.5: permite buscar trades con recorrido sin exigir objetivos imposibles."
            value={exitRange('tp1_range', [2.0, 3.5], 'tp_rr_range')[1]}
            onChange={(e) => setExitRangeValue('tp1_range', 1, e.target.value, [2.0, 3.5], 'tp_rr_range')} />
        </div>
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>TP2 RR MIN</div>
          <input type="number" step={0.1} min={1} style={S.input}
            title="RR mínimo para TP2 si el LLM propone segundo objetivo."
            value={exitRange('tp2_range', [3.0, 5.0])[0]}
            onChange={(e) => setExitRangeValue('tp2_range', 0, e.target.value, [3.0, 5.0])} />
        </div>
        <div style={S.col}>
          <div style={S.label}>TP2 RR MAX</div>
          <input type="number" step={0.1} min={1} style={S.input}
            title="RR máximo para TP2."
            value={exitRange('tp2_range', [3.0, 5.0])[1]}
            onChange={(e) => setExitRangeValue('tp2_range', 1, e.target.value, [3.0, 5.0])} />
        </div>
        <div style={S.col}>
          <div style={S.label}>MAX HOLD MIN S</div>
          <input type="number" step={300} min={300} style={S.input}
            title="Tiempo mínimo permitido para max_hold_seconds. 7200s = 2h."
            value={exitRange('max_hold_range', [7200, 28800], 'max_hold_seconds')[0]}
            onChange={(e) => setExitRangeValue('max_hold_range', 0, e.target.value, [7200, 28800], 'max_hold_seconds')} />
        </div>
        <div style={S.col}>
          <div style={S.label}>MAX HOLD MAX S</div>
          <input type="number" step={300} min={300} style={S.input}
            title="Tiempo máximo permitido para max_hold_seconds. 28800s = 8h. Default midpoint ≈ 14400s (4h)."
            value={exitRange('max_hold_range', [7200, 28800], 'max_hold_seconds')[1]}
            onChange={(e) => setExitRangeValue('max_hold_range', 1, e.target.value, [7200, 28800], 'max_hold_seconds')} />
        </div>
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>TP1 CLOSE %</div>
          <input type="number" step={5} min={1} max={100} style={S.input}
            title="Porcentaje cerrado en TP1. Default 100% para evitar trailing/fees extra durante exploración."
            value={exitRange('tp1_close_range', [100, 100])[0]}
            onChange={(e) => setExitConstraints({ tp1_close_range: [Number(e.target.value), Number(e.target.value)] })} />
        </div>
        <div style={S.col}>
          <div style={S.label}>TRAILING</div>
          <select style={S.select}
            title="Tipos de trailing permitidos. Breakeven es el default más conservador; none desactiva trailing."
            value={(exitConstraints.trailing_types || ['breakeven'])[0] || 'none'}
            onChange={(e) => setExitConstraints({ trailing_types: e.target.value === 'none' ? [] : [e.target.value] })}>
            <option value="none">none</option>
            <option value="breakeven">breakeven</option>
          </select>
        </div>
        <div style={S.col}>
          <div style={S.label}>CTX INVALIDATION</div>
          <select style={S.select}
            title="Para scalping/intraday default deny: el contexto no debe cerrar prematuramente trades del trigger."
            value={exitConstraints.context_invalidation || 'deny'}
            onChange={(e) => setExitConstraints({ context_invalidation: e.target.value })}>
            <option value="deny">deny</option>
            <option value="optional">optional</option>
            <option value="allow">allow</option>
          </select>
        </div>
        <div style={S.col}>
          <div style={S.label}>EXHAUSTION EXIT</div>
          <select style={S.select}
            title="Default deny durante exploración: evita que salidas por agotamiento cierren setups antes de medir edge base."
            value={exitConstraints.exit_on_exhaustion || 'deny'}
            onChange={(e) => setExitConstraints({ exit_on_exhaustion: e.target.value })}>
            <option value="deny">deny</option>
            <option value="optional">optional</option>
            <option value="allow">allow</option>
          </select>
        </div>
      </div>

      {/* Capital + Leverage */}
      <div style={S.section}>BACKTEST CAPITAL</div>
      <SoundNotificationControl
        enabled={!!config.notification_sound_enabled}
        onChange={(v) => setConfig({ notification_sound_enabled: v })}
      />
      <div style={S.row}>
        <div style={{ ...S.col, maxWidth: 120 }}>
          <div style={S.label}>CAPITAL USDT</div>
          <input type="number" step={100} style={S.input}
            value={llm.initial_capital}
            onChange={(e) => setLLMConfig({ initial_capital: +e.target.value })} />
        </div>
        <div style={{ ...S.col, maxWidth: 80 }}>
          <div style={S.label}>LEVERAGE</div>
          <input type="number" min={1} max={50} style={S.input}
            value={llm.leverage}
            onChange={(e) => setLLMConfig({ leverage: +e.target.value })} />
        </div>
      </div>

      {/* Dry Run */}
      <div style={{ marginTop: 10 }}>
        <label style={{
          display: 'flex',
          alignItems: 'center',
          gap: 8,
          cursor: 'pointer',
          padding: '6px 10px',
          borderRadius: 6,
          border: `1px solid ${llm.dry_run ? '#34d399' : '#374151'}`,
          background: llm.dry_run ? '#0a2a20' : 'transparent',
          transition: 'all 0.2s',
        }}>
          <input
            type="checkbox"
            style={S.checkBoxEmerald}
            checked={llm.dry_run}
            onChange={(e) => setLLMConfig({ dry_run: e.target.checked })}
          />
          <span style={{ color: llm.dry_run ? '#34d399' : '#6b7280', fontSize: 11, fontWeight: llm.dry_run ? 'bold' : 'normal' }}>
            DRY RUN — generar YAML sin backtest (solo prueba de diseño LLM)
          </span>
        </label>
      </div>
    </div>
  )
}

// ── Componente principal ──────────────────────────────────────────────────────

export default function ConfigPanel() {
  const { config, status, loading, setConfig, setCombinator, startRun, runManual, stopRun, pauseRun, resumeRun } =
    useGeneratorStore()
  const startLLMRun = useGeneratorStore((s) => s.startLLMRun)
  const runType = useGeneratorStore((s) => s.runType)

  const [activeTab, setActiveTab] = useState('auto')
  const [showAdvanced, setShowAdvanced] = useState(false)
  const [yamlErrors, setYamlErrors] = useState([])
  const [useNautilus, setUseNautilus] = useState(true)  // Default ON: Cribado is the standard screening path

  // ── Manual overrides state ────────────────────────────────────────────────
  const [overridesEnabled, setOverridesEnabled] = useState(false)
  const [overrides, setOverrides] = useState({ ...DEFAULT_MANUAL_OVERRIDES })

  const c = config.combinator
  const isRunning = status === 'started' || status === 'generating' || status === 'backtesting' || status === 'paused'
  const hasRequiredModules = c.modules.includes('orderflow') || c.modules.includes('general') || (c.modules.includes('depth') && c.backtest_mode === 'full')

  // ── Handlers ────────────────────────────────────────────────────────────

  const handleModuleToggle = (mod) => {
    const mods = c.modules.includes(mod)
      ? c.modules.filter((m) => m !== mod)
      : [...c.modules, mod]
    if (mods.length === 0) return
    setCombinator({ modules: mods })
  }

  const handleValidateYaml = async () => {
    const effectiveYaml = overridesEnabled
      ? patchYamlWithOverrides(config.manual_yaml, overrides)
      : config.manual_yaml
    const result = await validateYamlForManualRun(effectiveYaml)
    setYamlErrors(result)
  }

  const handleCopyManualYaml = async () => {
    const content = config.manual_yaml || ''
    if (!content.trim()) return

    try {
      await navigator.clipboard.writeText(content)
    } catch {
      const textarea = document.createElement('textarea')
      textarea.value = content
      textarea.style.position = 'fixed'
      textarea.style.opacity = '0'
      document.body.appendChild(textarea)
      textarea.select()
      document.execCommand('copy')
      document.body.removeChild(textarea)
    }
  }

  const handleDownloadManualYaml = () => {
    const content = config.manual_yaml || ''
    if (!content.trim()) return

    const match = content.match(/^\s*name:\s*["']?([^"'\n#]+)["']?/m)
    const rawName = match?.[1]?.trim() || 'estrategia_manual'
    const filename = `${rawName.replace(/[^a-zA-Z0-9_-]+/g, '_') || 'estrategia_manual'}.yaml`
    const blob = new Blob([content], { type: 'text/yaml;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = filename
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
  }

  const handleClearManualYaml = () => {
    setConfig({ manual_yaml: '' })
    setYamlErrors([])
  }

  const handleRun = async () => {
    if (config.notification_sound_enabled) primeGeneratorDoneSound()

    if (activeTab === 'llm') {
      await startLLMRun(useNautilus)
    } else if (activeTab === 'manual') {
      // Si los overrides están habilitados, parchamos el YAML antes de enviarlo.
      // No mutamos el textarea — el YAML enviado al backend es el parchado, no el visual.
      const effectiveYaml = overridesEnabled
        ? patchYamlWithOverrides(config.manual_yaml, overrides)
        : config.manual_yaml
      const validation = await validateYamlForManualRun(effectiveYaml)
      const hasValidationError = validation.some((msg) => !msg.startsWith('OK'))
      setYamlErrors(validation)
      if (hasValidationError) return
      // Config manual: manda yaml_content + fechas + fees
      const manualConfig = {
        yaml_content: effectiveYaml,
        combinator: { backtest_mode: c.backtest_mode },
        date_from: config.date_from,
        date_to: config.date_to,
        initial_capital: config.initial_capital,
        leverage: config.leverage,
        slippage_pct: config.slippage_pct,
        taker_fee: config.taker_fee,
        maker_fee: config.maker_fee,
        use_nautilus: useNautilus,
      }
      await runManual(manualConfig)
    } else {
      // Config auto: manda todo (combinator ya incluye sizing_mode y campos de sizing)
      const autoConfig = {
        mode: 'auto',
        combinator: c,
        date_from: config.date_from,
        date_to: config.date_to,
        initial_capital: config.initial_capital,
        leverage: config.leverage,
        slippage_pct: config.slippage_pct,
        taker_fee: config.taker_fee,
        maker_fee: config.maker_fee,
        min_profit_factor: config.min_profit_factor,
        max_drawdown_pct: config.max_drawdown_pct,
        min_trades: config.min_trades,
        min_win_rate: config.min_win_rate,
        max_consecutive_losses: config.max_consecutive_losses,
        min_avg_trade_pnl: config.min_avg_trade_pnl,
        max_stagnation_pct: config.max_stagnation_pct,
        shuffle: config.shuffle,
        seed: config.seed || null,
        use_nautilus: useNautilus,
      }
      await startRun(autoConfig)

    }
  }

  // ── Render ───────────────────────────────────────────────────────────────

  return (
    <div style={S.wrap}>
      <div style={S.title}>Generador de Estrategias</div>

      {/* Tabs */}
      <div style={{ display: 'flex', borderBottom: '1px solid #1f2937', marginBottom: 10, gap: 2 }}>
        {['auto', 'manual', 'llm'].map((t) => (
          <button key={t} style={S.tab(activeTab === t)} onClick={() => setActiveTab(t)}>
            {t === 'auto' ? 'AUTO' : t === 'manual' ? 'MANUAL' : 'LLM'}
          </button>
        ))}
      </div>

      {/* ── Tab: AUTO ─────────────────────────────────────────────────── */}
      {activeTab === 'auto' && (
        <div>
          {/* Módulos */}
          <div style={S.section}>MODULOS</div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12, marginBottom: 8 }}>
            {[
              { id: 'orderflow', label: 'Order Flow', hasRequired: true },
              { id: 'depth', label: 'Depth', hasRequired: c.backtest_mode === 'full' },
              { id: 'general', label: 'General', hasRequired: true },
            ].map(({ id, label, hasRequired }) => (
              <label key={id} style={S.checkRow}>
                <input
                  type="checkbox"
                  style={S.checkBox}
                  checked={c.modules.includes(id)}
                  onChange={() => handleModuleToggle(id)}
                />
                <span style={{ color: c.modules.includes(id) ? '#e5e7eb' : '#6b7280' }}>{label}</span>
                {hasRequired && <span style={{ fontSize: 9, color: '#22c55e', marginLeft: 2 }}>REQUERIDO</span>}
              </label>
            ))}
          </div>
          {/* Warning si no hay módulos con indicadores required */}
          {!c.modules.includes('orderflow') && !c.modules.includes('general') && !(c.modules.includes('depth') && c.backtest_mode === 'full') && (
            <div style={{
              background: '#451a03',
              border: '1px solid #f59e0b',
              borderRadius: 4,
              padding: '5px 8px',
              fontSize: 10,
              color: '#fbbf24',
              marginBottom: 8,
            }}>
              ⚠ Selecciona al menos General o Order Flow — sin módulos con indicadores required no se pueden generar estrategias.
            </div>
          )}
          {/* Info: General solo — menos señales pero funciona */}
          {c.modules.includes('general') && !c.modules.includes('orderflow') && !(c.modules.includes('depth') && c.backtest_mode === 'full') && (
            <div style={{
              background: '#0f172a',
              border: '1px solid #1e3a5f',
              borderRadius: 4,
              padding: '5px 8px',
              fontSize: 10,
              color: '#60a5fa',
              marginBottom: 8,
            }}>
              ℹ Solo General activo — triggers disponibles: VWAP tap, Volume Profile, breakouts de niveles, OI flush, volumen inusual. Las señales son menos frecuentes que con Order Flow. Aumenta el rango de fechas si obtenés pocos trades.
            </div>
          )}

          {/* Num indicadores + Dirección */}
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>INDICADORES (min / max)</div>
              <div style={{ display: 'flex', gap: 4 }}>
                <input
                  type="number"
                  min={1} max={5}
                  style={{ ...S.input, width: 54 }}
                  value={c.num_indicators[0]}
                  onChange={(e) => {
                    const v = +e.target.value
                    setCombinator({ num_indicators: [v, Math.max(v, c.num_indicators[1])] })
                  }}
                />
                <input
                  type="number"
                  min={1} max={6}
                  style={{ ...S.input, width: 54 }}
                  value={c.num_indicators[1]}
                  onChange={(e) => {
                    const v = +e.target.value
                    setCombinator({ num_indicators: [Math.min(c.num_indicators[0], v), v] })
                  }}
                />
              </div>
            </div>
            <div style={S.col}>
              <div style={S.label}>DIRECCION</div>
              <div style={{ display: 'flex', gap: 6 }}>
                {['LONG', 'SHORT', 'BOTH'].map((d) => (
                  <label key={d} style={{ display: 'flex', alignItems: 'center', gap: 3, cursor: 'pointer' }}>
                    <input
                      type="radio"
                      name="direction"
                      style={{ accentColor: d === 'LONG' ? '#22c55e' : d === 'SHORT' ? '#ef4444' : '#3b82f6', cursor: 'pointer' }}
                      checked={c.direction === d}
                      onChange={() => setCombinator({ direction: d })}
                    />
                    <span style={{
                      color: c.direction === d
                        ? (d === 'LONG' ? '#4ade80' : d === 'SHORT' ? '#f87171' : '#93c5fd')
                        : '#6b7280',
                      fontSize: 11,
                    }}>
                      {d}
                    </span>
                  </label>
                ))}
              </div>
            </div>
          </div>

          {/* Timeframes */}
          <div style={{ marginBottom: 8 }}>
            <div style={S.label}>TIMEFRAMES</div>
            <ChipSelect
              options={TF_OPTIONS}
              value={c.timeframes}
              onChange={(v) => setCombinator({ timeframes: v })}
              color="#3b82f6"
            />
          </div>

          {/* Market Modes */}
          <div style={{ marginBottom: 8 }}>
            <div style={S.label}>MODOS DE MERCADO</div>
            <ChipSelect
              options={MM_OPTIONS}
              value={c.allowed_market_modes}
              onChange={(v) => setCombinator({ allowed_market_modes: v })}
              color="#a78bfa"
            />
          </div>

          {/* SL Range */}
          <div style={S.section}>STOP LOSS</div>
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>SL MIN %</div>
              <input
                type="number"
                step={0.1}
                style={S.input}
                value={c.sl_range[0]}
                onChange={(e) => setCombinator({ sl_range: [+e.target.value, c.sl_range[1]] })}
              />
            </div>
            <div style={S.col}>
              <div style={S.label}>SL MAX %</div>
              <input
                type="number"
                step={0.1}
                style={S.input}
                value={c.sl_range[1]}
                onChange={(e) => setCombinator({ sl_range: [c.sl_range[0], +e.target.value] })}
              />
            </div>
            <div style={{ ...S.col, maxWidth: 70 }}>
              <div style={S.label}>PASO</div>
              <input
                type="number"
                step={0.05}
                style={S.input}
                value={c.sl_step}
                onChange={(e) => setCombinator({ sl_step: +e.target.value })}
              />
            </div>
          </div>

          {/* TP */}
          <div style={S.section}>TAKE PROFIT</div>
          <div style={{ marginBottom: 8 }}>
            <div style={S.label}>TIPO</div>
            <select
              style={{ ...S.select, width: 'auto' }}
              value={c.tp_type}
              onChange={(e) => setCombinator({ tp_type: e.target.value })}
            >
              <option value="rr_ratio">R:R Ratio (recomendado)</option>
              <option value="fixed_pct">Fixed %</option>
            </select>
          </div>
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>TP1 MIN / MAX</div>
              <div style={{ display: 'flex', gap: 4 }}>
                <input type="number" step={0.1} style={{ ...S.input, width: 60 }}
                  value={c.tp1_range[0]}
                  onChange={(e) => setCombinator({ tp1_range: [+e.target.value, c.tp1_range[1]] })} />
                <input type="number" step={0.1} style={{ ...S.input, width: 60 }}
                  value={c.tp1_range[1]}
                  onChange={(e) => setCombinator({ tp1_range: [c.tp1_range[0], +e.target.value] })} />
              </div>
            </div>
            <div style={S.col}>
              <div style={S.label}>TP2 MIN / MAX</div>
              <div style={{ display: 'flex', gap: 4 }}>
                <input type="number" step={0.1} style={{ ...S.input, width: 60 }}
                  value={c.tp2_range[0]}
                  onChange={(e) => setCombinator({ tp2_range: [+e.target.value, c.tp2_range[1]] })} />
                <input type="number" step={0.1} style={{ ...S.input, width: 60 }}
                  value={c.tp2_range[1]}
                  onChange={(e) => setCombinator({ tp2_range: [c.tp2_range[0], +e.target.value] })} />
              </div>
            </div>
          </div>

          {/* Max hold + Trailing */}
          <div style={S.section}>GESTION DE POSICION</div>
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>MAX HOLD (seg min / max)</div>
              <div style={{ display: 'flex', gap: 4 }}>
                <input type="number" step={60} style={{ ...S.input, width: 70 }}
                  value={c.max_hold_range[0]}
                  onChange={(e) => setCombinator({ max_hold_range: [+e.target.value, c.max_hold_range[1]] })} />
                <input type="number" step={60} style={{ ...S.input, width: 70 }}
                  value={c.max_hold_range[1]}
                  onChange={(e) => setCombinator({ max_hold_range: [c.max_hold_range[0], +e.target.value] })} />
              </div>
            </div>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
            <Toggle value={c.trailing_enabled} onChange={(v) => setCombinator({ trailing_enabled: v })} />
            <span style={{ color: c.trailing_enabled ? '#e5e7eb' : '#6b7280', fontSize: 11 }}>
              Trailing Stop
            </span>
            {c.trailing_enabled && (
              <select style={{ ...S.select, width: 'auto', marginLeft: 4 }}
                value={c.trailing_type}
                onChange={(e) => setCombinator({ trailing_type: e.target.value })}>
                <option value="structure">Structure (VPOC/swing)</option>
                <option value="percentage">Percentage</option>
                <option value="breakeven">Breakeven</option>
              </select>
            )}
          </div>

          {/* Position Sizing */}
          <div style={S.section}>POSITION SIZING</div>
          <div style={{ marginBottom: 8 }}>
            <div style={S.label}>MODO</div>
            <div style={{ display: 'flex', gap: 6 }}>
              {[
                { value: 'convergence', label: 'Convergencia (% capital)' },
                { value: 'fixed_usd', label: 'Monto fijo (USD)' },
              ].map((opt) => (
                <label key={opt.value} style={{ display: 'flex', alignItems: 'center', gap: 4, cursor: 'pointer' }}>
                  <input
                    type="radio"
                    name="sizing_mode_auto"
                    style={{ accentColor: '#3b82f6', cursor: 'pointer' }}
                    checked={c.sizing_mode === opt.value}
                    onChange={() => setCombinator({ sizing_mode: opt.value })}
                  />
                  <span style={{ color: c.sizing_mode === opt.value ? '#93c5fd' : '#6b7280', fontSize: 11 }}>
                    {opt.label}
                  </span>
                </label>
              ))}
            </div>
          </div>

          {c.sizing_mode === 'convergence' && (
            <div style={S.row}>
              <div style={S.col}>
                <div style={S.label}>BASE %</div>
                <input type="number" step={0.1} min={0.1} style={S.input}
                  value={c.base_pct}
                  onChange={(e) => setCombinator({ base_pct: +e.target.value })} />
              </div>
              <div style={S.col}>
                <div style={S.label}>+% EXTRA OPC</div>
                <input type="number" step={0.05} min={0} style={S.input}
                  value={c.per_extra_optional}
                  onChange={(e) => setCombinator({ per_extra_optional: +e.target.value })} />
              </div>
              <div style={S.col}>
                <div style={S.label}>MAX %</div>
                <input type="number" step={0.5} min={0.1} style={S.input}
                  value={c.max_pct}
                  onChange={(e) => setCombinator({ max_pct: +e.target.value })} />
              </div>
            </div>
          )}

          {c.sizing_mode === 'fixed_usd' && (
            <div style={S.row}>
              <div style={{ ...S.col, maxWidth: 140 }}>
                <div style={S.label}>MONTO FIJO (USDT)</div>
                <input type="number" step={10} min={1} style={S.input}
                  value={c.fixed_usd_amount}
                  onChange={(e) => setCombinator({ fixed_usd_amount: +e.target.value })} />
              </div>
              <div style={{ ...S.col, display: 'flex', alignItems: 'flex-end', paddingBottom: 2 }}>
                <span style={{ color: '#6b7280', fontSize: 10 }}>
                  Monto fijo por operación independiente del capital total
                </span>
              </div>
            </div>
          )}

          {/* Max estrategias + Modo */}
          <div style={S.section}>GENERACION</div>
          <div style={S.row}>
            <div style={{ ...S.col, maxWidth: 120 }}>
              <div style={S.label}>MAX ESTRATEGIAS</div>
              <input type="number" step={10} style={S.input}
                value={c.max_strategies}
                onChange={(e) => setCombinator({ max_strategies: +e.target.value })} />
            </div>
            <div style={{ ...S.col, maxWidth: 80 }}>
              <div style={S.label}>MODO</div>
              <select style={S.select}
                value={c.backtest_mode}
                onChange={(e) => setCombinator({ backtest_mode: e.target.value })}>
                <option value="fast">Fast</option>
                <option value="precise">Precise</option>
                <option value="full">Full</option>
              </select>
            </div>
          </div>
        </div>
      )}

      {/* ── Tab: MANUAL ───────────────────────────────────────────────── */}
      {activeTab === 'manual' && (
        <div>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, marginBottom: 4 }}>
            <div style={S.label}>YAML DE LA ESTRATEGIA</div>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              <button
                type="button"
                style={{
                  background: 'transparent',
                  border: '1px solid #374151',
                  borderRadius: 4,
                  color: '#9ca3af',
                  padding: '3px 8px',
                  fontFamily: 'monospace',
                  fontSize: 10,
                  cursor: config.manual_yaml.trim() ? 'pointer' : 'not-allowed',
                  opacity: config.manual_yaml.trim() ? 1 : 0.45,
                }}
                disabled={!config.manual_yaml.trim()}
                onClick={handleCopyManualYaml}
                title="Copia el YAML completo al portapapeles."
              >
                COPIAR
              </button>
              <button
                type="button"
                style={{
                  background: 'transparent',
                  border: '1px solid #374151',
                  borderRadius: 4,
                  color: '#9ca3af',
                  padding: '3px 8px',
                  fontFamily: 'monospace',
                  fontSize: 10,
                  cursor: config.manual_yaml.trim() ? 'pointer' : 'not-allowed',
                  opacity: config.manual_yaml.trim() ? 1 : 0.45,
                }}
                disabled={!config.manual_yaml.trim()}
                onClick={handleDownloadManualYaml}
                title="Descarga el contenido actual como archivo .yaml."
              >
                DESCARGAR YAML
              </button>
              <button
                type="button"
                style={{
                  background: 'transparent',
                  border: '1px solid #7f1d1d',
                  borderRadius: 4,
                  color: '#f87171',
                  padding: '3px 8px',
                  fontFamily: 'monospace',
                  fontSize: 10,
                  cursor: config.manual_yaml.trim() ? 'pointer' : 'not-allowed',
                  opacity: config.manual_yaml.trim() ? 1 : 0.45,
                }}
                disabled={!config.manual_yaml.trim()}
                onClick={handleClearManualYaml}
                title="Borra todo el contenido del editor para pegar una estrategia nueva."
              >
                LIMPIAR
              </button>
            </div>
          </div>
          <textarea
            style={{ ...S.textarea, minHeight: 280 }}
            placeholder={YAML_PLACEHOLDER}
            value={config.manual_yaml}
            onChange={(e) => { setConfig({ manual_yaml: e.target.value }); setYamlErrors([]) }}
            spellCheck={false}
          />
          <button
            style={{
              background: 'transparent',
              border: '1px solid #374151',
              borderRadius: 4,
              color: '#9ca3af',
              padding: '3px 10px',
              fontFamily: 'monospace',
              fontSize: 11,
              cursor: 'pointer',
              marginTop: 6,
            }}
            onClick={handleValidateYaml}
          >
            Validar YAML
          </button>
          {yamlErrors.length > 0 && (
            <div style={yamlErrors.every((msg) => msg.startsWith('OK'))
              ? { ...S.yamlError, background: '#052e16', borderColor: '#22c55e', color: '#4ade80' }
              : S.yamlError}>
              {yamlErrors.map((e, i) => <div key={i}>{e}</div>)}
            </div>
          )}
          <div style={{ marginTop: 8, marginBottom: 4 }}>
            <div style={S.label}>MODO DE BACKTEST</div>
            <select style={{ ...S.select, width: 'auto' }}
              value={c.backtest_mode}
              onChange={(e) => setCombinator({ backtest_mode: e.target.value })}>
              <option value="fast">Fast</option>
              <option value="precise">Precise</option>
              <option value="full">Full</option>
            </select>
          </div>

          {/* ── Overrides manuales ─────────────────────────────────────── */}
          <ManualOverridesSection
            overridesEnabled={overridesEnabled}
            setOverridesEnabled={setOverridesEnabled}
            overrides={overrides}
            setOverrides={setOverrides}
            yamlContent={config.manual_yaml}
          />
        </div>
      )}

      {/* ── Tab: LLM ──────────────────────────────────────────────── */}
      {activeTab === 'llm' && <LLMConfigSection useNautilus={useNautilus} setUseNautilus={setUseNautilus} />}

      {/* ── Sección común: Backtest Config (solo auto/manual) ────────── */}
      {activeTab !== 'llm' && (<div>
      <div style={S.section}>BACKTEST</div>
      <SoundNotificationControl
        enabled={!!config.notification_sound_enabled}
        onChange={(v) => setConfig({ notification_sound_enabled: v })}
      />

      {/* Nautilus engine toggle */}
      <NautilusEngineToggle value={useNautilus} onChange={setUseNautilus} />
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>FECHA DESDE</div>
          <input type="date" style={S.input}
            value={config.date_from}
            onChange={(e) => setConfig({ date_from: e.target.value })} />
        </div>
        <div style={S.col}>
          <div style={S.label}>FECHA HASTA</div>
          <input type="date" style={S.input}
            value={config.date_to}
            onChange={(e) => setConfig({ date_to: e.target.value })} />
        </div>
      </div>
      <div style={S.row}>
        <div style={{ ...S.col, maxWidth: 100 }}>
          <div style={S.label}>CAPITAL USDT</div>
          <input type="number" style={S.input}
            value={config.initial_capital}
            onChange={(e) => setConfig({ initial_capital: +e.target.value })} />
        </div>
        <div style={{ ...S.col, maxWidth: 80 }}>
          <div style={S.label}>LEVERAGE</div>
          <input type="number" min={1} max={50} style={S.input}
            value={config.leverage}
            onChange={(e) => setConfig({ leverage: +e.target.value })} />
        </div>
        <div style={{ ...S.col, maxWidth: 80 }}>
          <div style={S.label}>SLIPPAGE %</div>
          <input type="number" step={0.001} style={S.input}
            value={config.slippage_pct}
            onChange={(e) => setConfig({ slippage_pct: +e.target.value })} />
        </div>
      </div>

      {/* Advanced filters accordion */}
      <button
        style={{
          background: 'transparent',
          border: 'none',
          color: '#6b7280',
          fontFamily: 'monospace',
          fontSize: 11,
          cursor: 'pointer',
          padding: '4px 0',
          display: 'flex',
          alignItems: 'center',
          gap: 4,
          width: '100%',
          textAlign: 'left',
          marginTop: 4,
        }}
        onClick={() => setShowAdvanced((v) => !v)}
      >
        <span>{showAdvanced ? '▾' : '▸'}</span>
        <span>FILTROS DE FITNESS {showAdvanced ? '' : '(expandir)'}</span>
      </button>

      {showAdvanced && (
        <div style={{ marginTop: 4 }}>
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>MIN PF</div>
              <input type="number" step={0.1} style={S.input}
                value={config.min_profit_factor}
                onChange={(e) => setConfig({ min_profit_factor: +e.target.value })} />
            </div>
            <div style={S.col}>
              <div style={S.label}>MAX DD %</div>
              <input type="number" step={1} style={S.input}
                value={config.max_drawdown_pct}
                onChange={(e) => setConfig({ max_drawdown_pct: +e.target.value })} />
            </div>
            <div style={S.col}>
              <div style={S.label}>MIN TRADES</div>
              <input type="number" step={5} style={S.input}
                value={config.min_trades}
                onChange={(e) => setConfig({ min_trades: +e.target.value })} />
            </div>
          </div>
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>MIN WR %</div>
              <input type="number" step={1} style={S.input}
                value={config.min_win_rate}
                onChange={(e) => setConfig({ min_win_rate: +e.target.value })} />
            </div>
            <div style={S.col}>
              <div style={S.label}>MAX CONSEC</div>
              <input type="number" style={S.input}
                value={config.max_consecutive_losses}
                onChange={(e) => setConfig({ max_consecutive_losses: +e.target.value })} />
            </div>
            <div style={S.col}>
              <div style={S.label}>MAX STAG %</div>
              <input type="number" step={5} style={S.input}
                value={config.max_stagnation_pct}
                onChange={(e) => setConfig({ max_stagnation_pct: +e.target.value })} />
            </div>
          </div>
          <div style={S.row}>
            <div style={{ ...S.col, maxWidth: 120 }}>
              <div style={S.label}>TAKER FEE (dec)</div>
              <input type="number" step={0.00001} style={S.input}
                value={config.taker_fee}
                onChange={(e) => setConfig({ taker_fee: +e.target.value })} />
            </div>
            <div style={{ ...S.col, maxWidth: 120 }}>
              <div style={S.label}>MAKER FEE (dec)</div>
              <input type="number" step={0.00001} style={S.input}
                value={config.maker_fee}
                onChange={(e) => setConfig({ maker_fee: +e.target.value })} />
            </div>
          </div>
        </div>
      )}

      </div>)}

      {/* Botones Run / Pause / Stop */}
      {isRunning || status === 'paused' ? (
        <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
          {runType === 'auto' && (
            status === 'paused' ? (
              <button
                style={{
                  ...S.btnRun(false),
                  flex: 1,
                  marginTop: 0,
                  background: '#22c55e',
                }}
                onClick={resumeRun}
              >
                ▶ REANUDAR
              </button>
            ) : (
              <button
                style={{
                  ...S.btnRun(false),
                  flex: 1,
                  marginTop: 0,
                  background: '#f59e0b',
                  color: '#000',
                }}
                onClick={pauseRun}
              >
                ⏸ PAUSAR
              </button>
            )
          )}
          {runType === 'llm' && (
            status === 'paused' ? (
              <button
                style={{
                  ...S.btnRun(false),
                  flex: 1,
                  marginTop: 0,
                  background: '#22c55e',
                }}
                onClick={resumeRun}
                title="Reanudar el run LLM — el worker retomará en la próxima iteración (~5s)"
              >
                ▶ REANUDAR
              </button>
            ) : (
              <button
                style={{
                  ...S.btnRun(false),
                  flex: 1,
                  marginTop: 0,
                  background: '#f59e0b',
                  color: '#000',
                }}
                onClick={pauseRun}
                title="Pausar el run LLM entre iteraciones — la iteración actual termina antes de pausar (~5s)"
              >
                ⏸ PAUSAR
              </button>
            )
          )}
          <button
            style={{ ...S.btnStop, flex: 1, marginTop: 0 }}
            onClick={stopRun}
          >
            ■ DETENER
          </button>
        </div>
      ) : (
        <>
          {/* Nota de override activo para manual */}
          {activeTab === 'manual' && overridesEnabled && (
            <div style={{
              background: '#2a1800',
              border: '1px solid #f59e0b',
              borderRadius: 4,
              padding: '4px 10px',
              marginTop: 6,
              marginBottom: 4,
              fontSize: 10,
              fontFamily: 'monospace',
              color: '#fbbf24',
            }}>
              ⚡ YAML efectivo incluye overrides de exit_config y position_size — el textarea no es modificado.
            </div>
          )}
          <button
            style={S.btnRun(loading || (activeTab === 'auto' && !hasRequiredModules))}
            onClick={handleRun}
            disabled={loading || (activeTab === 'auto' && !hasRequiredModules)}
          >
            {loading
              ? '...'
              : activeTab === 'manual'
              ? (overridesEnabled ? '▶ RUN MANUAL + OVERRIDES' : '▶ RUN BACKTEST MANUAL')
              : activeTab === 'llm'
              ? (config.llm.dry_run ? '▶ INICIAR LLM (dry)' : '▶ INICIAR LLM')
              : '▶ GENERATE & BACKTEST'}
          </button>
        </>
      )}
    </div>
  )
}
