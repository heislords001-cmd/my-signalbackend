-- FX Desk migration 11 (2026-12-29): signal delivery plan.
-- signals.delivery holds the per-signal delivery plan JSON (expected pullback
-- zone from backtest MAE, invalidation, breakeven trigger, partials, hold
-- times, confluence, HTF agreement, news-nearby info, validity).
-- strategy_stats gains the combo delivery profile the plan is built from.
-- Safe to repeat.
alter table signals add column if not exists delivery jsonb;
alter table strategy_stats add column if not exists mae_med_r double precision;
alter table strategy_stats add column if not exists mae_p75_r double precision;
alter table strategy_stats add column if not exists mae_win_med_r double precision;
alter table strategy_stats add column if not exists mae_win_p75_r double precision;
alter table strategy_stats add column if not exists hold_med_bars double precision;
alter table strategy_stats add column if not exists hold_p75_bars double precision;
