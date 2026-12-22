"""Make the suite runnable without a Windows MetaTrader5 installation."""

import sys

try:
    import MetaTrader5  # noqa: F401
except ImportError:
    from tests.fake_mt5 import constants_module

    sys.modules["MetaTrader5"] = constants_module()
