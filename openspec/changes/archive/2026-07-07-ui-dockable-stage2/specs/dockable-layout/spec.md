# Spec Delta: Dockable Layout (Stage 2 — Cross-Column)

## Purpose

Extend Stage 1's dockable layout (Column-5-only reorder + resize) to a
COMPLETE cross-column dockable workspace: any panel in any column (1-5) can
be moved to any other column, reordered within a column, and resized, with
placement persisted. `workspaceMode: 'fixed'` (default) continues to render
today's exact layout unchanged.

This delta MODIFIES the `dockable-layout` capability introduced in
`ui-dockable-layout` (Stage 1). Stage 1's spec explicitly deferred
cross-column docking as its Non-Goal; that deferral is resolved here.

## MODIFIED Requirements

### Requirement: Panel Reorder (Any Column)

In `dockable` mode, the system SHALL let the user drag any panel to a new
position among the siblings of its current column, for ALL columns 1-5 (not
just Column 5), and SHALL persist the resulting order.

#### Scenario: reorder persists across reload (any column)

- **GIVEN** `workspaceMode` is `'dockable'`
- **WHEN** the user drags panel B before panel A within the same column, for
  any column 1-5
- **THEN** that column renders B before A
- **AND** after reload, that column still renders B before A

### Requirement: Panel Resize (Any Panel)

In `dockable` mode, the system SHALL let the user resize any panel's height
where its sizing kind supports resize, and SHALL persist the resulting size.
Panels tagged with a non-resizable sizing kind (e.g. fixed-content panels
that must not grow/shrink) are not required to expose a resize affordance.

#### Scenario: resize persists across reload (any resizable panel)

- **GIVEN** `workspaceMode` is `'dockable'`
- **AND** panel A's sizing kind supports resize
- **WHEN** the user resizes panel A to a new height
- **THEN** panel A renders at the new height
- **AND** after reload, panel A still renders at that height

### Requirement: Dedicated Placement Persistence Key (Versioned)

Placement (column + order + size) SHALL persist under a `localStorage` key
dedicated to workspace placement, versioned to accommodate the Stage 1 →
Stage 2 schema change (order-only → column+order+size), separate from
`colVisible.v1` and `column5.visibleTables.v2`.

#### Scenario: placement key does not affect visibility state

- **GIVEN** a user has hidden a table via its column's visibility state
- **WHEN** the user moves/reorders/resizes panels in dockable mode
- **THEN** table-visibility state is unchanged
- **AND** the hidden table stays hidden

#### Scenario: Stage 1 order-only state migrates

- **GIVEN** a persisted Stage 1 placement value containing only Column 5
  order (no column assignment, no cross-column data)
- **WHEN** the page loads in dockable mode under Stage 2
- **THEN** the Stage 1 order is honored for Column 5's panels
- **AND** all other panels (columns 1-4) render at their registry default
  column/order/size
- **AND** no error is thrown to the user

### Requirement: Graceful Degradation on Corrupt/Partial State

The system SHALL NOT fail to render when persisted placement is missing,
malformed, or partially valid, for ANY column/panel, not just Column 5. It
SHALL defensively merge against known panel IDs and known columns, mirroring
the existing `colVisible`/`column5.visibleTables` merge pattern.

#### Scenario: corrupt JSON falls back to defaults (all columns)

- **GIVEN** the persisted placement value contains invalid JSON
- **WHEN** `TradingPage` loads in dockable mode
- **THEN** the page renders using default column/order/size for all
  registered panels across all 5 columns
- **AND** no error is thrown to the user

#### Scenario: unknown panel ID is ignored (any column)

- **GIVEN** persisted placement references a panel ID no longer in the
  registry, regardless of which column it claims
- **WHEN** the layout is loaded
- **THEN** the unknown entry is dropped
- **AND** all currently registered panels still render in their resolved
  columns

#### Scenario: unknown/invalid column value degrades to default

- **GIVEN** persisted placement assigns a known panel ID to a column value
  outside the valid column set (e.g. an out-of-range or missing column)
- **WHEN** the layout is loaded
- **THEN** that panel falls back to its registry default column
- **AND** the rest of the layout is unaffected

### Requirement: Reset Control (Full Layout)

The system SHALL provide a "Reset layout" action that restores default
column, order, and size for ALL registered panels across all 5 columns, and
clears the persisted placement key.

#### Scenario: reset restores defaults across all columns

- **GIVEN** the user has moved panels across columns, reordered, and
  resized panels
- **WHEN** the user triggers "Reset layout"
- **THEN** every panel's column, order, and size return to registry
  defaults
- **AND** the persisted placement key is cleared or reset to defaults

### Requirement: No Data Loss, Composability with Visibility (All Columns)

Dockable layout SHALL NOT remove or replace any indicator table across any
column, and SHALL compose with existing per-column visibility behavior
where it exists.

#### Scenario: hidden table stays out of reorder list (any column)

