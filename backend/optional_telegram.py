"""Keep the Harness usable when the optional Telegram adapter is absent."""
try:
    from .telegram_bridge import TelegramBridge
except ModuleNotFoundError as error:
    if error.name != __package__ + ".telegram_bridge":
        raise

    class TelegramBridge:
        enabled = False

        def __init__(self, config, *_args):
            if config.enabled:
                raise RuntimeError(
                    "Telegram is enabled, but backend.telegram_bridge is not installed. "
                    "Install the adapter or disable Telegram in the Harness configuration."
                )

        def start(self):
            return None

        async def close(self):
            return None
