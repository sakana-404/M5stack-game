"""Edge-device network and camera configuration."""

import os
from pathlib import Path

from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


HOST = os.getenv("SOS_HOST", "127.0.0.1")
PORT = int(os.getenv("SOS_PORT", "5000"))
USE_HTTPS = os.getenv("SOS_USE_HTTPS", "false").lower() in {"1", "true", "yes"}
VERIFY_TLS = os.getenv("SOS_VERIFY_TLS", "false").lower() in {"1", "true", "yes"}
DEVICE_ID = os.getenv("DEVICE_ID", "CAM-TEST-001")
VERIFICATION_KEY = os.getenv("VERIFICATION_KEY", "TESTKEY000000001")

if len(VERIFICATION_KEY) != 16:
    raise ValueError("VERIFICATION_KEY must contain exactly 16 characters")

BASE_URL = f"{'https' if USE_HTTPS else 'http'}://{HOST}:{PORT}"