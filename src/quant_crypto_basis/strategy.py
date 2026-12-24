"""Explicit spot-long/perpetual-short basis and funding research strategy."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from quant_data_kit import (
    FixedPoint,
    FundingRateEvent,
    MarketEvent,
    MarkPriceEvent,
    QuoteEvent,
    TradeEvent,
)
from quant_data_kit.exceptions import ValidationError
from quant_execution import (
    OrderIntent,
    OrderType,
    Side,
    StrategyContext,
    TimeInForce,
)

from quant_crypto_basis.catalog import BTC_PERP, BTC_SPOT


def _decimal(value: FixedPoint) -> Decimal:
    return value.to_decimal()


@dataclass(frozen=True, slots=True)
class BasisFundingConfig:
    spot_instrument_id: str = BTC_SPOT
    perpetual_instrument_id: str = BTC_PERP
    quantity: FixedPoint = FixedPoint(100, 3)
    entry_basis_bps: Decimal = Decimal("100")
    exit_basis_bps: Decimal = Decimal("25")
    minimum_funding_rate: Decimal = Decimal("0.0001")
    passive_limits: bool = True
    max_quote_age_seconds: int = 60
    max_leg_skew_seconds: int = 10

    def __post_init__(self) -> None:
        if not self.spot_instrument_id.strip() or not self.perpetual_instrument_id.strip():
            raise ValidationError("basis strategy instrument ids are required")
        if self.spot_instrument_id == self.perpetual_instrument_id:
            raise ValidationError("basis strategy legs must be different instruments")
        if not isinstance(self.quantity, FixedPoint) or not self.quantity.is_positive():
            raise ValidationError("basis strategy quantity must be a positive FixedPoint")
        for field_name in ("entry_basis_bps", "exit_basis_bps", "minimum_funding_rate"):
            value = getattr(self, field_name)
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValidationError(f"{field_name} must be a finite Decimal")
        if self.entry_basis_bps <= self.exit_basis_bps:
            raise ValidationError("entry_basis_bps must exceed exit_basis_bps")
        for limit in (self.max_quote_age_seconds, self.max_leg_skew_seconds):
            if type(limit) is not int or limit <= 0:
                raise ValidationError("quote age and skew must be positive integer seconds")
        if not isinstance(self.passive_limits, bool):
            raise ValidationError("passive_limits must be boolean")


@dataclass(frozen=True, slots=True)
class PairIntentAudit:
    """One desired two-leg transition, before QExec decides either leg's outcome."""

    event_id: str
    action: str
    spot_idempotency_key: str
    perpetual_idempotency_key: str
    quantity: FixedPoint


class BasisFundingStrategy:
    """Signal state only; QExec remains the sole owner of positions, cash and NAV."""

    sends_live_orders = False

    def __init__(self, config: BasisFundingConfig | None = None) -> None:
        self.config = config or BasisFundingConfig()
        self.reset()

    def reset(self) -> None:
        self._prices: dict[str, Decimal] = {}
        self._stamps: dict[str, datetime] = {}
        self._target_exposure_open = False
        self._pair_audit: list[PairIntentAudit] = []

    @property
    def target_exposure_open(self) -> bool:
        """Whether the signal plan targets an open pair; this is not an execution fact."""
        return self._target_exposure_open

    @property
    def pair_audit(self) -> tuple[PairIntentAudit, ...]:
        return tuple(self._pair_audit)

    def on_event(self, context: StrategyContext, event: MarketEvent) -> tuple[OrderIntent, ...]:
        price = self._event_price(event)
        if price is not None and event.instrument_id in {
            self.config.spot_instrument_id,
            self.config.perpetual_instrument_id,
        }:
            prior = self._stamps.get(event.instrument_id)
            if prior is None or event.event_time >= prior:
                self._prices[event.instrument_id] = price
                self._stamps[event.instrument_id] = event.event_time
        if not isinstance(event, FundingRateEvent):
            return ()
        if event.instrument_id != self.config.perpetual_instrument_id:
            return ()
        spot = self._prices.get(self.config.spot_instrument_id)
        perpetual = self._prices.get(self.config.perpetual_instrument_id)
        if spot is None or perpetual is None:
            return ()
        times = tuple(self._stamps.values())
        if (
            max(times) > event.available_at
            or event.available_at - min(times)
            > timedelta(seconds=self.config.max_quote_age_seconds)
            or max(times) - min(times) > timedelta(seconds=self.config.max_leg_skew_seconds)
        ):
            return ()
        basis_bps = (perpetual / spot - Decimal(1)) * Decimal(10_000)
        funding_rate = Decimal(str(event.rate))
        if not self._target_exposure_open:
            if (
                basis_bps < self.config.entry_basis_bps
                or funding_rate < self.config.minimum_funding_rate
            ):
                return ()
            intents = self._pair_intents(
                context, event, closing=False, spot=spot, perpetual=perpetual
            )
            self._target_exposure_open = True
            return intents
        if basis_bps > self.config.exit_basis_bps:
            return ()
        intents = self._pair_intents(context, event, closing=True, spot=spot, perpetual=perpetual)
        self._target_exposure_open = False
        return intents

    def _pair_intents(
        self,
        context: StrategyContext,
        event: FundingRateEvent,
        *,
        closing: bool,
        spot: Decimal,
        perpetual: Decimal,
    ) -> tuple[OrderIntent, OrderIntent]:
        action = "close" if closing else "open"
        order_type = OrderType.LIMIT if self.config.passive_limits else OrderType.MARKET
        shared = {
            "account_id": context.account_id,
            "strategy_id": context.strategy_id,
            "quantity": self.config.quantity,
            "order_type": order_type,
            "time_in_force": TimeInForce.GTC,
            "created_at": event.available_at,
        }
        spot_side = Side.SELL if closing else Side.BUY
        perpetual_side = Side.BUY if closing else Side.SELL

        def passive(price: Decimal, side: Side) -> FixedPoint:
            # Both spot and perpetual in the certified fixture catalog have tick 0.01.
            rounding = ROUND_FLOOR if side == Side.BUY else ROUND_CEILING
            return FixedPoint.from_decimal(price.quantize(Decimal("0.01"), rounding=rounding), 2)

        intents = (
            OrderIntent(
                idempotency_key=f"{context.run_id}:{event.event_id}:{action}:spot",
                instrument_id=self.config.spot_instrument_id,
                side=spot_side,
                limit_price=passive(spot, spot_side) if self.config.passive_limits else None,
                reduce_only=False,
                **shared,
            ),
            OrderIntent(
                idempotency_key=f"{context.run_id}:{event.event_id}:{action}:perpetual",
                instrument_id=self.config.perpetual_instrument_id,
                side=perpetual_side,
                limit_price=passive(perpetual, perpetual_side)
                if self.config.passive_limits
                else None,
                reduce_only=closing,
                **shared,
            ),
        )
        self._pair_audit.append(
            PairIntentAudit(
                event_id=event.event_id,
                action=action,
                spot_idempotency_key=intents[0].idempotency_key,
                perpetual_idempotency_key=intents[1].idempotency_key,
                quantity=self.config.quantity,
            )
        )
        return intents

    @staticmethod
    def _event_price(event: MarketEvent) -> Decimal | None:
        if isinstance(event, (TradeEvent, MarkPriceEvent)):
            return _decimal(event.price)
        if isinstance(event, QuoteEvent):
            midpoint = (_decimal(event.bid_price) + _decimal(event.ask_price)) / 2
            return midpoint
        return None
