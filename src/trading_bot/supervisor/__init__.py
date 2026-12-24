"""Phase B: Trade Supervisor.

Actively watches open trades each engine pass — trails winners, early-exits
losers, and lets runners run — on top of the order lifecycle and engine loop.
"""

from trading_bot.supervisor.trade_supervisor import (
    ExitAction,
    TradeSupervisor,
)

__all__ = ["ExitAction", "TradeSupervisor"]
