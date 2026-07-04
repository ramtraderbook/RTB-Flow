# Spec: Dockable Layout (Stage 1)

## Purpose

Define requirements for an opt-in, persisted workspace mode where Column 5 panels can be reordered and resized, without altering the default fixed layout. Stage 2 (cross-column docking of columns 1-4) is explicitly OUT of scope.

## Requirements

### R1 — Opt-In Workspace Mode, Default Fixed

`uiStore` SHALL expose `workspaceMode: 'fixed' | 'dockable'`, defaulting to `'fixed'`. The choice SHALL persist across reloads.

#### Scenario: fixed mode renders unchanged

- **GIVEN** `workspaceMode` is `'fixed'` (default, no prior toggle)
- **WHEN** `TradingPage` renders
- **THEN** the grid, drag handles, and panel order/size match today's fixed layout byte-for-byte
- **AND** no drag/resize affordances are shown

#### Scenario: mode toggle persists

- **GIVEN** the user switches `workspaceMode` to `'dockable'`
- **WHEN** the page reloads
- **THEN** `workspaceMode` is still `'dockable'`

### R2 — Panel Reorder (Column 5)

In `dockable` mode, the system SHALL let the user drag a Column 5 panel to a new position among its siblings, and SHALL persist the resulting order.

#### Scenario: reorder persists across reload

- **GIVEN** `workspaceMode` is `'dockable'`
- **WHEN** the user drags panel B before panel A
- **THEN** Column 5 renders B before A
- **AND** after reload, Column 5 still renders B before A

### R3 — Panel Resize (Column 5)

In `dockable` mode, the system SHALL let the user resize a Column 5 panel's height, and SHALL persist the resulting size.

#### Scenario: resize persists across reload

- **GIVEN** `workspaceMode` is `'dockable'`
- **WHEN** the user resizes panel A to a new height
- **THEN** panel A renders at the new height
- **AND** after reload, panel A still renders at that height

### R4 — Dedicated Persistence Key

Order and size state SHALL persist under `localStorage` key `rtb.workspace.v1`, separate from `colVisible.v1` and `column5.visibleTables.v2`.

#### Scenario: workspace key does not affect visibility state

- **GIVEN** a user has hidden a Column 5 table via `column5.visibleTables.v2`
- **WHEN** the user reorders/resizes panels in dockable mode
- **THEN** `column5.visibleTables.v2` is unchanged
- **AND** the hidden table stays hidden

### R5 — Graceful Degradation on Corrupt/Partial State

The system SHALL NOT fail to render when `rtb.workspace.v1` is missing, malformed, or partially valid. It SHALL defensively merge against known panel IDs, mirroring the existing `colVisible`/`column5.visibleTables` merge pattern.

#### Scenario: corrupt JSON falls back to defaults

- **GIVEN** `rtb.workspace.v1` contains invalid JSON
- **WHEN** `TradingPage` loads in dockable mode
- **THEN** the page renders using default order/size for all registered panels
- **AND** no error is thrown to the user

#### Scenario: unknown panel ID is ignored

- **GIVEN** `rtb.workspace.v1` references a panel ID no longer in the registry
- **WHEN** the layout is loaded
- **THEN** the unknown entry is dropped
- **AND** all currently registered panels still render

#### Scenario: new panel appears with defaults

- **GIVEN** a panel was added to the registry after the user's last saved layout
- **WHEN** the layout is loaded
- **THEN** the new panel renders using its default position/size
- **AND** previously customized panels retain their saved order/size

### R6 — Reset Control

The system SHALL provide a "Reset layout" action that restores default order/size for all panels and clears `rtb.workspace.v1`.

#### Scenario: reset restores defaults

- **GIVEN** the user has reordered and resized panels
- **WHEN** the user triggers "Reset layout"
- **THEN** panel order/size return to registry defaults
- **AND** `rtb.workspace.v1` is cleared or reset to defaults

### R7 — No Data Loss, Composability with Visibility

Dockable layout SHALL NOT remove or replace any indicator table, and SHALL compose with existing `colVisible`/`column5.visibleTables` behavior.

#### Scenario: hidden table stays out of reorder list

- **GIVEN** a Column 5 table is hidden via visibility settings
- **WHEN** the user reorders visible panels in dockable mode
- **THEN** the hidden table is not shown in the reorder surface
- **AND** re-enabling its visibility restores it at its last known or default position

## Non-Goals

- No cross-column (1-4) docking (Stage 2, deferred).
- No responsive breakpoint changes (Fase 2.2).
- No backend/backend_nautilus changes.
- No multi-monitor or pop-out window support.
