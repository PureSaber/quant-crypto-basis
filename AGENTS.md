# quant-crypto-basis

## Scope

- Research, backtest and paper-simulation only.
- Market inputs are committed, desensitized Binance and OKX offline fixtures.
- Never add API keys, credential loading, network collectors, live brokers or order transmission.
- Strategies emit only `quant_execution.OrderIntent` values from `Strategy.on_event`.
- `quant_execution.DeterministicRunEngine`, `RuleBookRiskGate`, matching models and
  `ExactAccountLedger` are the sole certified execution and accounting path.
- Event-stage audit snapshots must come from that same engine and ledger authority; never keep a
  shadow position, cash, margin or NAV state.
- Certified artifacts are `quant_lab` `standard/v2`, profile `backtest-ledger`, and must be
  read back with `load_and_validate_standard_run`.

## Frozen dependencies

- `quant-data-kit==v0.8.1` (`8f258f11be8e4d8edddcd41b79b817bd6c925970`)
- `quant-execution==v0.5.1` (`15e4e5c9dbaf2fe9b438732b2e94db295d5ea58c`)
- `quant-lab==v0.3.1` (`27489d270e132adbec1bced93eb2ae84ad5e1a9b`)

Do not replace these with floating branches or adjacent working-tree dependencies for release
evidence.

## Studio 与复核

按 README 的锁文件步骤安装，使用 `quant-crypto-basis` 解释器运行 `crypto-basis-fixture`。
先执行 `qcb-run-fixture --source binance --seed 7 --preflight`，再执行 `python -m pytest -q tests/test_preflight.py tests/test_runner.py tests/test_strategy.py`。
预检读取两个来源。正式回放还要求 clean HEAD，文档改动也会影响源码状态。报告要注明样例时段和 USDT 单位。

## Commands

```bash
ruff format --check .
ruff check .
pytest --cov=quant_crypto_basis --cov-branch --cov-report=term-missing --cov-fail-under=80
```
