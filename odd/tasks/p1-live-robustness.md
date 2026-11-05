# P1 live robustness
Isolated integration on feat/p1-live-robustness, baseline 719135600ef21fc752ced6ed831d7c19c8477426.
No production checkout changes, service stop/start, real-data access, cache invalidation or mainnet arming.

## Specs
S1. "feat/cooperative-shutdown tiene 6 commits" and "feat/retirement-shutdown-integration tiene 10 commits." Integrate the existing combined branch once; preserve its commit history.
S2. "Fix de DOM REST freshness: la verificación en runtime quedó pendiente" — reconcile with historical Engram observation 12230, which records the successful 2026-10-16 check; do not claim fresh runtime proof.
S3. "a TESTNET_PASSED le falta un contrato por candidato, y al snapshot de paper le falta el strategy_yaml_sha256." Revalidate existing implementation/tests and correct stale documentation, not duplicate shipped contracts.
S4. "ok dale, trabaja!!" follows approval of isolated integration, tests, two independent blind Judgment Day reviewers, then evaluation of merge. No production transition is authorized.

## Tasks
T1 | S1 | pending | parent integration + independent verify | commit pending | Risk: item 1 (pending market-data persistence), item 2 (shutdown token), item 4 (shutdown coordination).
T2 | S2,S3 | done | bounded worker documentation + focused offline tests | commit docs(live): reconcile DOM and candidate provenance evidence; 122+22 tests passed.
T3 | S1-S4 | in_progress | two blind judges on frozen candidate + final verification | commit pending.

T4 | S1,S4 | pending | scoped correction of verified PID blocker and resolution of unavailable test proof | commit pending.

## Log
L1. Original authorized request:
> vas a trabajar y solucionar:  🟠 P1: robustez del live, se puede hacer ya
>
> 1. Ramas sin mergear desde el 28/09:
> - feat/cooperative-shutdown tiene 6 commits, entre ellos "retain pending market records until persisted". Eso es seguridad de datos.
> - feat/retirement-shutdown-integration tiene 10 commits.
> Las dos están verificadas y paradas hace más de un mes.
>
> 2. Fix de DOM REST freshness: la verificación en runtime quedó pendiente de que arrancaras el supervisor (odd/tasks/dom-rest-freshness.md:51). Lo arrancaste el 16/10, pero nadie dejó registrada la verificación.
>
> 3. Gaps de gobernanza que son solo código, sin datos: a TESTNET_PASSED le falta un contrato por candidato, y al snapshot de paper le falta el strategy_yaml_sha256.
L2. User: "primeromdis del jucio o no?" then "ok dale, trabaja!!"; parent explained fresh independent dual review before merge evaluation.
L3. Current source already implements candidate provenance. DOM runtime evidence exists in Engram #12230. Integration branch39ba45a already contains cooperative c95e96b. Historical373-pass matrix is not fresh proof; five unsafe supervisor tests and broad suites excluded. Existing integration is >5000 lines; preserve original behavior commits rather than squash. No new feature expansion.
L4. Authorized external interpreter: C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe. Use synthetic credentials, no bytecode or pytest cache, isolated test-owned data/processes only. Do not inspect its production .env/data.
