# Campaigns read-only views

`/campaigns` has three sections: **Ejecuciones**, **Resultados**, and **Biblioteca**.

- Executions show persisted candidate state, the last recorded gate attempt and exact configuration links. No recorded attempt means missing recorded evidence, not proof that a stage passed.
- Results separate stored candidate outcomes from historical `INCONCLUSIVE` attempts. Historical attempts have unknown currentness and never imply completion or paper approval.
- Library keeps strategy identity, exact YAML SHA-256 versions, request configurations and evaluation links distinct. Download uses the immutable version endpoint, never a filesystem path. Link/hash matches are not approval inherited by another configuration.

Open **Informe completo** for the dedicated, directly addressable [evaluation report](CAMPAIGN_REPORT.md). **Vista rápida** retains the inline stage report, IS run report and full transition history. These reads fail independently; one rejected report does not hide the others. Technical details are collapsible. The index itself does not certify evidence or profitability.

Executions and results use server-side pages of 25 rows, explicit identity search, candidate-state filtering and creation ordering. Search typing alone does not issue requests; **Buscar** applies it. Search/filter/order changes reset page 1. **Anterior/Siguiente** change the requested page without downloading the full index. Ordering is not a financial ranking. The backend rejects requests beyond page 10000; narrow the filters at that boundary. Library retains its existing full-index contract, so this is not a claim of bounded library loading.

**Actualizar** reloads the selected page/index; **Reintentar** repeats a failed read. Evidence has its own refresh/retry control. There is no polling. Navigation uses native keyboard-operable buttons; opening evidence focuses its heading. Loading, empty, 404, 409 and 503 states remain distinct.

The presentation uses the project's dark trading palette with a bounded content width, three numbered section buttons and grouped candidate identity/state/action rows. Actions remain beside the corresponding record; on narrow screens the groups stack. Library versions keep the full immutable hash behind **Identidad SHA-256**, a native keyboard-operable disclosure. This changes only visual priority: the full value is retained and the download still uses the complete original identity/hash. No stage completion or financial summary is inferred to decorate the screen.

Timeframe labels use the project colors. Configuration TF is request metadata; entry cadence remains **5m**. The screen cannot create/approve/run a campaign, reveal OOS dates, or arm paper/testnet/real trading. Authoring and bounded execution remain in the existing terminal workflow.

Backend contracts: [execution/results indexes](CAMPAIGN_EXECUTIONS_API.md) and [library/export](CAMPAIGN_LIBRARY_API.md).
