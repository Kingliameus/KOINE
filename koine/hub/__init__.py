"""Koine hub: a hosted, multi-user Koine service.

Sign in with Google or Microsoft, get your own node (own key), and add one URL to
Claude or ChatGPT. Needs the `hub` extra: pip install "koine-node[hub]".
Run: KOINE_HUB_URL=https://koine.example.com koine hub serve   (see DEPLOY.md)
"""

from .app import create_hub_app
from .config import HubConfig

__all__ = ["HubConfig", "create_hub_app"]
