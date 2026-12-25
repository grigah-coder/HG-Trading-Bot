"""Phase C: State/API layer.

Publishes the bot's live state to Supabase (real-time) so the web front-end
can display account, positions, signals and trades without polling a terminal.
The bot writes with the service key (bypasses RLS); the dashboard reads and
subscribes with the anon key via Supabase Realtime.
"""

from trading_bot.api.publisher import HotReloadStatePublisher, StatePublisher

__all__ = ["HotReloadStatePublisher", "StatePublisher"]
