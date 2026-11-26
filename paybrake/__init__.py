"""PayBrake: brakes for AI agent payments.

The top-level package stays lightweight (client only); the server lives in paybrake.api and needs
`pip install "paybrake[server]"`.
"""
from paybrake.client import guard_checkout

__version__ = "0.1.0"
__all__ = ["guard_checkout", "__version__"]