- **GIVEN** a table is hidden via its column's visibility settings
- **WHEN** the user reorders/moves visible panels in dockable mode
- **THEN** the hidden table is not shown in the docking surface
- **AND** re-enabling its visibility restores it at its last known or
  default column/position

## ADDED Requirements

### Requirement: Cross-Column Move

In `dockable` mode, the system SHALL let the user drag any panel from its
current column into a different column (any of columns 1-5), inserting it
at a valid position among that column's panels, and SHALL persist the
panel's new column and position.

#### Scenario: panel moves to a different column and persists

- **GIVEN** `workspaceMode` is `'dockable'`
- **AND** panel X currently renders in column 2
- **WHEN** the user drags panel X into column 4 at some position
- **THEN** column 2 no longer renders panel X
- **AND** column 4 renders panel X at the chosen position
- **AND** after reload, panel X still renders in column 4 at that position

#### Scenario: moved panel keeps its own identity and content

- **GIVEN** panel X is moved from column 2 to column 4
- **WHEN** column 4 renders
- **THEN** panel X's content, data bindings, and `id="panel-*"` anchor are
  unchanged from before the move

### Requirement: All Panels Preserved and Reachable by Default

The panel registry SHALL describe every panel currently rendered across
columns 1-5 (Column 1: Aggressive Orders ×2, Whale Percentiles; Column 2:
DOM Table, OB Depth Table; Column 3: Footprint Live Table, DOM Panel; Column
4: Signals History Panel, Volume Analysis Table, Trade Activity Table;
Column 5: its existing panel set), each with a default column, order, and
size. In `dockable` mode with no prior customization, every panel SHALL
render in its current default column and position.

#### Scenario: default dockable layout matches current fixed layout

- **GIVEN** `workspaceMode` is `'dockable'`
- **AND** no placement has been persisted yet
- **WHEN** `TradingPage` renders
- **THEN** every panel from columns 1-5 renders in the same column and
  relative order as in `fixed` mode

### Requirement: Fixed Mode Remains Byte-Identical

`workspaceMode: 'fixed'` SHALL continue to render the exact current layout
(columns 1-5, hardcoded structure) regardless of the placement schema changes
introduced for cross-column docking, with no drag/resize
affordances, unaffected by any dockable-mode registry, placement, or
migration logic.

#### Scenario: fixed mode unaffected by v1→v2 placement migration

- **GIVEN** a persisted placement value in either the Stage 1 or Stage 2
  schema, valid or corrupt
- **WHEN** `workspaceMode` is `'fixed'`
- **THEN** `TradingPage` renders identically to today's layout
- **AND** no placement read/migration/write occurs for the fixed path

### Requirement: Empty Column Remains Valid and Droppable

A column that has had all of its panels moved out SHALL remain a valid
layout target: it SHALL render without error as an empty droppable column,
and SHALL accept panels dragged back into it.

#### Scenario: last panel leaves a column

- **GIVEN** column 1 has exactly one panel remaining
- **WHEN** the user drags that panel into another column
- **THEN** column 1 renders as an empty column with no error
- **AND** the layout persists with column 1 empty

#### Scenario: empty column receives a panel back

- **GIVEN** column 1 is currently empty (per the previous scenario)
- **WHEN** the user drags a panel from another column into column 1
- **THEN** column 1 renders that panel
- **AND** the change persists across reload

### Requirement: Preserved Behaviors Under Cross-Column Docking

Cross-column docking SHALL NOT regress: deep-link hash-scroll navigation,
focus mode and its hotkeys, column visibility presets, and per-panel error
isolation — regardless of which column a panel currently occupies.

#### Scenario: deep-link scrolls to a moved panel

- **GIVEN** panel X has been moved from column 2 to column 4
- **WHEN** the app loads with a deep-link hash targeting panel X
- **THEN** the page scrolls to and highlights panel X in column 4

#### Scenario: focus mode and hotkeys still work after cross-column moves

- **GIVEN** panels have been moved across columns and reordered
- **WHEN** the user triggers a focus-mode hotkey (1-5 or `f`)
- **THEN** the corresponding column enters focus mode as before,
  independent of which panels it currently contains

#### Scenario: column visibility presets still apply after moves

- **GIVEN** panels have been redistributed across columns
- **WHEN** a column-visibility preset is applied
- **THEN** the preset behaves as it does today, operating on the columns'
  current (post-move) contents

#### Scenario: one panel's runtime error does not affect siblings after a move

- **GIVEN** panel X has been moved into column 3
- **WHEN** panel X throws a rendering error
- **THEN** panel X's error boundary contains the failure
- **AND** all other panels in column 3 and other columns continue to
  render normally

## Non-Goals

- No free-floating absolute grid (react-grid-layout); no pop-out/multi-monitor windows.
- No removal or consolidation of any indicator table.
- No new responsive breakpoints or horizontal-scroll changes (Fase 2.2).
- No `backend/` or `backend_nautilus/` change.
